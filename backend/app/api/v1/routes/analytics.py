"""Business analytics computed from persisted records.

No metric is derived from defaults or fixtures: every figure is an aggregate of
rows in this workspace, and an empty workspace returns zeros and empty lists.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.dependencies.database import get_db
from app.models.conversation import Conversation
from app.models.follow_up import FollowUp, STATUS_SENT
from app.models.order import Order
from app.models.user import User
from app.services.inventory import InventoryService

router = APIRouter(prefix="/analytics", tags=["Analytics"])


def _org(user: User) -> int:
    if user.organization_id is None:
        raise HTTPException(status_code=403, detail="No workspace attached to this account")
    return user.organization_id


@router.get("/summary")
def summary(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    org = _org(user)
    orders = select(Order).where(Order.organization_id == org)
    order_total = len(db.execute(orders).scalars().all())
    paid = db.execute(
        select(Order).where(Order.organization_id == org, Order.status == "paid")
    ).scalars().all()
    abandoned = db.execute(
        select(Order).where(
            Order.organization_id == org, Order.status == "abandoned"
        )
    ).scalars().all()
    revenue = db.execute(
        select(func.coalesce(func.sum(Order.amount_minor), 0)).where(
            Order.organization_id == org, Order.status == "paid"
        )
    ).scalar()

    conversations = db.execute(
        select(func.count()).select_from(Conversation).where(
            Conversation.organization_id == org
        )
    ).scalar()

    follow_ups_total = db.execute(
        select(func.count()).select_from(FollowUp).where(FollowUp.organization_id == org)
    ).scalar()
    follow_ups_sent = db.execute(
        select(func.count()).select_from(FollowUp).where(
            FollowUp.organization_id == org, FollowUp.status == STATUS_SENT
        )
    ).scalar()

    inventory = InventoryService(db).summary(org)

    recent = db.execute(
        select(Order.id, Order.status, Order.amount_minor, Order.created_at)
        .where(Order.organization_id == org)
        .order_by(Order.id.desc())
        .limit(10)
    ).all()

    since = datetime.now(timezone.utc) - timedelta(days=30)
    daily = db.execute(
        select(func.date(Order.created_at), func.count())
        .where(
            Order.organization_id == org,
            Order.created_at >= since,
        )
        .group_by(func.date(Order.created_at))
        .order_by(func.date(Order.created_at))
    ).all()

    return {
        "orders_total": order_total,
        "orders_paid": len(paid),
        "orders_abandoned": len(abandoned),
        "revenue_minor": int(revenue or 0),
        "conversations_total": int(conversations or 0),
        "follow_ups_total": int(follow_ups_total or 0),
        "follow_ups_sent": int(follow_ups_sent or 0),
        **inventory,
        "recent_orders": [
            {
                "id": row.id,
                "status": row.status,
                "amount_minor": row.amount_minor,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in recent
        ],
        "daily_orders_last_30_days": [
            {"day": str(day), "count": int(count)} for day, count in daily
        ],
    }
