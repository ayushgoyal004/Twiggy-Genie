"""Typed outputs for the MCP tools. FastMCP publishes these as each tool's outputSchema."""

from typing import Optional

from pydantic import BaseModel


class DishOut(BaseModel):
    dish_id: str
    name: str
    price: int
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    rating: float
    eta_minutes: int
    allowed: bool
    blocked_reasons: list[str]


class RestaurantOut(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    description: str
    travel_minutes: int


class RestaurantWithDishes(RestaurantOut):
    dishes: list[DishOut]


class SearchResult(BaseModel):
    city: str
    restaurants: list[RestaurantWithDishes]
    total_matching_dishes: int
    total_matching_restaurants: int
    hints: list[str]
    applied_diet: str
    excluded_allergens: list[str]


class MenuRestaurant(RestaurantOut):
    delivers_to_user: bool


class MenuResult(BaseModel):
    restaurant: MenuRestaurant
    dishes: list[DishOut]


class CartLine(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: str
    spice_level: int
    allergens: list[str]
    added_by: Optional[str] = None


class CartResult(BaseModel):
    restaurant_id: Optional[str]
    restaurant_name: Optional[str]
    items: list[CartLine]
    item_count: int
    total: int
    eta_minutes: Optional[int]
    address: str
    warnings: list[str]
    version: int


class PreviewResult(BaseModel):
    confirmation_id: str
    expires_at: str
    restaurant_id: str
    restaurant_name: str
    items: list[CartLine]
    total: int
    eta_minutes: int
    address: str
    requires_high_value_confirmation: bool
    warnings: list[str]


class OrderLine(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    added_by: Optional[str] = None


class TimelineEntry(BaseModel):
    status: str
    at: str


class OrderResult(BaseModel):
    order_id: str
    status: str
    restaurant_id: str
    restaurant_name: str
    items: list[OrderLine]
    total: int
    address: str
    eta_minutes: int
    eta_remaining_minutes: int
    placed_at: str
    can_cancel: bool
    timeline: list[TimelineEntry]
