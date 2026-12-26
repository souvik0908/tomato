"""
Menu business logic. Restaurants can only change their own items.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Restaurant
from app.errors import AppError
from app.menu.models import MenuItem
from app.menu.schemas import MenuItemCreate, MenuItemUpdate


def build_menu_item(restaurant_id: uuid.UUID, data: MenuItemCreate) -> MenuItem:
    """Creates (in memory, not saved yet) a menu item. Also used by the eval hook."""
    return MenuItem(
        id=uuid.uuid4(),
        restaurant_id=restaurant_id,
        name=data.name,
        price=data.price,
        is_available=data.is_available,
    )


async def add_item(session: AsyncSession, restaurant_id: uuid.UUID, data: MenuItemCreate):
    item = build_menu_item(restaurant_id, data)
    session.add(item)
    await session.commit()
    return item


async def _get_own_item(session: AsyncSession, restaurant_id: uuid.UUID, item_id: uuid.UUID):
    item = await session.get(MenuItem, item_id)
    # Another restaurant's item looks the same as a missing one.
    if item is None or item.restaurant_id != restaurant_id:
        raise AppError(404, "MENU_ITEM_NOT_FOUND", "Menu item not found")
    return item


async def update_item(
    session: AsyncSession, restaurant_id: uuid.UUID, item_id: uuid.UUID, data: MenuItemUpdate
):
    item = await _get_own_item(session, restaurant_id, item_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is None:
            raise AppError(422, "VALIDATION_ERROR", f"'{field}' cannot be null")
        setattr(item, field, value)
    await session.commit()
    return item


async def delete_item(session: AsyncSession, restaurant_id: uuid.UUID, item_id: uuid.UUID):
    item = await _get_own_item(session, restaurant_id, item_id)
    await session.delete(item)
    await session.commit()


async def get_menu(session: AsyncSession, restaurant_id: uuid.UUID) -> list[MenuItem]:
    if await session.get(Restaurant, restaurant_id) is None:
        raise AppError(404, "RESTAURANT_NOT_FOUND", "Restaurant not found")
    result = await session.scalars(
        select(MenuItem)
        .where(MenuItem.restaurant_id == restaurant_id)
        .order_by(MenuItem.created_at, MenuItem.id)
    )
    return list(result)
