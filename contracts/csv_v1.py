from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from contracts.models import Contract

type ItemText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
type Amount = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=4, allow_inf_nan=False)]


class CsvSource(Contract):
    filename: ItemText
    row: Annotated[int, Field(ge=2)]


class InventoryRow(Contract):
    product: ItemText
    unit: ItemText
    quantity: Amount
    unit_cost_byn: Amount
    characteristics: str
    source: CsvSource


class SupplierOfferRow(Contract):
    supplier: ItemText
    product: ItemText
    unit: ItemText
    quantity: Amount
    unit_price_byn: Amount
    delivery_cost_byn: Amount
    additional_cost_byn: Amount
    offer_date: date
    valid_until: date | None
    delivery_date: date
    characteristics: str
    currency: Literal["BYN"]
    source: CsvSource

    @model_validator(mode="after")
    def validate_dates(self) -> SupplierOfferRow:
        if self.valid_until is not None and self.valid_until < self.offer_date:
            raise ValueError("valid_until precedes offer_date")
        return self
