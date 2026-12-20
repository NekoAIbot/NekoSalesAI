"""Inventory schemas."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.models.inventory import UNIT_TYPES


class InventoryItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    unit_type: Literal["physical", "service"] = "physical"
    quantity: int = Field(default=0, ge=0)
    low_stock_threshold: int = Field(default=0, ge=0)


class InventoryItemUpdate(BaseModel):
    sku: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    unit_type: Literal["physical", "service"] | None = None
    low_stock_threshold: int | None = Field(default=None, ge=0)
    active: bool | None = None


class InventoryItemResponse(BaseModel):
    id: int
    organization_id: int
    sku: str
    name: str
    description: str | None
    unit_type: str
    quantity: int
    reserved: int
    low_stock_threshold: int
    active: bool

    model_config = ConfigDict(from_attributes=True)

    @computed_field
    @property
    def available(self) -> int:
        return self.quantity - self.reserved


class StockAdjustment(BaseModel):
    delta: int
    reason: str
    note: str | None = None
    order_id: int | None = None


class ReservationLine(BaseModel):
    item_id: int
    quantity: int = Field(gt=0)


class ReservationCreate(BaseModel):
    order_id: int
    lines: list[ReservationLine] = Field(min_length=1)


class ReservationResponse(BaseModel):
    id: int
    organization_id: int
    order_id: int
    item_id: int
    quantity: int
    status: str
    closed_at: int | None

    model_config = ConfigDict(from_attributes=True)


class MovementResponse(BaseModel):
    id: int
    item_id: int
    order_id: int | None
    created_by_id: int | None
    quantity_delta: int
    reserved_delta: int
    reason: str
    note: str | None
    created_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class InventorySummary(BaseModel):
    items_active: int
    low_stock_items: int
    active_reservations: int
    stock_movements_total: int
    stock_on_hand: int
