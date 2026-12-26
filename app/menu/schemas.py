"""Request and response shapes for menu endpoints."""

import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.money import Money, Price


class MenuItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200, examples=["Chicken Biryani"])
    price: Price = Field(examples=[250.00])
    is_available: bool = True


class MenuItemUpdate(BaseModel):
    """Only the fields that are sent are changed."""

    name: str | None = Field(None, min_length=1, max_length=200)
    price: Price | None = None
    is_available: bool | None = None


class MenuItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    restaurant_id: uuid.UUID
    name: str
    price: Money
    is_available: bool


class MenuOut(BaseModel):
    items: list[MenuItemOut]
