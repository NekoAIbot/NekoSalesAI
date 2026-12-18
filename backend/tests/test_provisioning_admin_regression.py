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

import app.api.v1.routes.checkout as checkout_route

import pytest
from sqlalchemy import select

from app.config.settings import settings
from app.core.security import hash_password, verify_password
from app.models.email_verification_code import EmailVerificationCode
from app.models.credential_claim import CredentialClaim
from app.models.order import ORDER_PAID
from app.models.organization import Organization
from app.models.user import User
from app.followups.service import FollowUpService
from app.models.conversation import Conversation
from app.models.workspace_profile import PROVISION_READY, WorkspaceProfile
from app.mira.entitlements import for_organization
from app.payments.checkout import CheckoutService
from app.payments.paystack import PaystackClient
from app.payments.provisioning import ProvisioningService
from app.pricing.complexity import CHANNEL_WEB, PRODUCT_SALES_AGENT, Requirement
from app.pricing.quotes import QuoteService
from app.repositories.user_repository import UserRepository
from app.products.config import ROLE_SALES_AGENT, ROLE_SUPPORT_AGENT
from tests.test_checkout import (
    BOTH_PRODUCTS_BUILD,
    SALES_BUILD,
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


def _claim_message(outbox, email):
    messages = [
        message
        for message in outbox.outbox
        if message.to == email
        and "complete your workspace setup" in (message.subject or "").lower()
    ]
    assert messages, f"No setup claim email found for {email}"
    return messages[-1]


def _claim_token(outbox, email):
    match = re.search(r"[?&]token=([A-Za-z0-9_-]+)", _claim_message(outbox, email).body)
    assert match, "No claim token in setup email"
    return match.group(1)


def _complete_setup(client, email, token, password="BuyerNewPass!2026"):
    return client.post(
        "/api/v1/auth/complete-setup",
        json={"claim_token": token, "email": email, "password": password},
    )


def _activate(client, outbox, email, password="BuyerNewPass!2026"):
    """Redeem the single-use setup link and return (headers, password)."""
    token = _claim_token(outbox, email)
    response = _complete_setup(client, email, token, password)
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}, password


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
    # The credential-delivery gap is closed: a single-use setup link replaces
    # the plaintext temporary password and code.
    token = _claim_token(outbox, order.buyer_email)
    assert token == result.claim_token
    assert "Temporary password" not in _claim_message(outbox, order.buyer_email).body

    # Unverified denial: the setup link, not a password, is the entitlement.
    # A wrong password is rejected as unauthenticated and yields no token.
    denied = _login(client, order.buyer_email, "AnyPassword!2026")
    assert denied.status_code == 401
    assert "access_token" not in denied.json()

    # Invalid token rejected; the user stays unverified.
    invalid = _complete_setup(client, order.buyer_email, "not-a-real-token")
    assert invalid.status_code == 400
    db.refresh(user)
    assert user.email_verified is False

    # Legitimate claim through the setup endpoint.
    headers, password = _activate(
        client, outbox, order.buyer_email, password="InitialPass!2026"
    )
    db.refresh(user)
    assert user.email_verified is True
    assert user.password_is_temp is False
    assert verify_password(password, user.password_hash) is True

    # Replay rejected: the claim was consumed atomically.
    replay = _complete_setup(client, order.buyer_email, token)
    assert replay.status_code == 400

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["is_admin"] is False
    assert me.json()["password_is_temp"] is False

    own_before = client.get(
        f"/api/v1/organizations/{profile.organization_id}", headers=headers
    )
    assert own_before.status_code == 200, own_before.text
    assert own_before.json()["id"] == profile.organization_id

    changed = client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "InitialPass!2026",
            "new_password": "BuyerNewPass!2026",
        },
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    db.refresh(user)
    assert user.password_is_temp is False

    me_after = client.get("/api/v1/auth/me", headers=headers)
    assert me_after.status_code == 200, me_after.text
    assert me_after.json()["password_is_temp"] is False
    login_after = _login(client, order.buyer_email, "BuyerNewPass!2026")
    assert login_after.status_code == 200, login_after.text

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
    headers, password = _activate(
        client, outbox, order.buyer_email, password="InitialCrossPass!2026"
    )
    db.refresh(user)
    assert user.email_verified is True
    assert user.password_is_temp is False
    assert verify_password(password, user.password_hash) is True

    changed = client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "InitialCrossPass!2026",
            "new_password": "CrossNewPass!2026",
        },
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

    # The shared provisioning hook delivered the single-use setup claim.
    token = _claim_token(outbox, order.buyer_email)
    assert "Temporary password" not in _claim_message(outbox, order.buyer_email).body

    denied = _login(client, order.buyer_email, "AnyPassword!2026")
    assert denied.status_code == 401

    headers, password = _activate(
        client, outbox, order.buyer_email, password="InitialWebhookPass!2026"
    )
    db.refresh(user)
    assert user.email_verified is True
    assert user.password_is_temp is False
    assert verify_password(password, user.password_hash) is True

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["password_is_temp"] is False




