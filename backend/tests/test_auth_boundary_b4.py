"""Permanent B.4 authentication-boundary regression coverage.

These tests convert the B.3 probes into committed regression coverage and add
the corrected mandatory-password and API-key activation cases. They run against
the B.4 patch. On the B.2 patch they are red for the three defects this stage
corrects: the temporary-password flag/enforcement gap, the recovery-login
email-verification bypass, and the unverified API-key helper.
"""

import re
import time

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.auth.api_key import workspace_from_api_key
from app.auth.service import _generate_recovery_code, _hash_secret
from app.config.settings import settings
from app.core.security import hash_password
from app.mail.transport import MailTransport, MemoryMailTransport, set_transport
from app.models.organization import Organization
from app.models.user import User
from app.repositories.user_repository import UserRepository
from tests.test_provisioning_admin_regression import (
    _activate,
    _claim_token,
    _login,
    _make_user,
    _new_buyer,
    _other_org,
    _verify,
)


class FailingTransport(MailTransport):
    name = "failing"

    def _deliver(self, message):
        raise RuntimeError("simulated mail failure")


@pytest.fixture
def storefront(db):
    org = Organization(name="NekoSalesAI Demo", slug=settings.STOREFRONT_ORG_SLUG)
    db.add(org)
    db.commit()
    db.refresh(org)
    return org


