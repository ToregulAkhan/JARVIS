"""Shared boundaries for HTTP, voice, Telegram and broker journal writes."""
import math
from typing import Annotated, Literal
from pydantic import BaseModel, Field, model_validator

Price = Annotated[float, Field(gt=0, le=1e15, allow_inf_nan=False)]
Cash = Annotated[float, Field(ge=-1e15, le=1e15, allow_inf_nan=False)]
Volume = Annotated[float, Field(gt=0, le=1e6, allow_inf_nan=False)]


def finite_number(value, *, positive=False):
    value = float(value)
    if not math.isfinite(value) or abs(value) > 1e15 or (positive and value <= 0):
        raise ValueError("Amount must be positive and finite" if positive else "Number must be finite and in range")
    return value


class TradeInput(BaseModel):
    asset: str = Field(min_length=1, max_length=50)
    direction: Literal["BUY", "SELL"]
    entry_price: Price
    exit_price: Price | None = None
    stop_loss: Price | None = None
    take_profit: Price | None = None
    lot_size: Volume | None = None
    result_amount: Cash | None = None
    is_profit: bool | None = None
    strategy_tag: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=10000)
    reason: str | None = Field(default=None, max_length=10000)
    status: Literal["OPEN", "CLOSED"] = "OPEN"

    @model_validator(mode="after")
    def coherent(self):
        # A cash-only close is valid; a close with no result at all is not.
        if self.status == "CLOSED" and self.exit_price is None and self.result_amount is None:
            raise ValueError("A closed trade requires exit_price or result_amount")
        if self.status == "OPEN" and self.exit_price is not None:
            raise ValueError("exit_price requires status=CLOSED")
        return self