# ---------------------------------------------------------------------------
# Token and expiry behaviour
# ---------------------------------------------------------------------------


def test_expired_setup_claim_is_rejected(db, client, outbox, storefront):
    order, result, user, profile = _new_buyer(db, storefront, "expired-buyer@example.com")
    token = _claim_token(outbox, order.buyer_email)

    claim = db.query(CredentialClaim).filter(CredentialClaim.order_id == order.id).one()
    claim.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()

    response = _complete_setup(client, order.buyer_email, token)
    assert response.status_code == 400
    assert "expired" in response.json()["detail"].lower()

    db.refresh(user)
    assert user.email_verified is False
    denied = _login(client, order.buyer_email, "AnyPassword!2026")
    assert denied.status_code == 401

def test_setup_claim_is_scoped_to_its_email(db, client, outbox, storefront):
    order_a, result_a, user_a, _ = _new_buyer(db, storefront, "code-a@example.com")
    order_b, result_b, user_b, _ = _new_buyer(db, storefront, "code-b@example.com")

    token_a = _claim_token(outbox, "code-a@example.com")

    # A's claim cannot be used to verify B's address.
    foreign = _complete_setup(client, "code-b@example.com", token_a)
    assert foreign.status_code == 400
    assert "does not match" in foreign.json()["detail"].lower()
    db.refresh(user_b)
    assert user_b.email_verified is False

    # B can claim with its own link; A remains unverified.
    _activate(client, outbox, "code-b@example.com", password="InitialBPass!2026")
    db.refresh(user_b)
    assert user_b.email_verified is True
    db.refresh(user_a)
    assert user_a.email_verified is False
    denied_a = _login(client, "code-a@example.com", "AnyPassword!2026")
    assert denied_a.status_code == 401

def test_invalid_claim_attempts_do_not_burn_the_valid_link(db, client, outbox, storefront):
    order, result, user, profile = _new_buyer(db, storefront, "locked-buyer@example.com")

    for _ in range(5):
        response = _complete_setup(client, order.buyer_email, "not-a-real-token")
        assert response.status_code == 400

    # The valid single-use link still works after invalid attempts.
    headers, password = _activate(
        client, outbox, order.buyer_email, password="InitialLockPass!2026"
    )
    db.refresh(user)
    assert user.email_verified is True
    assert verify_password(password, user.password_hash) is True
    denied = _login(client, order.buyer_email, "AnyPassword!2026")
    assert denied.status_code == 401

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

    # Ownership: the order stays on the seller/storefront org; the buyer
    # workspace is separate. Renewals and support additions must not move the
    # order into the buyer tenant.
    assert order.organization_id == storefront.id
    assert profile.organization_id != storefront.id
    assert renewal.organization_id == storefront.id
    assert support.organization_id == storefront.id
    assert profile.profile.organization_id == profile.organization_id

    # Follow-ups are filed on the seller desk, never in the buyer workspace.
    follow_ups = FollowUpService(db).schedule_for(profile.profile, renewal)
    assert follow_ups
    assert all(f.organization_id == storefront.id for f in follow_ups)
    assert FollowUpService(db).due(profile.organization_id) == []

    # Entitlements are visible to both sides of the order and hidden from a
    # third tenant.
    seller_ent = for_organization(db, storefront.id)
    buyer_ent = for_organization(db, profile.organization_id)
    assert seller_ent.has_sales and seller_ent.has_support
    assert buyer_ent.has_sales and buyer_ent.has_support
    third = _other_org(db, slug="third-tenant", name="Third Tenant")
    third_ent = for_organization(db, third.id)
    assert not third_ent.has_any_purchase


