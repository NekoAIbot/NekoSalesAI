"""Privilege and activation regression: registration and paid-order provisioning.

A public registrant or a paid-order buyer must receive an ordinary tenant owner,
not a platform administrator. A newly provisioned buyer must not be able to sign
in until they prove control of the buyer email address with a single-use code.
The code and the temporary password travel together, but the password remains
unusable until the existing email-verification endpoint consumes the code.
Trusted platform administrators must remain platform administrators.

The tests are deliberately black-box where possible: they create synthetic
orders, verify them with a fake Paystack charge (or the real webhook signature
path), and exercise HTTP endpoints with the buyer's own token. No live payments,
no live database, no external services.
"""

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config.settings import settings
from app.core.security import hash_password, verify_password
from app.models.email_verification_code import EmailVerificationCode
from app.models.order import ORDER_PAID
from app.models.organization import Organization
from app.models.user import User
from app.models.workspace_profile import PROVISION_READY, WorkspaceProfile
from app.payments.checkout import CheckoutService
from app.payments.paystack import PaystackClient
from app.payments.provisioning import ProvisioningService
from app.pricing.complexity import CHANNEL_WEB, PRODUCT_SALES_AGENT, Requirement
from app.repositories.user_repository import UserRepository
from app.products.config import ROLE_SALES_AGENT, ROLE_SUPPORT_AGENT
from tests.test_checkout import (
    BOTH_PRODUCTS_BUILD,
    SUPPORT_BUILD,
    TEST_SECRET,
    FakeTransport,
    charge_event,
    make_order,
)


def _sales_order(db, storefront, email, name="New Buyer", company="New Buyer Co"):
    """Create and synchronously verify a paid sales-agent order with a fake Paystack."""
    checkout = CheckoutService(
        db,
        client=PaystackClient(secret_key=TEST_SECRET, transport=FakeTransport()),
    )
    order = make_order(
        checkout,
        storefront,
        build=Requirement(
            product_type=PRODUCT_SALES_AGENT,
            channels=(CHANNEL_WEB,),
            monthly_conversations=2_000,
        ),
        buyer_email=email,
        buyer_name=name,
        buyer_company=company,
    )
    charge = checkout.client.charge_from_webhook(
        charge_event(order.paystack_reference, order.amount_minor)
    )
    order = checkout.confirm(charge)
    assert order.status == ORDER_PAID
    return order


def _both_order(db, storefront, email, name="New Buyer", company="New Buyer Co"):
    """Create and verify one paid order that buys both agent roles."""
    checkout = CheckoutService(
        db,
        client=PaystackClient(secret_key=TEST_SECRET, transport=FakeTransport()),
    )
    order = make_order(
        checkout,
        storefront,
        build=BOTH_PRODUCTS_BUILD,
        buyer_email=email,
        buyer_name=name,
        buyer_company=company,
    )
    charge = checkout.client.charge_from_webhook(
        charge_event(order.paystack_reference, order.amount_minor)
    )
    order = checkout.confirm(charge)
    assert order.status == ORDER_PAID
    return order


def _support_order(db, storefront, email, name="New Buyer", company="New Buyer Co"):
    checkout = CheckoutService(
        db,
        client=PaystackClient(secret_key=TEST_SECRET, transport=FakeTransport()),
    )
    order = make_order(
        checkout,
        storefront,
        build=SUPPORT_BUILD,
        buyer_email=email,
        buyer_name=name,
        buyer_company=company,
    )
    charge = checkout.client.charge_from_webhook(
        charge_event(order.paystack_reference, order.amount_minor)
    )
    order = checkout.confirm(charge)
    assert order.status == ORDER_PAID
    return order


def _login(client, email, password):
    return client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )


def _verify(client, email, code):
    return client.post(
        "/api/v1/auth/email-verification/verify",
        json={"email": email, "code": code},
    )


def _new_buyer(db, storefront, email="new-buyer@example.com", name="New Buyer"):
    order = _sales_order(db, storefront, email, name=name, company="New Buyer Co")
    result = ProvisioningService(db).provision(order)
    user = db.execute(select(User).where(User.email == email)).scalar_one()
    profile = result.profiles[0]
    return order, result, user, profile


def _activation_message(outbox, email):
    messages = [
        message
        for message in outbox.outbox
        if message.to == email and "Email verification code" in message.body
    ]
    assert messages, f"No activation email found for {email}"
    return messages[-1]


