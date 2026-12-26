"""Integration tests for menu endpoints (TEST_CASES.md I2.15 to I2.17)."""

from tests.helpers import auth, menu_order, order_headers


async def test_menu_management(client, make_actors):  # I2.15
    actors = await make_actors(riders=0, restaurants=2)
    mine, other = actors["restaurants"]
    customer = actors["customers"][0]

    added = await client.post(
        "/api/restaurants/me/menu",
        json={"name": "Masala Dosa", "price": 90}, headers=auth(mine["token"]),
    )
    assert added.status_code == 201
    item = added.json()
    assert (item["name"], item["price"], item["is_available"]) == ("Masala Dosa", 90.0, True)

    menu = await client.get(f"/api/restaurants/{mine['id']}/menu", headers=auth(customer["token"]))
    assert item["id"] in [i["id"] for i in menu.json()["items"]]

    updated = await client.patch(
        f"/api/restaurants/me/menu/{item['id']}",
        json={"price": 95.5, "is_available": False}, headers=auth(mine["token"]),
    )
    assert (updated.json()["price"], updated.json()["is_available"]) == (95.5, False)

    not_theirs = await client.patch(
        f"/api/restaurants/me/menu/{item['id']}", json={"price": 1}, headers=auth(other["token"])
    )
    assert not_theirs.status_code == 404
    assert not_theirs.json()["error"]["code"] == "MENU_ITEM_NOT_FOUND"

    customer_adds = await client.post(
        "/api/restaurants/me/menu", json={"name": "X", "price": 1}, headers=auth(customer["token"])
    )
    assert customer_adds.status_code == 403

    deleted = await client.delete(
        f"/api/restaurants/me/menu/{item['id']}", headers=auth(mine["token"])
    )
    assert deleted.status_code == 204
    menu = await client.get(f"/api/restaurants/{mine['id']}/menu", headers=auth(customer["token"]))
    assert item["id"] not in [i["id"] for i in menu.json()["items"]]


async def test_past_orders_keep_their_price(client, make_actors):  # I2.16
    actors = await make_actors(riders=0)
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    dish = restaurant["menu"][0]  # Chicken Biryani, 250

    order = (await client.post(
        "/api/orders", json=menu_order(restaurant, 1), headers=order_headers(customer["token"])
    )).json()

    await client.patch(f"/api/restaurants/me/menu/{dish['id']}", json={"price": 999},
                       headers=auth(restaurant["token"]))
    await client.delete(f"/api/restaurants/me/menu/{dish['id']}",
                        headers=auth(restaurant["token"]))

    again = (await client.get(f"/api/orders/{order['id']}", headers=auth(customer["token"]))).json()
    assert again["total"] == 250.0
    line = again["items"][0]
    assert (line["name"], line["unit_price"]) == ("Chicken Biryani", 250.0)
    assert line["menu_item_id"] is None  # the menu item no longer exists


async def test_eval_restaurants_have_a_menu(client, make_actors):  # I2.17
    actors = await make_actors(riders=0, customers=1)
    restaurant = actors["restaurants"][0]
    assert [d["name"] for d in restaurant["menu"]] == [
        "Chicken Biryani", "Paneer Roll", "Mango Lassi"
    ]

    menu = await client.get(
        f"/api/restaurants/{restaurant['id']}/menu", headers=auth(actors["customers"][0]["token"])
    )
    assert {i["id"] for i in menu.json()["items"]} == {d["id"] for d in restaurant["menu"]}