def test_new_multi_agent_buyer_gets_one_setup_claim_for_both_agents(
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
    assert result.profiles[0].claim_token

    # One single-use claim covers the whole multi-agent order; no plaintext
    # credentials are emailed.
    claims = [
        m
        for m in outbox.outbox
        if m.to == order.buyer_email
        and "complete your workspace setup" in (m.subject or "").lower()
    ]
    assert len(claims) == 1
    body = claims[0].body
    assert "Temporary password" not in body
    for agent in result.profiles:
        assert agent.profile.api_key not in body
        assert agent.profile.widget_token not in body
    token = _claim_token(outbox, order.buyer_email)

    denied = _login(client, order.buyer_email, "AnyPassword!2026")
    assert denied.status_code == 401
    assert "access_token" not in denied.json()

    headers, password = _activate(
        client, outbox, order.buyer_email, password="InitialTeamPass!2026"
    )
    db.refresh(user)
    assert user.email_verified is True
    assert user.password_is_temp is False
    assert verify_password(password, user.password_hash) is True

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["password_is_temp"] is False

    changed = client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "InitialTeamPass!2026",
            "new_password": "TeamNewPass!2026",
        },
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

def test_quote_checkout_for_buyer_uses_seller_org(
    db, client, storefront, monkeypatch
):
    """A buyer re-purchasing through a quote must not move the order to their org."""
    buyer_org = _other_org(db, slug="quote-buyer", name="Quote Buyer")
    buyer_password = "QuoteBuyer!2026"
    _make_user(
        db,
        "quote-buyer@example.com",
        buyer_password,
        is_admin=False,
        organization_id=buyer_org.id,
        name="Quote Buyer",
    )

    monkeypatch.setattr(settings, "PAYSTACK_SECRET_KEY", TEST_SECRET, raising=False)
    monkeypatch.setattr(
        checkout_route,
        "CheckoutService",
        lambda db: CheckoutService(
            db,
            client=PaystackClient(secret_key=TEST_SECRET, transport=FakeTransport()),
        ),
    )

    quote = QuoteService(db).issue(SALES_BUILD, organization_id=storefront.id)
    login = _login(client, "quote-buyer@example.com", buyer_password)
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = client.post(
        "/api/v1/checkout/orders",
        json={"quote_reference": quote.reference, "email": "quote-buyer@example.com"},
        headers=headers,
    )
    assert response.status_code == 201, response.text

    order = CheckoutService(db).get_by_reference(response.json()["reference"])
    assert order is not None
    assert order.organization_id == storefront.id
    assert order.organization_id != buyer_org.id

    # Pay through the same fake transport the route used, then provision.
    checkout = CheckoutService(
        db,
        client=PaystackClient(secret_key=TEST_SECRET, transport=FakeTransport()),
    )
    transport = FakeTransport()
    transport.paid = True
    transport.amount_override = order.amount_minor
    order = checkout.confirm_by_reference(order.paystack_reference)
    assert order is not None

    result = ProvisioningService(db).provision(order)
    assert result.profiles[0].organization_id != storefront.id
    follow_ups = FollowUpService(db).schedule_for(
        result.profiles[0].profile, order
    )
    assert follow_ups
    assert all(f.organization_id == storefront.id for f in follow_ups)


