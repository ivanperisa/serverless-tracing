from uuid import UUID

from pydantic import BaseModel, Field

POSTGRES_INTEGER_MAX = 2**31 - 1


class Order(BaseModel):
    item: str = Field(min_length=1)
    quantity: int = Field(ge=1, le=POSTGRES_INTEGER_MAX)


class PublishedOrder(Order):
    order_id: UUID
