"""Inventory transactions and their audit trail."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.inventory import (
    REASON_ADJUSTMENT,
    REASON_CONSUMPTION,
    REASON_PURCHASE,
    REASON_RELEASE,
    RESERVATION_ACTIVE,
    RESERVATION_CONSUMED,
    RESERVATION_RELEASED,
    UNIT_PHYSICAL,
    UNIT_SERVICE,
    InventoryItem,
    InventoryReservation,
    StockMovement,
)
from app.models.order import ORDER_PAID, Order
from app.models.user import User


class InventoryError(Exception):
    """Base class for expected inventory failures."""


class NotFoundError(InventoryError):
    pass


class InsufficientStockError(InventoryError):
    pass


class InvalidStateError(InventoryError):
    pass


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


class InventoryService:
    def __init__(self, db: Session):
        self.db = db

    # -- reads -------------------------------------------------------------
    def get_item(self, org_id: int, item_id: int, include_inactive: bool = False) -> InventoryItem:
        item = self.db.execute(
            select(InventoryItem).where(
                InventoryItem.id == item_id,
                InventoryItem.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if item is None or (not include_inactive and not item.active):
            raise NotFoundError("Inventory item not found")
        return item

    def list_items(
        self,
        org_id: int,
        include_inactive: bool = False,
        low_stock_only: bool = False,
    ) -> list[InventoryItem]:
        stmt = select(InventoryItem).where(InventoryItem.organization_id == org_id)
        if not include_inactive:
            stmt = stmt.where(InventoryItem.active.is_(True))
        if low_stock_only:
            stmt = stmt.where(
                InventoryItem.unit_type == UNIT_PHYSICAL,
                (InventoryItem.quantity - InventoryItem.reserved)
                <= InventoryItem.low_stock_threshold,
            )
        return list(self.db.execute(stmt.order_by(InventoryItem.id)).scalars())

    def low_stock(self, org_id: int) -> list[InventoryItem]:
        return self.list_items(org_id, low_stock_only=True)

    def reservations_for_order(self, org_id: int, order_id: int) -> list[InventoryReservation]:
        return list(
            self.db.execute(
                select(InventoryReservation)
                .where(
                    InventoryReservation.organization_id == org_id,
                    InventoryReservation.order_id == order_id,
                )
                .order_by(InventoryReservation.id)
            )
            .scalars()
        )

    def movements_for(
        self,
        org_id: int,
        item_id: int | None = None,
        order_id: int | None = None,
        limit: int = 100,
    ) -> list[StockMovement]:
        stmt = select(StockMovement).where(StockMovement.organization_id == org_id)
        if item_id is not None:
            stmt = stmt.where(StockMovement.item_id == item_id)
        if order_id is not None:
            stmt = stmt.where(StockMovement.order_id == order_id)
        return list(
            self.db.execute(stmt.order_by(StockMovement.id.desc()).limit(limit)).scalars()
        )

    # -- writes ------------------------------------------------------------
    def create_item(
        self,
        org_id: int,
        *,
        sku: str,
        name: str,
        description: str | None,
        unit_type: str,
        quantity: int,
        low_stock_threshold: int,
        user_id: int | None,
    ) -> InventoryItem:
        item = InventoryItem(
            organization_id=org_id,
            sku=sku,
            name=name,
            description=description,
            unit_type=unit_type,
            quantity=quantity,
            reserved=0,
            low_stock_threshold=low_stock_threshold,
            active=True,
        )
        self.db.add(item)
        self.db.flush()
        if quantity:
            self.db.add(
                StockMovement(
                    organization_id=org_id,
                    item_id=item.id,
                    quantity_delta=quantity,
                    reserved_delta=0,
                    reason=REASON_PURCHASE,
                    note="Initial stock",
                    created_by_id=user_id,
                )
            )
        self.db.commit()
        self.db.refresh(item)
        return item

    def update_item(
        self,
        org_id: int,
        item_id: int,
        *,
        sku: str | None = None,
        name: str | None = None,
        description: str | None = None,
        unit_type: str | None = None,
        low_stock_threshold: int | None = None,
        active: bool | None = None,
    ) -> InventoryItem:
        item = self.get_item(org_id, item_id, include_inactive=True)
        if sku is not None:
            item.sku = sku
        if name is not None:
            item.name = name
        if description is not None:
            item.description = description
        if unit_type is not None:
            item.unit_type = unit_type
        if low_stock_threshold is not None:
            item.low_stock_threshold = low_stock_threshold
        if active is not None:
            item.active = active
        self.db.commit()
        self.db.refresh(item)
        return item

    def adjust(
        self,
        org_id: int,
        item_id: int,
        *,
        delta: int,
        reason: str,
        note: str | None,
        order_id: int | None,
        user_id: int | None,
    ) -> tuple[InventoryItem, StockMovement]:
        if delta == 0:
            raise InvalidStateError("Adjustment must not be zero")
        item = self.get_item(org_id, item_id, include_inactive=True)
        result = self.db.execute(
            update(InventoryItem)
            .where(
                InventoryItem.id == item_id,
                InventoryItem.organization_id == org_id,
                InventoryItem.quantity + delta >= 0,
            )
            .values(quantity=InventoryItem.quantity + delta)
        )
        if result.rowcount == 0:
            raise InsufficientStockError("Adjustment would make stock negative")
        movement = StockMovement(
            organization_id=org_id,
            item_id=item_id,
            order_id=order_id,
            quantity_delta=delta,
            reserved_delta=0,
            reason=reason,
            note=note,
            created_by_id=user_id,
        )
        self.db.add(movement)
        self.db.commit()
        self.db.refresh(item)
        return item, movement

    def reserve_for_order(
        self,
        org_id: int,
        order_id: int,
        lines: list[tuple[int, int]],
        user_id: int | None,
    ) -> list[InventoryReservation]:
        order = self.db.get(Order, order_id)
        if order is None or order.organization_id != org_id:
            raise NotFoundError("Order not found")
        if order.status != ORDER_PAID:
            raise InvalidStateError("Only paid orders can reserve inventory")

        reservations: list[InventoryReservation] = []
        try:
            for item_id, quantity in lines:
                item = self.get_item(org_id, item_id)
                if item.unit_type == UNIT_SERVICE:
                    continue  # service businesses do not hold stock
                existing = self.db.execute(
                    select(InventoryReservation).where(
                        InventoryReservation.order_id == order_id,
                        InventoryReservation.item_id == item_id,
                        InventoryReservation.status == RESERVATION_ACTIVE,
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    raise InvalidStateError("Order already reserves this item")
                result = self.db.execute(
                    update(InventoryItem)
                    .where(
                        InventoryItem.id == item_id,
                        InventoryItem.organization_id == org_id,
                        InventoryItem.reserved + quantity <= InventoryItem.quantity,
                    )
                    .values(reserved=InventoryItem.reserved + quantity)
                )
                if result.rowcount == 0:
                    raise InsufficientStockError(f"Insufficient stock for {item.sku}")
                reservation = InventoryReservation(
                    organization_id=org_id,
                    order_id=order_id,
                    item_id=item_id,
                    quantity=quantity,
                    status=RESERVATION_ACTIVE,
                )
                self.db.add(reservation)
                self.db.flush()
                self.db.add(
                    StockMovement(
                        organization_id=org_id,
                        item_id=item_id,
                        order_id=order_id,
                        quantity_delta=0,
                        reserved_delta=quantity,
                        reason="reservation",
                        note="Reserved for paid order",
                        created_by_id=user_id,
                    )
                )
                reservations.append(reservation)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return reservations

    def _close_active(
        self,
        org_id: int,
        order_id: int,
        *,
        new_status: str,
        reason: str,
        note: str,
        user_id: int | None,
        consume: bool,
    ) -> int:
        reservations = self.reservations_for_order(org_id, order_id)
        active = [r for r in reservations if r.status == RESERVATION_ACTIVE]
        for reservation in active:
            quantity = reservation.quantity
            if consume:
                result = self.db.execute(
                    update(InventoryItem)
                    .where(
                        InventoryItem.id == reservation.item_id,
                        InventoryItem.quantity >= quantity,
                        InventoryItem.reserved >= quantity,
                    )
                    .values(
                        quantity=InventoryItem.quantity - quantity,
                        reserved=InventoryItem.reserved - quantity,
                    )
                )
            else:
                result = self.db.execute(
                    update(InventoryItem)
                    .where(
                        InventoryItem.id == reservation.item_id,
                        InventoryItem.reserved >= quantity,
                    )
                    .values(reserved=InventoryItem.reserved - quantity)
                )
            if result.rowcount == 0:
                raise InsufficientStockError("Cannot close reservation")
            reservation.status = new_status
            reservation.closed_at = _now()
            self.db.add(
                StockMovement(
                    organization_id=org_id,
                    item_id=reservation.item_id,
                    order_id=order_id,
                    quantity_delta=-quantity if consume else 0,
                    reserved_delta=-quantity,
                    reason=reason,
                    note=note,
                    created_by_id=user_id,
                )
            )
        self.db.commit()
        return len(active)

    def release_order(
        self,
        org_id: int,
        order_id: int,
        *,
        user_id: int | None = None,
        note: str = "Order cancelled or reservation released",
    ) -> int:
        return self._close_active(
            org_id,
            order_id,
            new_status=RESERVATION_RELEASED,
            reason=REASON_RELEASE,
            note=note,
            user_id=user_id,
            consume=False,
        )

    def consume_order(
        self,
        org_id: int,
        order_id: int,
        *,
        user_id: int | None = None,
        note: str = "Order fulfilled",
    ) -> int:
        return self._close_active(
            org_id,
            order_id,
            new_status=RESERVATION_CONSUMED,
            reason=REASON_CONSUMPTION,
            note=note,
            user_id=user_id,
            consume=True,
        )

    def summary(self, org_id: int) -> dict:
        items_active = self.db.execute(
            select(InventoryItem).where(
                InventoryItem.organization_id == org_id,
                InventoryItem.active.is_(True),
            )
        ).scalars().all()
        low = sum(
            1
            for item in items_active
            if item.unit_type == UNIT_PHYSICAL
            and item.quantity - item.reserved <= item.low_stock_threshold
        )
        active_reservations = self.db.execute(
            select(InventoryReservation).where(
                InventoryReservation.organization_id == org_id,
                InventoryReservation.status == RESERVATION_ACTIVE,
            )
        ).scalars().all()
        movements = self.db.execute(
            select(StockMovement).where(StockMovement.organization_id == org_id)
        ).scalars().all()
        return {
            "items_active": len(items_active),
            "low_stock_items": low,
            "active_reservations": len(active_reservations),
            "stock_movements_total": len(movements),
            "stock_on_hand": sum(
                i.quantity for i in items_active if i.unit_type == UNIT_PHYSICAL
            ),
        }