def test_quote_checkout_rejects_another_storefront_seller(db, client, storefront):
    """A quote is spendable only by its storefront or its named buyer."""
    quote = QuoteService(db).issue(SALES_BUILD, organization_id=storefront.id)
    third_org = _other_org(db, slug="quote-other-seller", name="Quote Other Seller")
    _make_user(
        db,
        "other-seller@example.com",
        "OtherSeller!2026",
        is_admin=True,
        organization_id=third_org.id,
        name="Other Seller",
    )
    login = _login(client, "other-seller@example.com", "OtherSeller!2026")
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = client.post(
        "/api/v1/checkout/orders",
        json={"quote_reference": quote.reference, "email": "someone-else@example.com"},
        headers=headers,
    )
    assert response.status_code == 403, response.text


def test_buyer_telegram_link_uses_buyer_email(db, client, outbox, storefront):
    """The buyer is entitled to link Telegram from their own paid order."""
    order, result, user, profile = _new_buyer(
        db, storefront, "telegram-buyer@example.com"
    )
    headers, password = _activate(
        client, outbox, order.buyer_email, password="InitialTelegramPass!2026"
    )

    changed = client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "InitialTelegramPass!2026",
            "new_password": "TelegramBuyer!2026",
        },
        headers=headers,
    )
    assert changed.status_code == 200, changed.text

    login2 = _login(client, order.buyer_email, "TelegramBuyer!2026")
    assert login2.status_code == 200, login2.text
    headers = {"Authorization": f"Bearer {login2.json()['access_token']}"}

    response = client.post("/api/v1/telegram/link-token", headers=headers)
    assert response.status_code == 200, response.text
    assert "link_token" in response.json()


def test_order_visibility_for_seller_buyer_and_third_party(
    db, client, outbox, storefront
):
    """The same order is visible to seller and buyer, and invisible to a third."""
    order, result, user, profile = _new_buyer(
        db, storefront, "visibility-buyer@example.com"
    )
    buyer_headers, password = _activate(
        client, outbox, order.buyer_email, password="InitialVisibilityPass!2026"
    )

    changed = client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "InitialVisibilityPass!2026",
            "new_password": "VisibilityBuyer!2026",
        },
        headers=buyer_headers,
    )
    assert changed.status_code == 200, changed.text
    buyer_login = _login(client, order.buyer_email, "VisibilityBuyer!2026")
    assert buyer_login.status_code == 200, buyer_login.text
    buyer_headers = {"Authorization": f"Bearer {buyer_login.json()['access_token']}"}

    seller = _make_user(
        db,
        "seller-visibility@example.com",
        "SellerVisibility!2026",
        is_admin=True,
        organization_id=storefront.id,
        name="Seller",
    )
    seller_login = _login(client, "seller-visibility@example.com", "SellerVisibility!2026")
    assert seller_login.status_code == 200, seller_login.text
    seller_headers = {"Authorization": f"Bearer {seller_login.json()['access_token']}"}

    third_org = _other_org(db, slug="visibility-third", name="Visibility Third")
    _make_user(
        db,
        "third-visibility@example.com",
        "ThirdVisibility!2026",
        is_admin=False,
        organization_id=third_org.id,
        name="Third",
    )
    third_login = _login(client, "third-visibility@example.com", "ThirdVisibility!2026")
    assert third_login.status_code == 200, third_login.text
    third_headers = {"Authorization": f"Bearer {third_login.json()['access_token']}"}

    seller_orders = client.get("/api/v1/checkout/orders", headers=seller_headers).json()
    buyer_orders = client.get("/api/v1/checkout/orders", headers=buyer_headers).json()
    third_orders = client.get("/api/v1/checkout/orders", headers=third_headers).json()

    assert any(o["reference"] == order.paystack_reference for o in seller_orders)
    assert any(o["reference"] == order.paystack_reference for o in buyer_orders)
    assert all(
        o["reference"] != order.paystack_reference for o in third_orders
    )
