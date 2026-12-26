"""
Menu endpoints.

- Restaurants manage their own menu under /api/restaurants/me/menu.
- Anyone logged in can read a restaurant's menu.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.auth.dependencies import CurrentUser, require_roles
from app.auth.models import Role
from app.auth.security import TokenUser
from app.db import SessionDep
from app.errors import AUTH_ERRORS, FORBIDDEN_ERROR, VALIDATION_ERROR, error_docs
from app.menu import service
from app.menu.schemas import MenuItemCreate, MenuItemOut, MenuItemUpdate, MenuOut

router = APIRouter(prefix="/api/restaurants", tags=["menu"])

RestaurantUser = Annotated[TokenUser, Depends(require_roles(Role.RESTAURANT))]
NOT_FOUND = (404, "MENU_ITEM_NOT_FOUND", "No such item on your menu")


@router.post(
    "/me/menu",
    status_code=status.HTTP_201_CREATED,
    response_model=MenuItemOut,
    summary="Add a menu item",
    description="Restaurant only. Adds a dish to the logged-in restaurant's menu.",
    responses=error_docs(*AUTH_ERRORS, FORBIDDEN_ERROR, VALIDATION_ERROR),
)
async def add_item(data: MenuItemCreate, user: RestaurantUser, session: SessionDep):
    return await service.add_item(session, user.id, data)


@router.patch(
    "/me/menu/{item_id}",
    response_model=MenuItemOut,
    summary="Update a menu item",
    description=(
        "Restaurant only. Changes the name, price or availability of one of your items. "
        "Only the fields you send are changed. Past orders keep their original price."
    ),
    responses=error_docs(*AUTH_ERRORS, FORBIDDEN_ERROR, NOT_FOUND, VALIDATION_ERROR),
)
async def update_item(
    item_id: uuid.UUID, data: MenuItemUpdate, user: RestaurantUser, session: SessionDep
):
    return await service.update_item(session, user.id, item_id, data)


@router.delete(
    "/me/menu/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a menu item",
    description=(
        "Restaurant only. Removes one of your items. Past orders that included it are "
        "not affected. To hide a dish temporarily, set `is_available` to false instead."
    ),
    responses=error_docs(*AUTH_ERRORS, FORBIDDEN_ERROR, NOT_FOUND),
)
async def delete_item(item_id: uuid.UUID, user: RestaurantUser, session: SessionDep):
    await service.delete_item(session, user.id, item_id)


@router.get(
    "/{restaurant_id}/menu",
    response_model=MenuOut,
    summary="View a restaurant's menu",
    description="Any role. Lists every item, including unavailable ones (`is_available`).",
    responses=error_docs(
        *AUTH_ERRORS, (404, "RESTAURANT_NOT_FOUND", "No restaurant with this id")
    ),
)
async def get_menu(restaurant_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    return MenuOut(items=await service.get_menu(session, restaurant_id))