def _activation_code(outbox, email):
    body = _activation_message(outbox, email).body
    match = re.search(r"Email verification code\s+(\d{6})", body)
    assert match, f"No six-digit code in activation email for {email}"
    return match.group(1)


def _activate(client, outbox, email):
    code = _activation_code(outbox, email)
    response = _verify(client, email, code)
    assert response.status_code == 200, response.text
    return code


def _other_org(db, slug="other-buyer", name="Other Buyer"):
    org = Organization(name=name, slug=slug)
    db.add(org)
    db.commit()
    db.refresh(org)
    return org


def _make_user(db, email, password, *, is_admin, organization_id, name="Test User"):
    user = UserRepository(db).create(
        full_name=name,
        email=email,
        password_hash=hash_password(password),
        is_admin=is_admin,
        organization_id=organization_id,
    )
    user.email_verified = True
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def storefront(db):
    org = Organization(name="NekoSalesAI Demo", slug=settings.STOREFRONT_ORG_SLUG)
    db.add(org)
    db.commit()
    db.refresh(org)
    return org


# ---------------------------------------------------------------------------
# Newly provisioned buyers: the ownership gate and the activation path
# ---------------------------------------------------------------------------


def test_new_buyer_cannot_login_until_email_verified_and_can_activate(
    db, client, outbox, storefront
):
    order, result, user, profile = _new_buyer(db, storefront, "new-buyer@example.com")

    assert user.is_admin is False
    assert user.email_verified is False
    assert user.organization_id == profile.organization_id
    assert profile.organization_id != storefront.id
    assert profile.status == PROVISION_READY
    assert profile.plan_code == order.plan_code
    assert profile.role == ROLE_SALES_AGENT
    assert result.temporary_password
    assert verify_password(result.temporary_password, user.password_hash) is True

    # The credential-delivery gap is closed: one email carries both the
    # one-time code and the temporary password.
    activation = _activation_message(outbox, order.buyer_email)
    assert result.temporary_password in activation.body
    code = _activation_code(outbox, order.buyer_email)

    # Unverified denial: a valid password is not a session.
    denied = _login(client, order.buyer_email, result.temporary_password)
    assert denied.status_code == 403
    assert "Email verification required" in denied.json()["detail"]

    # Invalid code rejected; the user stays unverified.
    invalid = _verify(client, order.buyer_email, "abcdef")
    assert invalid.status_code == 400
    assert invalid.json()["detail"] == "Invalid code."
    db.refresh(user)
    assert user.email_verified is False

    # Legitimate activation through the existing endpoint.
    activated = _verify(client, order.buyer_email, code)
    assert activated.status_code == 200, activated.text
    db.refresh(user)
    assert user.email_verified is True

    # Replay rejected: the code was consumed atomically.
    replay = _verify(client, order.buyer_email, code)
    assert replay.status_code == 400

    # Now the temporary password works after verification, but the buyer
    # must replace it before protected workspace operations.
    login = _login(client, order.buyer_email, result.temporary_password)
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["is_admin"] is False
    assert me.json()["password_is_temp"] is True

    own_before = client.get(
        f"/api/v1/organizations/{profile.organization_id}", headers=headers
    )
    assert own_before.status_code == 403, own_before.text
    assert "Password change required" in own_before.json()["detail"]

    changed = client.post(
        "/api/v1/auth/force-change-password",
        json={"new_password": "BuyerNewPass!2026"},
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    db.refresh(user)
    assert user.password_is_temp is False

    me_after = client.get("/api/v1/auth/me", headers=headers)
    assert me_after.status_code == 200, me_after.text
    assert me_after.json()["password_is_temp"] is False

    own = client.get(f"/api/v1/organizations/{profile.organization_id}", headers=headers)
    assert own.status_code == 200
    assert own.json()["id"] == profile.organization_id

    updated = client.put(
        f"/api/v1/organizations/{profile.organization_id}",
        headers=headers,
        json={"name": "New Buyer Workspace"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "New Buyer Workspace"

    # The sales desk is scoped to the buyer's own organization.
    assert client.get("/api/v1/sales-desk/conversations", headers=headers).status_code == 200
    assert client.get("/api/v1/sales-desk/approvals", headers=headers).status_code == 200
    assert client.get("/api/v1/sales-desk/follow-ups", headers=headers).status_code == 200


def test_cross_tenant_read_update_delete_denied_for_new_buyer(
    db, client, outbox, storefront
):
    order, result, user, profile = _new_buyer(
        db, storefront, "cross-buyer@example.com"
    )
    _activate(client, outbox, order.buyer_email)
    db.refresh(user)
    assert user.email_verified is True

    login = _login(client, order.buyer_email, result.temporary_password)
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["password_is_temp"] is True

    changed = client.post(
        "/api/v1/auth/force-change-password",
        json={"new_password": "CrossNewPass!2026"},
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    db.refresh(user)
    assert user.password_is_temp is False

    other = _other_org(db)

    assert client.get(f"/api/v1/organizations/{other.id}", headers=headers).status_code == 403
    assert (
        client.put(
            f"/api/v1/organizations/{other.id}",
            headers=headers,
            json={"name": "Taken Over"},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/v1/organizations/{other.id}", headers=headers).status_code == 403
    assert db.get(Organization, other.id) is not None

    listed = client.get("/api/v1/organizations", headers=headers)
    assert listed.status_code == 200
    assert [org["id"] for org in listed.json()] == [profile.organization_id]


def test_new_buyer_via_webhook_is_not_platform_admin_and_can_activate(
    db, client, outbox, storefront, monkeypatch
):
    monkeypatch.setattr(settings, "PAYSTACK_SECRET_KEY", TEST_SECRET)
    order = _sales_order(db, storefront, "webhook-buyer@example.com")
    payload = {
        "event": "charge.success",
        "data": {
            "reference": order.paystack_reference,
            "status": "success",
            "amount": order.amount_minor,
            "currency": order.currency,
            "paid_at": "2026-12-15T00:00:00Z",
            "customer": {"email": order.buyer_email},
        },
    }
    raw = json.dumps(payload).encode("utf-8")
    signature = hmac.new(
        settings.PAYSTACK_SECRET_KEY.encode("utf-8"),
        raw,
        hashlib.sha512,
    ).hexdigest()

    response = client.post(
        "/api/v1/checkout/webhook",
        content=raw,
        headers={"X-Paystack-Signature": signature},
    )
    assert response.status_code == 200, response.text

    db.refresh(order)
    assert order.status == ORDER_PAID
    profile = db.execute(
        select(WorkspaceProfile).where(WorkspaceProfile.order_id == order.id)
    ).scalar_one()
    user = db.execute(
        select(User).where(User.email == order.buyer_email)
    ).scalar_one()

    assert user.is_admin is False
    assert user.email_verified is False
    assert user.organization_id == profile.organization_id
    assert profile.status == PROVISION_READY
    db.refresh(user)
    assert user.password_is_temp is True

    # The shared provisioning hook delivered the combined activation email.

    activation = _activation_message(outbox, order.buyer_email)
    assert "Temporary password" in activation.body
    temp_match = re.search(r"Temporary password\s+(\S+)", activation.body)
    assert temp_match
    temp_password = temp_match.group(1)
    code = _activation_code(outbox, order.buyer_email)

    denied = _login(client, order.buyer_email, temp_password)
    assert denied.status_code == 403
    assert "Email verification required" in denied.json()["detail"]

    assert _verify(client, order.buyer_email, code).status_code == 200
    login = _login(client, order.buyer_email, temp_password)
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["password_is_temp"] is True




# ---------------------------------------------------------------------------
# Token and expiry behaviour
# ---------------------------------------------------------------------------


def test_expired_activation_code_is_rejected(db, client, outbox, storefront):
    order, result, user, profile = _new_buyer(db, storefront, "expired-buyer@example.com")
    code = _activation_code(outbox, order.buyer_email)

    verification = (
        db.query(EmailVerificationCode)
        .filter(EmailVerificationCode.user_id == user.id)
        .one()
    )
    verification.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()

    response = _verify(client, order.buyer_email, code)
    assert response.status_code == 400
    assert "expired" in response.json()["detail"].lower()

    db.refresh(user)
    assert user.email_verified is False
    denied = _login(client, order.buyer_email, result.temporary_password)
    assert denied.status_code == 403


def test_verification_code_is_scoped_to_its_email(db, client, outbox, storefront):
    order_a, result_a, user_a, _ = _new_buyer(db, storefront, "code-a@example.com")
    order_b, result_b, user_b, _ = _new_buyer(db, storefront, "code-b@example.com")

    code_a = _activation_code(outbox, "code-a@example.com")

    # A's code cannot be used to verify B's address.
    foreign = _verify(client, "code-b@example.com", code_a)
    assert foreign.status_code == 400
    db.refresh(user_b)
    assert user_b.email_verified is False

    # B can activate with its own code; A remains unverified.
    assert _verify(
        client, "code-b@example.com", _activation_code(outbox, "code-b@example.com")
    ).status_code == 200
    db.refresh(user_b)
    assert user_b.email_verified is True
    db.refresh(user_a)
    assert user_a.email_verified is False
    denied_a = _login(client, "code-a@example.com", result_a.temporary_password)
    assert denied_a.status_code == 403


def test_max_attempts_locks_the_activation_code(db, client, outbox, storefront):
    order, result, user, profile = _new_buyer(db, storefront, "locked-buyer@example.com")

    for _ in range(3):
        response = _verify(client, order.buyer_email, "abcdef")
        assert response.status_code == 400

    locked = _verify(
        client, order.buyer_email, _activation_code(outbox, order.buyer_email)
    )
    assert locked.status_code == 400
    assert "Too many attempts" in locked.json()["detail"]

    db.refresh(user)
    assert user.email_verified is False
    denied = _login(client, order.buyer_email, result.temporary_password)
    assert denied.status_code == 403


# ---------------------------------------------------------------------------
# Existing buyers and trusted administrators
# ---------------------------------------------------------------------------


def test_existing_verified_buyer_is_reused_without_password_reset_or_activation(
    db, client, outbox, storefront
):
    org = Organization(name="Existing Buyer", slug="existing-buyer")
    db.add(org)
    db.commit()
    db.refresh(org)

    password = "ExistingPass!2026"
    user = _make_user(
        db,
        "existing@example.com",
        password,
        is_admin=False,
        organization_id=org.id,
        name="Existing Buyer",
    )
    original_hash = user.password_hash
    activation_count_before = len(
        [m for m in outbox.outbox if "Email verification code" in m.body]
    )

    order = _sales_order(
        db, storefront, "existing@example.com", "Existing Buyer", "Existing Buyer Co"
    )
    result = ProvisioningService(db).provision(order)
    db.refresh(user)

    assert user.password_hash == original_hash
    assert result.temporary_password is None
    assert user.is_admin is False
    assert user.email_verified is True
    assert user.organization_id == org.id

    profile = result.profiles[0]
    assert profile.organization_id == org.id
    assert db.query(User).filter_by(email="existing@example.com").count() == 1
    assert db.query(WorkspaceProfile).filter_by(order_id=order.id).count() == 1

    # No second activation is sent to an already-verified returning buyer.
    activation_count_after = len(
        [m for m in outbox.outbox if "Email verification code" in m.body]
    )
    assert activation_count_after == activation_count_before

    login = _login(client, "existing@example.com", password)
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.get(f"/api/v1/organizations/{org.id}", headers=headers).status_code == 200
    assert client.get(f"/api/v1/organizations/{storefront.id}", headers=headers).status_code == 403


def test_existing_admin_buyer_remains_platform_admin_and_gets_no_activation(
    db, client, outbox, storefront
):
    org = Organization(name="Admin Buyer", slug="admin-buyer")
    db.add(org)
    db.commit()
    db.refresh(org)

    password = "AdminPass!2026"
    user = _make_user(
        db,
        "admin-buyer@example.com",
        password,
        is_admin=True,
        organization_id=org.id,
        name="Admin Buyer",
    )
    original_hash = user.password_hash
    activation_count_before = len(
        [m for m in outbox.outbox if "Email verification code" in m.body]
    )

    order = _sales_order(
        db, storefront, "admin-buyer@example.com", "Admin Buyer", "Admin Buyer Co"
    )
    result = ProvisioningService(db).provision(order)
    db.refresh(user)

    assert user.is_admin is True
    assert user.password_hash == original_hash
    assert result.temporary_password is None
    assert result.profiles[0].organization_id == org.id

    activation_count_after = len(
        [m for m in outbox.outbox if "Email verification code" in m.body]
    )
    assert activation_count_after == activation_count_before

    login = _login(client, "admin-buyer@example.com", password)
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    # Trusted platform administrators retain cross-tenant access.
    assert client.get(f"/api/v1/organizations/{storefront.id}", headers=headers).status_code == 200


# ---------------------------------------------------------------------------
# Idempotency and renewal / entitlement addition
# ---------------------------------------------------------------------------


def test_repeated_provisioning_is_idempotent_and_renewal_reuses_workspace(
    db, client, outbox, storefront
):
    order, first, user, profile = _new_buyer(db, storefront, "repeat-buyer@example.com")
    assert user.is_admin is False
    assert user.email_verified is False

    # Activate the new buyer once; the rest of the sequence must not reset the
    # password, duplicate the workspace, or send a second activation.
    _activate(client, outbox, order.buyer_email)
    db.refresh(user)
    assert user.email_verified is True

    service = ProvisioningService(db)
    original_hash = user.password_hash
    activation_count = len(
        [m for m in outbox.outbox if "Email verification code" in m.body]
    )
    profile_count = db.query(WorkspaceProfile).count()
    user_count = db.query(User).count()

    second = service.provision(order)
    assert second.created is False
    assert second.profiles[0].profile.id == profile.id
    assert second.profiles[0].api_key is None
    assert db.query(WorkspaceProfile).count() == profile_count
    assert db.query(User).count() == user_count
    assert len(
        [m for m in outbox.outbox if "Email verification code" in m.body]
    ) == activation_count

    renewal = _sales_order(
        db,
        storefront,
        order.buyer_email,
        "Repeat Buyer",
        "Repeat Buyer Co",
    )
    renewed = service.provision(renewal)
    assert renewed.created is True  # re-point, not a new workspace
    db.refresh(profile.profile)
    assert profile.id == first.profiles[0].profile.id
    assert profile.profile.order_id == renewal.id
    assert profile.api_key_hash == first.profiles[0].api_key_hash
    assert db.query(WorkspaceProfile).count() == profile_count
    assert db.query(User).count() == user_count
    assert len(
        [m for m in outbox.outbox if "Email verification code" in m.body]
    ) == activation_count

    # Adding the support agent to the same workspace reuses the buyer and adds
    # exactly one entitlement, with no duplicate user, profile or activation.
    support = _support_order(
        db, storefront, order.buyer_email, "Repeat Buyer", "Repeat Buyer Co"
    )
    with_support = service.provision(support)
    assert with_support.created is True
    roles = {
        p.role
        for p in db.query(WorkspaceProfile)
        .filter(WorkspaceProfile.organization_id == profile.organization_id)
        .all()
    }
    assert roles == {ROLE_SALES_AGENT, ROLE_SUPPORT_AGENT}
    assert db.query(User).filter_by(email=order.buyer_email).count() == 1
    assert (
        db.query(WorkspaceProfile)
        .filter(WorkspaceProfile.organization_id == profile.organization_id)
        .count()
        == 2
    )
    assert user.password_hash == original_hash
    assert len(
        [m for m in outbox.outbox if "Email verification code" in m.body]
    ) == activation_count


def test_new_multi_agent_buyer_gets_one_activation_with_all_credentials(
    db, client, outbox, storefront
):
    order = _both_order(db, storefront, "team-buyer@example.com")
    result = ProvisioningService(db).provision(order)
    user = db.execute(
        select(User).where(User.email == order.buyer_email)
    ).scalar_one()

    assert user.is_admin is False
    assert user.email_verified is False
    assert len(result.profiles) == 2
    assert {p.role for p in result.profiles} == {ROLE_SALES_AGENT, ROLE_SUPPORT_AGENT}
    assert result.profiles[0].temporary_password

    activation = _activation_message(outbox, order.buyer_email)
    assert result.profiles[0].temporary_password in activation.body
    for agent in result.profiles:
        assert agent.profile.api_key in activation.body
        assert agent.profile.widget_token in activation.body
    code = _activation_code(outbox, order.buyer_email)

    denied = _login(
        client, order.buyer_email, result.profiles[0].temporary_password
    )
    assert denied.status_code == 403

    assert _verify(client, order.buyer_email, code).status_code == 200
    login = _login(
        client, order.buyer_email, result.profiles[0].temporary_password
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["password_is_temp"] is True

    changed = client.post(
        "/api/v1/auth/force-change-password",
        json={"new_password": "TeamNewPass!2026"},
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    db.refresh(user)
    assert user.password_is_temp is False

    own = client.get(
        f"/api/v1/organizations/{result.profiles[0].profile.organization_id}",
        headers=headers,
    )
    assert own.status_code == 200
    assert client.get("/api/v1/sales-desk/conversations", headers=headers).status_code == 200


    support_profile = db.execute(
        select(WorkspaceProfile).where(
            WorkspaceProfile.organization_id
            == result.profiles[0].profile.organization_id,
            WorkspaceProfile.role == ROLE_SUPPORT_AGENT,
        )
    ).scalar_one()
    assert support_profile.status == PROVISION_READY