def _wait_for_message(outbox, email, subject_fragment, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for message in outbox.outbox:
            if message.to == email and subject_fragment.lower() in message.subject.lower():
                return message
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for email to {email} containing {subject_fragment!r}")


def _email_code(outbox, email, subject_fragment):
    message = _wait_for_message(outbox, email, subject_fragment)
    match = re.search(r"\b(\d{6})\b", message.body)
    assert match, f"No six-digit code in message to {email}"
    return match.group(1)


def _wait_for_activation_message(outbox, email):
    deadline = time.time() + 5.0
    while time.time() < deadline:
        for message in outbox.outbox:
            if message.to == email and "Email verification code" in message.body:
                return message
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for activation email to {email}")


def _force_change(client, headers, new_password):
    return client.post(
        "/api/v1/auth/force-change-password",
        json={"new_password": new_password},
        headers=headers,
    )


def test_b4_claim_required_before_login_and_password_set_at_activation(
    db, client, outbox, storefront
):
    order, result, user, profile = _new_buyer(db, storefront, "b4-temp@example.com")
    db.refresh(user)
    assert user.email_verified is False
    assert user.password_is_temp is True

    # The temporary credential is not a session: the buyer must prove control
    # of the email through the single-use claim before any token is issued.
    denied = _login(client, order.buyer_email, result.temporary_password)
    assert denied.status_code == 403, denied.text
    assert "Email verification required" in denied.json()["detail"]

    # Redeeming the claim verifies the email and sets the password the buyer
    # uses from then on; there is no separate temporary-password phase.
    headers, password = _activate(
        client, outbox, order.buyer_email, password="BuyersNewPass!2026"
    )
    db.refresh(user)
    assert user.email_verified is True
    assert user.password_is_temp is False

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["password_is_temp"] is False

    own = client.get(f"/api/v1/organizations/{profile.organization_id}", headers=headers)
    assert own.status_code == 200, own.text

    # The pre-claim credential is dead; the activation password is the credential.
    old_login = _login(client, order.buyer_email, result.temporary_password)
    assert old_login.status_code == 401, old_login.text
    new_login = _login(client, order.buyer_email, password)
    assert new_login.status_code == 200, new_login.text

def test_b4_recovery_code_rejected_before_verification_and_not_consumed(
    db, client, outbox, storefront
):
    user = UserRepository(db).create(
        full_name="B4 Recovery",
        email="b4-recovery@example.com",
        password_hash=hash_password("StrongPass!2026"),
        is_admin=False,
        organization_id=storefront.id,
    )
    user.email_verified = False
    user.totp_enabled = True
    user.totp_secret = "JBSWY3DPEHPK3PXP"
    recovery_code = _generate_recovery_code()
    user.recovery_codes = _hash_secret(recovery_code)
    db.commit()
    db.refresh(user)

    def attempt():
        return client.post(
            "/api/v1/auth/login/recovery-code",
            json={
                "email": user.email,
                "password": "StrongPass!2026",
                "recovery_code": recovery_code,
            },
        )

    rejected = attempt()
    assert rejected.status_code == 403, rejected.text
    assert "Email verification required" in rejected.json()["detail"]

    # The rejected attempt must not consume the recovery code. Verify through
    # the real email-verification endpoint, then the same code must work once.
    sent = client.post(
        "/api/v1/auth/email-verification/send", json={"email": user.email}
    )
    assert sent.status_code == 200, sent.text
    code6 = _email_code(outbox, user.email, "verification code")
    assert _verify(client, user.email, code6).status_code == 200
    db.refresh(user)
    assert user.email_verified is True

    accepted = attempt()
    assert accepted.status_code == 200, accepted.text
    # The valid recovery code was consumed by the successful login.
    reused = attempt()
    assert reused.status_code == 401, reused.text


def test_b4_api_key_requires_workspace_activation(db, client, outbox, storefront):
    order, result, user, profile = _new_buyer(db, storefront, "b4-api@example.com")
    old_api_key = result.profiles[0].api_key
    assert user.email_verified is False

    # An unactivated workspace must not gain protected access through its API
    # key. The key is a machine credential; the gate is the workspace activation
    # anchor (the paying buyer's verified email), not the buyer's session.
    with pytest.raises(HTTPException) as exc:
        workspace_from_api_key(x_api_key=old_api_key, db=db)
    assert exc.value.status_code == 401

    # Claiming verifies the buyer, activates the workspace and rotates the key;
    # the response carries the new credential, which is the one that now works.
    token = _claim_token(outbox, order.buyer_email)
    setup = client.post(
        "/api/v1/auth/complete-setup",
        json={
            "claim_token": token,
            "email": order.buyer_email,
            "password": "ApiPass!2026",
        },
    )
    assert setup.status_code == 200, setup.text
    api_key = setup.json()["api_key"]
    db.refresh(user)
    assert user.email_verified is True

    matched = workspace_from_api_key(x_api_key=api_key, db=db)
    assert matched.id == profile.id
    assert matched.organization_id == profile.organization_id

    # The pre-claim key was rotated by the claim and must not keep working.
    with pytest.raises(HTTPException):
        workspace_from_api_key(x_api_key=old_api_key, db=db)

    # A second workspace resolves to its own profile, never the first.
    order2, result2, user2, profile2 = _new_buyer(
        db, storefront, "b4-api2@example.com"
    )
    with pytest.raises(HTTPException) as exc2:
        workspace_from_api_key(x_api_key=result2.profiles[0].api_key, db=db)
    assert exc2.value.status_code == 401
    token2 = _claim_token(outbox, order2.buyer_email)
    setup2 = client.post(
        "/api/v1/auth/complete-setup",
        json={
            "claim_token": token2,
            "email": order2.buyer_email,
            "password": "ApiPass2!2026",
        },
    )
    assert setup2.status_code == 200, setup2.text
    matched2 = workspace_from_api_key(x_api_key=setup2.json()["api_key"], db=db)
    assert matched2.id == profile2.id
    assert matched2.organization_id == profile2.organization_id
    assert matched2.organization_id != profile.organization_id

def test_b4_mail_failure_fail_closed(db, client, storefront):
    set_transport(FailingTransport())
    try:
        order, result, user, profile = _new_buyer(
            db, storefront, "b4-mail-fail@example.com"
        )
        assert user.email_verified is False
        denied = _login(client, order.buyer_email, result.temporary_password)
        assert denied.status_code == 403
        assert "Email verification required" in denied.json()["detail"]
    finally:
        set_transport(MemoryMailTransport())


def test_b4_activation_secrets_not_in_logs(db, client, outbox, storefront, caplog):
    with caplog.at_level("DEBUG"):
        order, result, user, profile = _new_buyer(
            db, storefront, "b4-log-secrets@example.com"
        )
    message = _wait_for_message(
        outbox, order.buyer_email, "complete your workspace setup"
    )
    match = re.search(r"[?&]token=([A-Za-z0-9_-]+)", message.body)
    assert match
    token = match.group(1)

    # The claim link carries no plaintext password or email code any more.
    assert "Temporary password" not in message.body
    assert "Email verification code" not in message.body

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert token not in text

def test_b4_resend_and_reset_do_not_bypass_verification(
    db, client, outbox, storefront
):
    order, result, user, profile = _new_buyer(
        db, storefront, "b4-reset-resend@example.com"
    )
    resend = client.post(
        "/api/v1/auth/email-verification/send", json={"email": order.buyer_email}
    )
    # The 60-second cooldown is a rate limit, not a bypass. The original
    # claim remains the valid path.
    assert resend.status_code in (200, 400), resend.text
    if resend.status_code == 400:
        assert "wait" in resend.text.lower()

    denied = _login(client, order.buyer_email, result.temporary_password)
    assert denied.status_code == 403
    assert "Email verification required" in denied.json()["detail"]

    # Claiming is still required after a resend; it also sets the password.
    headers, password = _activate(
        client, outbox, order.buyer_email, password="ResendPass!2026"
    )
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    assert _login(client, order.buyer_email, password).status_code == 200

    # A password reset on a fresh buyer must not clear the email gate.
    order2, result2, user2, profile2 = _new_buyer(
        db, storefront, "b4-reset-fresh@example.com"
    )
    forgot = client.post(
        "/api/v1/auth/forgot-password", json={"email": order2.buyer_email}
    )
    assert forgot.status_code == 200, forgot.text
    reset_message = _wait_for_message(
        outbox, order2.buyer_email, "Reset your NekoSalesAI password"
    )
    token_match = re.search(r"token=([A-Za-z0-9_-]+)", reset_message.body)
    assert token_match
    reset = client.post(
        "/api/v1/auth/reset-password",
        json={"token": token_match.group(1), "new_password": "ResetNewPass!2026"},
    )
    assert reset.status_code == 200, reset.text
    after_reset = _login(client, order2.buyer_email, "ResetNewPass!2026")
    assert after_reset.status_code == 403, after_reset.text

def test_b4_existing_verified_customer_retains_access(db, client, storefront):
    customer_org = _other_org(db, "b4-customer", "B4 Customer")
    _make_user(
        db,
        "b4-customer@example.com",
        "CustomerPass!2026",
        is_admin=False,
        organization_id=customer_org.id,
    )
    login = _login(client, "b4-customer@example.com", "CustomerPass!2026")
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["email_verified"] is True
    assert me.json()["password_is_temp"] is False
    own = client.get(f"/api/v1/organizations/{customer_org.id}", headers=headers)
    assert own.status_code == 200, own.text
    cross = client.get(f"/api/v1/organizations/{storefront.id}", headers=headers)
    assert cross.status_code == 403, cross.text


def test_b4_existing_admin_buyer_retains_admin_access(db, client, storefront):
    admin_org = _other_org(db, "b4-admin", "B4 Admin")
    _make_user(
        db,
        "b4-admin@example.com",
        "AdminPass!2026",
        is_admin=True,
        organization_id=admin_org.id,
    )
    login = _login(client, "b4-admin@example.com", "AdminPass!2026")
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["is_admin"] is True
    assert me.json()["email_verified"] is True
    assert me.json()["password_is_temp"] is False
    own = client.get(f"/api/v1/organizations/{admin_org.id}", headers=headers)
    assert own.status_code == 200, own.text