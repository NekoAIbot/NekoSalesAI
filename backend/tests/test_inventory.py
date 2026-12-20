"""Inventory capabilities: stock, reservations, overselling, permissions, audit."""
import threading

import pytest
from sqlalchemy import select

from app.core.security.password import hash_password
from app.models.order import ORDER_PAID, Order
from app.models.organization import Organization
from app.models.user import User


PASSWORD = "InvPass!2026"


def _user(db, org_id, email, active=True):
    user = User(
        organization_id=org_id,
        email=email,
        full_name=email.split("@")[0].title(),
        password_hash=hash_password(PASSWORD),
        email_verified=True,
        is_active=active,
        is_admin=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _login(client, email):
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _order(db, org_id, email, amount, status=ORDER_PAID, ref=None):
    order = Order(
        organization_id=org_id,
        paystack_reference=ref or f"po-{email}-{amount}-{status}",
        plan_code="sales_agent",
        plan_name="Sales Agent",
        billing_period="monthly",
        amount_minor=amount,
        currency="NGN",
        buyer_email=email,
        status=status,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


@pytest.fixture
def team(db, organization):
    owner = _user(db, organization.id, "owner@example.com")
    staff = _user(db, organization.id, "staff@example.com")
    return owner, staff


@pytest.fixture
def owner_headers(client, team):
    return _login(client, "owner@example.com")


@pytest.fixture
def staff_headers(client, team):
    return _login(client, "staff@example.com")


@pytest.fixture
def other_org(db):
    org = Organization(name="Other", slug="other-org")
    db.add(org)
    db.commit()
    db.refresh(org)
    return org


@pytest.fixture
def other_headers(client, db, other_org):
    _user(db, other_org.id, "other@example.com")
    return _login(client, "other@example.com")


def _item(client, headers, sku, quantity=10, threshold=3, unit_type="physical"):
    response = client.post(
        "/api/v1/inventory/items",
        json={
            "sku": sku,
            "name": f"Item {sku}",
            "unit_type": unit_type,
            "quantity": quantity,
            "low_stock_threshold": threshold,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_list_and_adjust_with_audit_trail(client, db, organization, owner_headers):
    created = _item(client, owner_headers, "SKU-1", quantity=10, threshold=3)
    assert created["available"] == 10
    assert created["reserved"] == 0

    item_id = created["id"]
    adjusted = client.post(
        f"/api/v1/inventory/items/{item_id}/adjust",
        json={"delta": 5, "reason": "adjustment", "note": "restock"},
        headers=owner_headers,
    )
    assert adjusted.status_code == 200, adjusted.text
    assert adjusted.json()["quantity"] == 15
    assert adjusted.json()["available"] == 15

    movements = client.get(
        f"/api/v1/inventory/movements?item_id={item_id}", headers=owner_headers
    ).json()
    reasons = [row["reason"] for row in movements]
    assert "purchase" in reasons and "adjustment" in reasons
    adjustment = [row for row in movements if row["reason"] == "adjustment"][0]
    assert adjustment["quantity_delta"] == 5
    assert adjustment["reserved_delta"] == 0


def test_adjust_cannot_make_stock_negative(client, owner_headers):
    item = _item(client, owner_headers, "SKU-NEG", quantity=3)
    response = client.post(
        f"/api/v1/inventory/items/{item['id']}/adjust",
        json={"delta": -99, "reason": "adjustment"},
        headers=owner_headers,
    )
    assert response.status_code == 409
    listed = client.get("/api/v1/inventory/items", headers=owner_headers).json()
    current = [row for row in listed if row["id"] == item["id"]][0]
    assert current["quantity"] == 3


def test_reservation_links_order_and_releases(
    client, db, organization, owner_headers
):
    item = _item(client, owner_headers, "SKU-RES", quantity=10, threshold=2)
    order = _order(db, organization.id, "buyer@example.com", 50000)

    reserved = client.post(
        "/api/v1/inventory/reservations",
        json={"order_id": order.id, "lines": [{"item_id": item["id"], "quantity": 4}]},
        headers=owner_headers,
    )
    assert reserved.status_code == 201, reserved.text
    assert len(reserved.json()) == 1

    item_after = client.get(
        f"/api/v1/inventory/items/{item['id']}", headers=owner_headers
    ).json()
    assert item_after["reserved"] == 4
    assert item_after["available"] == 6

    released = client.post(
        f"/api/v1/inventory/orders/{order.id}/release", headers=owner_headers
    )
    assert released.status_code == 200
    assert released.json()["released"] == 1

    item_released = client.get(
        f"/api/v1/inventory/items/{item['id']}", headers=owner_headers
    ).json()
    assert item_released["reserved"] == 0
    assert item_released["available"] == 10

    # Idempotent: a second release closes nothing.
    again = client.post(f"/api/v1/inventory/orders/{order.id}/release", headers=owner_headers)
    assert again.status_code == 200
    assert again.json()["released"] == 0


def test_oversell_rolls_back_partial_reservation(client, db, organization, owner_headers):
    first = _item(client, owner_headers, "SKU-A", quantity=8, threshold=0)
    second = _item(client, owner_headers, "SKU-B", quantity=5, threshold=0)
    order = _order(db, organization.id, "oversell@example.com", 90000)

    response = client.post(
        "/api/v1/inventory/reservations",
        json={
            "order_id": order.id,
            "lines": [
                {"item_id": first["id"], "quantity": 8},
                {"item_id": second["id"], "quantity": 20},
            ],
        },
        headers=owner_headers,
    )
    assert response.status_code == 409

    first_after = client.get(
        f"/api/v1/inventory/items/{first['id']}", headers=owner_headers
    ).json()
    second_after = client.get(
        f"/api/v1/inventory/items/{second['id']}", headers=owner_headers
    ).json()
    assert first_after["reserved"] == 0
    assert second_after["reserved"] == 0


def test_consume_decrements_quantity_and_reserved(client, db, organization, owner_headers):
    item = _item(client, owner_headers, "SKU-CONSUME", quantity=10, threshold=1)
    order = _order(db, organization.id, "consume@example.com", 70000)
    reserved = client.post(
        "/api/v1/inventory/reservations",
        json={"order_id": order.id, "lines": [{"item_id": item["id"], "quantity": 3}]},
        headers=owner_headers,
    )
    assert reserved.status_code == 201

    consumed = client.post(f"/api/v1/inventory/orders/{order.id}/consume", headers=owner_headers)
    assert consumed.status_code == 200
    assert consumed.json()["consumed"] == 1

    item_after = client.get(
        f"/api/v1/inventory/items/{item['id']}", headers=owner_headers
    ).json()
    assert item_after["quantity"] == 7
    assert item_after["reserved"] == 0
    assert item_after["available"] == 7


def test_service_item_requires_no_stock(client, db, organization, owner_headers):
    service = _item(
        client, owner_headers, "SVC-1", quantity=0, threshold=0, unit_type="service"
    )
    order = _order(db, organization.id, "service@example.com", 30000)
    reserved = client.post(
        "/api/v1/inventory/reservations",
        json={"order_id": order.id, "lines": [{"item_id": service["id"], "quantity": 1}]},
        headers=owner_headers,
    )
    assert reserved.status_code == 201
    assert reserved.json() == []

    summary = client.get("/api/v1/inventory/summary", headers=owner_headers).json()
    assert summary["stock_on_hand"] == 0
    assert summary["low_stock_items"] == 0


def test_staff_can_operate_but_not_configure(client, db, organization, staff_headers, owner_headers):
    item = _item(client, owner_headers, "SKU-PERM", quantity=5)

    assert client.get("/api/v1/inventory/items", headers=staff_headers).status_code == 200
    assert client.post(
        "/api/v1/inventory/items",
        json={"sku": "X", "name": "X", "quantity": 1},
        headers=staff_headers,
    ).status_code == 403

    order = _order(db, organization.id, "perm@example.com", 10000)
    reserved = client.post(
        "/api/v1/inventory/reservations",
        json={"order_id": order.id, "lines": [{"item_id": item["id"], "quantity": 1}]},
        headers=staff_headers,
    )
    assert reserved.status_code == 201

    # A non-owner cannot adjust stock.
    denied = client.post(
        f"/api/v1/inventory/items/{item['id']}/adjust",
        json={"delta": 1, "reason": "adjustment"},
        headers=staff_headers,
    )
    assert denied.status_code == 403


def test_low_stock_and_dashboard_summary(client, db, organization, owner_headers):
    low = _item(client, owner_headers, "SKU-LOW", quantity=4, threshold=5)
    healthy = _item(client, owner_headers, "SKU-OK", quantity=50, threshold=2)

    low_stock = client.get("/api/v1/inventory/low-stock", headers=owner_headers).json()
    assert [row["id"] for row in low_stock] == [low["id"]]

    summary = client.get("/api/v1/inventory/summary", headers=owner_headers).json()
    assert summary["items_active"] == 2
    assert summary["low_stock_items"] == 1
    assert summary["stock_on_hand"] == 54


def test_cross_tenant_access_is_denied(client, db, organization, other_headers, owner_headers):
    item = _item(client, owner_headers, "SKU-TENANT", quantity=5)
    assert client.get(
        f"/api/v1/inventory/items/{item['id']}", headers=other_headers
    ).status_code == 404
    assert client.get("/api/v1/inventory/items", headers=other_headers).json() == []
    assert client.post(
        "/api/v1/inventory/reservations",
        json={"order_id": 1, "lines": [{"item_id": item["id"], "quantity": 1}]},
        headers=other_headers,
    ).status_code == 404


def test_analytics_use_persisted_records(client, db, organization, owner_headers, other_headers):
    paid = _order(db, organization.id, "analytic-paid@example.com", 12345)
    _order(db, organization.id, "analytic-pending@example.com", 999, status="pending")

    data = client.get("/api/v1/analytics/summary", headers=owner_headers).json()
    assert data["orders_total"] == 2
    assert data["orders_paid"] == 1
    assert data["revenue_minor"] == 12345
    assert any(row["id"] == paid.id for row in data["recent_orders"])

    empty = client.get("/api/v1/analytics/summary", headers=other_headers).json()
    assert empty["orders_total"] == 0
    assert empty["revenue_minor"] == 0
    assert empty["recent_orders"] == []


def test_second_buyer_cannot_take_the_last_unit(client, db, organization, owner_headers):
    """The reservation is one atomic conditional update, so a second buyer
    cannot acquire the same final unit even though both read the same stock."""
    item = _item(client, owner_headers, "SKU-LAST", quantity=1, threshold=0)
    first_order = _order(db, organization.id, "last-a@test.example", 1000)
    second_order = _order(db, organization.id, "last-b@test.example", 2000)

    first = client.post(
        "/api/v1/inventory/reservations",
        json={"order_id": first_order.id, "lines": [{"item_id": item["id"], "quantity": 1}]},
        headers=owner_headers,
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/inventory/reservations",
        json={"order_id": second_order.id, "lines": [{"item_id": item["id"], "quantity": 1}]},
        headers=owner_headers,
    )
    assert second.status_code == 409

    final = client.get(f"/api/v1/inventory/items/{item['id']}", headers=owner_headers).json()
    assert final["reserved"] == 1
    assert final["available"] == 0
