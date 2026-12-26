from typing import Annotated, Literal
from pydantic import BaseModel, Field, ConfigDict, AliasChoices, model_validator

Money = Annotated[int, Field(strict=True, gt=0, le=10**12)]
Count = Annotated[int, Field(strict=True, ge=0, le=1000)]
Id = Annotated[str, Field(min_length=1, max_length=128)]


class Point(BaseModel):
    lat: float = Field(ge=-90, le=90, strict=True)
    lng: float = Field(ge=-180, le=180, strict=True)


class Actors(BaseModel):
    riders: Count
    restaurants: Count
    customers: Count
    near: Point
    rider_capacity: int = Field(default=2, ge=1, le=20, strict=True)


class Item(BaseModel):
    name: Id | None = None
    quantity: int = Field(ge=1, le=1000, strict=True, validation_alias=AliasChoices("quantity","qty"))
    price: Money = Field(validation_alias=AliasChoices("price","unit_price"))


class Create(BaseModel):
    model_config = ConfigDict(extra="allow")
    restaurant_id: Id
    customer_id: Id | None = None
    total: Money | None = Field(default=None, validation_alias=AliasChoices("total","amount"))
    items: list[Item] | None = Field(default=None, min_length=1, max_length=100)
    delivery_location: Point | None = Field(default=None, validation_alias=AliasChoices(
        "delivery_location","dropoff","delivery","delivery_address","dropoff_location"))

    @model_validator(mode="after")
    def check_total(self):
        if self.items:
            value = sum(i.quantity*i.price for i in self.items)
            if value > 10**12 or self.total not in (None, value):
                raise ValueError("invalid total")
            self.total = value
        if not self.total:
            raise ValueError("provide total or items")
        return self


class Change(BaseModel):
    status: Literal["ACCEPTED","READY","PICKED_UP","DELIVERED","CANCELLED"]


class Payment(BaseModel):
    order_id: Id
    amount: Money


class Event(BaseModel):
    id: Id
    type: Literal["payment.succeeded"]
    data: Payment


class Question(BaseModel):
    order_id: Id | None = None
    question: str = Field(min_length=1, max_length=500, validation_alias=AliasChoices("question","message"))
