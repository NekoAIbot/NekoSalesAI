"""Owner and staff inventory API.

Tenant scope is always current_user.organization_id. Item settings, thresholds
and adjustments are owner-only (or platform admin); reservations, release and
consume are available to any active workspace member, because fulfilment is
operational work. Cross-tenant ids return 404.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.dependencies.database import get_db
from app.models.inventory import InventoryItem, InventoryReservation
from app.models.user import User
from app.schemas.inventory import (
    InventoryItemCreate,
    InventoryItemResponse,
    InventoryItemUpdate,
    InventorySummary,
    MovementResponse,
    ReservationCreate,
    ReservationResponse,
    StockAdjustment,
)
from app.services.inventory import (
    InsufficientStockError,
    InventoryError,
    InventoryService,
    NotFoundError,
)

router = APIRouter(prefix="/inventory", tags=["Inventory"])


def _org(user: User) -> int:
    if user.organization_id is None:
        raise HTTPException(status_code=403, detail="No workspace attached to this account")
    return user.organization_id


def _is_manager(db: Session, user: User) -> bool:
    if user.is_admin:
        return True
    owner = db.execute(
        select(User)
        .where(
            User.organization_id == user.organization_id,
            User.is_active.is_(True),
        )
        .order_by(User.id)
        .limit(1)
    ).scalar_one_or_none()
    return owner is not None and owner.id == user.id


def _manager(db: Session, user: User) -> None:
    if not _is_manager(db, user):
        raise HTTPException(status_code=403, detail="Workspace owner or platform admin required")


def _error(exc: InventoryError) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, InsufficientStockError):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=409, detail=str(exc))


@router.get("/items")
def list_items(
    include_inactive: bool = False,
    low_stock_only: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    items = InventoryService(db).list_items(
        org, include_inactive=include_inactive, low_stock_only=low_stock_only
    )
    return [InventoryItemResponse.model_validate(i) for i in items]


@router.post("/items", status_code=status.HTTP_201_CREATED)
def create_item(
    payload: InventoryItemCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    _manager(db, user)
    item = InventoryService(db).create_item(
        org,
        sku=payload.sku,
        name=payload.name,
        description=payload.description,
        unit_type=payload.unit_type,
        quantity=payload.quantity,
        low_stock_threshold=payload.low_stock_threshold,
        user_id=user.id,
    )
    return InventoryItemResponse.model_validate(item)


@router.get("/items/{item_id}")
def get_item(
    item_id: int,
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    try:
        item = InventoryService(db).get_item(org, item_id, include_inactive=include_inactive)
    except InventoryError as exc:
        raise _error(exc) from exc
    return InventoryItemResponse.model_validate(item)


@router.patch("/items/{item_id}")
def update_item(
    item_id: int,
    payload: InventoryItemUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    _manager(db, user)
    try:
        item = InventoryService(db).update_item(
            org,
            item_id,
            sku=payload.sku,
            name=payload.name,
            description=payload.description,
            unit_type=payload.unit_type,
            low_stock_threshold=payload.low_stock_threshold,
            active=payload.active,
        )
    except InventoryError as exc:
        raise _error(exc) from exc
    return InventoryItemResponse.model_validate(item)


@router.post("/items/{item_id}/adjust")
def adjust_stock(
    item_id: int,
    payload: StockAdjustment,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    _manager(db, user)
    try:
        item, _movement = InventoryService(db).adjust(
            org,
            item_id,
            delta=payload.delta,
            reason=payload.reason,
            note=payload.note,
            order_id=payload.order_id,
            user_id=user.id,
        )
    except InventoryError as exc:
        raise _error(exc) from exc
    return InventoryItemResponse.model_validate(item)


@router.get("/low-stock")
def low_stock(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    items = InventoryService(db).low_stock(org)
    return [InventoryItemResponse.model_validate(i) for i in items]


@router.get("/movements")
def movements(
    item_id: int | None = None,
    order_id: int | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    rows = InventoryService(db).movements_for(org, item_id=item_id, order_id=order_id, limit=limit)
    return [MovementResponse.model_validate(m) for m in rows]


@router.get("/reservations")
def list_reservations(
    order_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    service = InventoryService(db)
    if order_id is not None:
        rows = service.reservations_for_order(org, order_id)
    else:
        from app.models.inventory import RESERVATION_ACTIVE

        rows = list(
            db.execute(
                select(InventoryReservation)
                .where(
                    InventoryReservation.organization_id == org,
                    InventoryReservation.status == RESERVATION_ACTIVE,
                )
                .order_by(InventoryReservation.id)
            ).scalars()
        )
    return [ReservationResponse.model_validate(r) for r in rows]


@router.post("/reservations", status_code=status.HTTP_201_CREATED)
def reserve(
    payload: ReservationCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    try:
        rows = InventoryService(db).reserve_for_order(
            org,
            payload.order_id,
            [(line.item_id, line.quantity) for line in payload.lines],
            user.id,
        )
    except InventoryError as exc:
        raise _error(exc) from exc
    return [ReservationResponse.model_validate(r) for r in rows]


@router.post("/orders/{order_id}/release")
def release_order(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    count = InventoryService(db).release_order(org, order_id, user_id=user.id)
    return {"released": count}


@router.post("/orders/{order_id}/consume")
def consume_order(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    count = InventoryService(db).consume_order(org, order_id, user_id=user.id)
    return {"consumed": count}


@router.get("/summary", response_model=InventorySummary)
def summary(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    return InventorySummary(**InventoryService(db).summary(org))
