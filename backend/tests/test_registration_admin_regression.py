"""Regression tests for public-registration privilege isolation.

The first two tests must fail on the vulnerable HEAD baseline and pass after
the one-line is_admin=False fix. The last two guard tenant ownership and
trusted platform-administrator compatibility.
"""

import re

from app.auth.security import create_access_token, hash_password
from app.mail import MemoryMailTransport, set_transport
from app.models.organization import Organization
from app.models.user import User


def _register_and_login(client, email: str, company: str):
    transport = MemoryMailTransport()
    set_transport(transport)
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "Password123!",
            "full_name": f"Owner {company}",
            "company_name": company,
        },
    )
    assert reg.status_code in (200, 201), reg.text
    msg = [m for m in transport.outbox if m.to == email][-1]
    otp = re.search(r"\b(\d{6})\b", msg.body).group(1)
    ver = client.post(
        "/api/v1/auth/email-verification/verify",
        json={"email": email, "code": otp},
    )
    assert ver.status_code == 200, ver.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password123!"},
    )
    assert login.status_code == 200, login.text
    return reg.json(), {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_public_registration_is_not_platform_admin(client, db):
    reg, hdr = _register_and_login(
        client, "stage_b_public@example.com", "Stage B Public"
    )
    assert reg["is_admin"] is False
    me = client.get("/api/v1/auth/me", headers=hdr).json()
    assert me["is_admin"] is False
    assert me["organization_id"] is not None


def test_cross_tenant_org_access_blocked_and_owner_allowed(client, db):
    _, a = _register_and_login(client, "stage_b_a@example.com", "Stage B Alpha")
    _, b = _register_and_login(client, "stage_b_b@example.com", "Stage B Beta")
    me_a = client.get("/api/v1/auth/me", headers=a).json()
    me_b = client.get("/api/v1/auth/me", headers=b).json()

    assert client.get(
        f"/api/v1/organizations/{me_a['organization_id']}", headers=a
    ).status_code == 200
    own_update = client.put(
        f"/api/v1/organizations/{me_a['organization_id']}",
        headers=a,
        json={"name": "Alpha Updated"},
    )
    assert own_update.status_code == 200
    assert own_update.json()["name"] == "Alpha Updated"

    assert client.get(
        f"/api/v1/organizations/{me_a['organization_id']}", headers=b
    ).status_code == 403
    assert client.put(
        f"/api/v1/organizations/{me_a['organization_id']}",
        headers=b,
        json={"name": "Hacked"},
    ).status_code == 403
    assert client.delete(
        f"/api/v1/organizations/{me_a['organization_id']}", headers=b
    ).status_code == 403

    orgs_b = client.get("/api/v1/organizations/", headers=b).json()
    assert [o["id"] for o in orgs_b] == [me_b["organization_id"]]


def test_payload_tenant_override_is_coerced(client, db):
    _, a = _register_and_login(client, "stage_b_c@example.com", "Stage B Charlie")
    _, b = _register_and_login(client, "stage_b_d@example.com", "Stage B Delta")
    me_a = client.get("/api/v1/auth/me", headers=a).json()
    me_b = client.get("/api/v1/auth/me", headers=b).json()

    customer = client.post(
        "/api/v1/customers/",
        headers=a,
        json={
            "first_name": "Ada",
            "last_name": "Buyer",
            "email": "ada@alpha.example",
            "organization_id": me_b["organization_id"],
        },
    )
    assert customer.status_code in (200, 201), customer.text
    assert customer.json()["organization_id"] == me_a["organization_id"]

    lead = client.post(
        "/api/v1/leads/",
        headers=a,
        json={
            "first_name": "Chidi",
            "last_name": "Lead",
            "email": "chidi@alpha.example",
            "organization_id": me_b["organization_id"],
        },
    )
    assert lead.status_code in (200, 201), lead.text
    assert lead.json()["organization_id"] == me_a["organization_id"]

    assert client.get("/api/v1/customers/", headers=b).json() == []
    assert client.get("/api/v1/leads/", headers=b).json() == []


def test_tenant_owner_and_platform_admin_compatibility(client, db):
    _, a = _register_and_login(client, "stage_b_e@example.com", "Stage B Echo")
    _, b = _register_and_login(client, "stage_b_f@example.com", "Stage B Foxtrot")
    me_a = client.get("/api/v1/auth/me", headers=a).json()
    me_b = client.get("/api/v1/auth/me", headers=b).json()

    admin_org = Organization(name="Platform Ops", slug="platform-ops-stage-b")
    db.add(admin_org)
    db.flush()
    admin = User(
        full_name="Platform Admin",
        email="stage_b_admin@nera.ai",
        password_hash=hash_password("AdminPass123!"),
        is_admin=True,
        is_active=True,
        email_verified=True,
        organization_id=admin_org.id,
    )
    db.add(admin)
    db.commit()
    admin_hdr = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}

    # A legitimate tenant owner manages their own org and cannot reach B's.
    assert client.get(
        f"/api/v1/organizations/{me_a['organization_id']}", headers=a
    ).status_code == 200
    assert client.get(
        f"/api/v1/organizations/{me_b['organization_id']}", headers=a
    ).status_code == 403

    # A trusted platform administrator retains cross-tenant access.
    assert client.get("/api/v1/organizations/", headers=admin_hdr).status_code == 200
    assert client.get(
        f"/api/v1/organizations/{me_a['organization_id']}", headers=admin_hdr
    ).status_code == 200
