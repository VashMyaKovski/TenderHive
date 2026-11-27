"""Validation of version 1 supplier and inventory CSV files."""

import csv
from io import StringIO

from pydantic import ValidationError

from contracts.csv_v1 import CsvSource, InventoryRow, SupplierOfferRow

INVENTORY_COLUMNS = ("product", "unit", "quantity", "unit_cost_byn", "characteristics")
OFFER_COLUMNS = (
    "supplier",
    "product",
    "unit",
    "quantity",
    "unit_price_byn",
    "delivery_cost_byn",
    "additional_cost_byn",
    "offer_date",
    "valid_until",
    "delivery_date",
    "characteristics",
    "currency",
)


def _rows(data: bytes, columns: tuple[str, ...]) -> list[tuple[int, dict[str, str]]]:
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("CSV должен быть сохранён в UTF-8.") from None
    try:
        reader = csv.DictReader(StringIO(content, newline=""), strict=True)
        if reader.fieldnames is None or tuple(reader.fieldnames) != columns:
            raise ValueError(f"Неверные заголовки CSV. Ожидаются: {', '.join(columns)}.")
        rows: list[tuple[int, dict[str, str]]] = []
        for row in reader:
            line = reader.line_num
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Строка {line}: неверное число полей.")
            rows.append((line, {key: value.strip() for key, value in row.items()}))
        return rows
    except csv.Error as error:
        raise ValueError(f"Ошибка CSV: {error}.") from None


def parse_inventory(data: bytes, filename: str) -> list[InventoryRow]:
    result = []
    for line, row in _rows(data, INVENTORY_COLUMNS):
        try:
            result.append(
                InventoryRow.model_validate(
                    {**row, "source": CsvSource(filename=filename, row=line)}
                )
            )
        except ValidationError as error:
            fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
            raise ValueError(f"Строка {line}: неверные поля: {fields}.") from None
    return result


def parse_offers(data: bytes, filename: str) -> list[SupplierOfferRow]:
    result = []
    for line, row in _rows(data, OFFER_COLUMNS):
        try:
            result.append(
                SupplierOfferRow.model_validate(
                    {
                        **row,
                        "valid_until": row["valid_until"] or None,
                        "source": CsvSource(filename=filename, row=line),
                    }
                )
            )
        except ValidationError as error:
            fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
            raise ValueError(f"Строка {line}: неверные поля: {fields}.") from None
    return result
