from decimal import Decimal

import pytest

from tender_orchestrator.workbench_components.csv_inputs import parse_inventory, parse_offers


def test_inventory_preserves_source_and_decimal() -> None:
    rows = parse_inventory(
        b"product,unit,quantity,unit_cost_byn,characteristics\nCable,m,2.5,1.20,blue\n",
        "stock.csv",
    )
    assert rows[0].quantity == Decimal("2.5")
    assert rows[0].source.row == 2
    assert rows[0].source.filename == "stock.csv"


def test_offer_without_validity_is_explicitly_unknown() -> None:
    data = (
        b"supplier,product,unit,quantity,unit_price_byn,delivery_cost_byn,additional_cost_byn,"
        b"offer_date,valid_until,delivery_date,characteristics,currency\n"
        b"Supplier,Cable,m,10,3,4,0,2026-01-01,,2026-02-01,blue,BYN\n"
    )
    assert parse_offers(data, "offers.csv")[0].valid_until is None


@pytest.mark.parametrize("quantity", ["-1", "NaN", "abc"])
def test_invalid_inventory_reports_row(quantity: str) -> None:
    data = f"product,unit,quantity,unit_cost_byn,characteristics\nCable,m,{quantity},1,blue\n"
    with pytest.raises(ValueError, match="Строка 2"):
        parse_inventory(data.encode(), "stock.csv")


def test_wrong_columns_rejected() -> None:
    with pytest.raises(ValueError, match="заголовки"):
        parse_inventory(b"product,quantity\nCable,1\n", "stock.csv")
