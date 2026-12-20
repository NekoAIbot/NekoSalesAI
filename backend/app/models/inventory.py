"""Inventory for physical-product businesses.

Service-based businesses do not hold stock: a service item may exist with
quantity 0 and is skipped by reservation. Physical items carry ``quantity`` and
``reserved``; available is quantity - reserved and can never go negative because
every reservation uses one atomic conditional update and the table enforces the
invariant with a check constraint. Every change writes an immutable movement
row, which is the audit trail.
"""
from __future__ import annotations

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base_model import BaseModel

UNIT_PHYSICAL = "physical"
UNIT_SERVICE = "service"
UNIT_TYPES = (UNIT_PHYSICAL, UNIT_SERVICE)

REASON_PURCHASE = "purchase"
REASON_ADJUSTMENT = "adjustment"
REASON_RESERVATION = "reservation"
REASON_CONSUMPTION = "consumption"
REASON_RELEASE = "release"
REASON_RETURN = "return"
REASONS = (
    REASON_PURCHASE,
    REASON_ADJUSTMENT,
    REASON_RESERVATION,
    REASON_CONSUMPTION,
    REASON_RELEASE,
    REASON_RETURN,
)

RESERVATION_ACTIVE = "active"
RESERVATION_RELEASED = "released"
RESERVATION_CONSUMED = "consumed"
RESERVATION_STATUSES = (RESERVATION_ACTIVE, RESERVATION_RELEASED, RESERVATION_CONSUMED)


class InventoryItem(BaseModel):
    __tablename__ = "inventory_items"
    __table_args__ = (
        UniqueConstraint("organization_id", "sku", name="uq_inventory_items_org_sku"),
        CheckConstraint("quantity >= 0", name="ck_inventory_items_quantity_non_negative"),
        CheckConstraint("reserved >= 0", name="ck_inventory_items_reserved_non_negative"),
        CheckConstraint("reserved <= quantity", name="ck_inventory_items_reserved_le_quantity"),
        CheckConstraint("unit_type IN ('physical', 'service')", name="ck_inventory_items_unit_type"),
        Index("ix_inventory_items_organization_id", "organization_id"),
        Index("ix_inventory_items_organization_active", "organization_id", "active"),
    )

    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit_type: Mapped[str] = mapped_column(String(20), nullable=False, default=UNIT_PHYSICAL)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    low_stock_threshold: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    @property
    def available(self) -> int:
        return self.quantity - self.reserved


class StockMovement(BaseModel):
    """Immutable stock/audit event. quantity_delta and reserved_delta are the
    effects on the item; a reservation moves only reserved, an adjustment only
    quantity, a consumption both."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        Index("ix_stock_movements_organization_created", "organization_id", "created_at"),
        Index("ix_stock_movements_item", "item_id"),
        Index("ix_stock_movements_order", "order_id"),
    )

    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False
    )
    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"), nullable=True
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    quantity_delta: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved_delta: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reason: Mapped[str] = mapped_column(String(40), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class InventoryReservation(BaseModel):
    __tablename__ = "inventory_reservations"
    __table_args__ = (
        UniqueConstraint("order_id", "item_id", name="uq_inventory_reservations_order_item"),
        CheckConstraint("quantity > 0", name="ck_inventory_reservations_quantity_positive"),
        CheckConstraint("status IN ('active', 'released', 'consumed')", name="ck_inventory_reservations_status"),
        Index("ix_inventory_reservations_organization_status", "organization_id", "status"),
        Index("ix_inventory_reservations_order", "order_id"),
    )

    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=RESERVATION_ACTIVE)
    closed_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
