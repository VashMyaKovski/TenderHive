import csv
import json
from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import PurePath
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import Field, JsonValue, StringConstraints, model_validator
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from contracts.agent_task import PositiveQuantity, Quantity
from contracts.models import Contract, Document, DocumentCategory
from contracts.risk_task_v1 import Percent
from tender_orchestrator.workbench_components.csv_inputs import parse_inventory, parse_offers
from tender_orchestrator.workflow.models import SupplyConfirmation

MAX_FILE_BYTES = 2 * 1024**2
MAX_UPLOAD_BYTES = 5 * 1024**2
MAX_BODY_BYTES = 4 * ((MAX_UPLOAD_BYTES + 2) // 3) + 32 * 1024
DEMO_MINIMUM_VALIDITY_WORKDAYS = 60
_MAX_ENCODED = 4 * ((MAX_FILE_BYTES + 2) // 3)
_MAX_PREVIEW_PAGES = 5
_MAX_PAGE_BYTES = 512 * 1024
_MIMES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
}


class Attachment(Contract):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    content_type: Annotated[str, StringConstraints(max_length=100)]
    content_base64: Annotated[str, StringConstraints(min_length=1, max_length=_MAX_ENCODED)]


def parse_csv(data: bytes, required_columns: frozenset[str]) -> list[dict[str, str]]:
    """Read an uploaded UTF-8 CSV while preserving row-level validation errors."""
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("CSV должен быть сохранён в UTF-8.") from None
    try:
        reader = csv.DictReader(StringIO(content, newline=""), strict=True)
        fields = reader.fieldnames
        if fields is None or len(fields) != len(set(fields)):
            raise ValueError("CSV содержит отсутствующие или повторяющиеся заголовки.")
        missing = required_columns.difference(fields)
        if missing:
            raise ValueError(f"В CSV отсутствуют колонки: {', '.join(sorted(missing))}.")
        rows = []
        for row in reader:
            if None in row or any(row.get(column) in (None, "") for column in required_columns):
                raise ValueError(
                    f"Строка {reader.line_num}: неверное число полей или пустое значение."
                )
            rows.append({key: value or "" for key, value in row.items() if key is not None})
        return rows
    except csv.Error as error:
        raise ValueError(f"Ошибка CSV: {error}.") from None


class Facts(Contract):
    quantity: PositiveQuantity
    offer_validity_workdays: Annotated[int, Field(ge=0, le=3650)]
    unit_cost: Quantity
    offer_price: PositiveQuantity
    available_quantity: Quantity
    penalty_daily_percent: Percent | None = None
    delivery_deadline: date | None = None


class RunInput(Contract):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
    documents: Annotated[list[Attachment], Field(min_length=1, max_length=5)]
    facts: Facts | None = None
    context: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
        | None
    ) = None
    lot_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ] = "uploaded-lot"
    supplier_offers_csv: Attachment | None = None
    own_stock_csv: Attachment | None = None
    no_own_stock: bool = False
    budget_byn: PositiveQuantity | None = None
    target_margin_percent: Annotated[Decimal, Field(ge=0, lt=100)] | None = None

    @model_validator(mode="after")
    def validate_manual_inputs(self) -> RunInput:
        if (self.facts is None) != (self.context is None):
            raise ValueError("Передайте сведения и фрагмент вместе.")
        if self.no_own_stock and self.own_stock_csv is not None:
            raise ValueError("Не передавайте CSV остатков вместе с отметкой об их отсутствии.")
        return self


class RequirementEdit(Contract):
    requirement_id: UUID
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]
    value: str | bool | int | float | None


class ExtractionConfirmation(Contract):
    facts: Facts
    context: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    requirements: Annotated[list[RequirementEdit], Field(max_length=200)]


class DecisionInput(Contract):
    decision: Literal["APPROVED", "REJECTED"]
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    card_id: UUID | None = None
    supply_confirmation: SupplyConfirmation | None = None


@dataclass(frozen=True, slots=True)
class Upload:
    document: Document
    data: bytes
    category: DocumentCategory = "tender"


def load_uploads(run_id: UUID, incoming: RunInput, bound_url: str) -> list[Upload]:
    uploads: list[Upload] = []
    total = 0
    for index, item in enumerate(incoming.documents):
        name = item.name
        if any(char in "/\\" or ord(char) < 32 or ord(char) == 127 for char in name):
            raise ValueError("Имя файла содержит недопустимые символы.")
        suffix = PurePath(name).suffix.lower()
        mime = _MIMES.get(suffix)
        if mime is None:
            raise ValueError("Загрузите PDF, DOCX, изображение или TXT.")
        if item.content_type not in {"", mime, "application/octet-stream"}:
            raise ValueError("Тип файла не соответствует расширению.")
        try:
            data = b64decode(item.content_base64, validate=True)
        except Base64Error, ValueError:
            raise ValueError("Не удалось прочитать переданные байты файла.") from None
        total += len(data)
        if not data or len(data) > MAX_FILE_BYTES or total > MAX_UPLOAD_BYTES:
            raise ValueError("Размер файла или суммарный размер вложений превышает лимит.")
        if suffix == ".txt":
            try:
                if not data.decode("utf-8-sig").strip() or b"\0" in data:
                    raise ValueError("TXT-файл пуст или имеет неверный формат.")
            except UnicodeDecodeError:
                raise ValueError("TXT-файл должен быть сохранён в UTF-8.") from None
        elif suffix == ".pdf" and not data.startswith(b"%PDF-"):
            raise ValueError("У PDF-файла неверный заголовок.")
        uploads.append(_upload(run_id, f"attachment:{index}", bound_url, name, mime, data))
    return uploads


def _csv_bytes(item: Attachment) -> bytes:
    if any(char in "/\\" or ord(char) < 32 or ord(char) == 127 for char in item.name):
        raise ValueError("Имя CSV-файла содержит недопустимые символы.")
    try:
        data = b64decode(item.content_base64, validate=True)
    except Base64Error, ValueError:
        raise ValueError("Не удалось прочитать байты CSV.") from None
    if not data or len(data) > MAX_FILE_BYTES:
        raise ValueError("Размер CSV превышает лимит или файл пуст.")
    if PurePath(item.name).suffix.lower() != ".csv":
        raise ValueError("Ожидается CSV-файл с расширением .csv.")
    return data


def load_csv_uploads(
    run_id: UUID, incoming: RunInput, bound_url: str
) -> tuple[Upload | None, Upload | None]:
    """Return (supplier offers, own stock), validating each file with row-level errors."""
    offers = None
    stock = None
    if incoming.supplier_offers_csv is not None:
        data = _csv_bytes(incoming.supplier_offers_csv)
        parse_offers(data, incoming.supplier_offers_csv.name)
        offers = _upload(
            run_id,
            "supplier-offers",
            bound_url,
            incoming.supplier_offers_csv.name,
            "text/csv",
            data,
            "supplier_offers",
        )
    if incoming.own_stock_csv is not None:
        data = _csv_bytes(incoming.own_stock_csv)
        parse_inventory(data, incoming.own_stock_csv.name)
        stock = _upload(
            run_id,
            "own-stock",
            bound_url,
            incoming.own_stock_csv.name,
            "text/csv",
            data,
            "own_stock",
        )
    return offers, stock


def normalization_record(run_id: UUID, incoming: RunInput, bound_url: str) -> Upload:
    return confirmed_normalization_record(
        run_id, incoming.title, incoming.facts, incoming.context, bound_url
    )


def confirmed_normalization_record(
    run_id: UUID, title: str, facts: Facts | None, context: str | None, bound_url: str
) -> Upload:
    record: dict[str, JsonValue] = {
        "source": "Сведения, подтверждённые оператором",
        "title": title,
        "public_excerpt": context,
        "operator_facts": facts.model_dump(mode="json") if facts is not None else None,
    }
    data = json.dumps(
        record,
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    return _upload(
        run_id, "normalization", bound_url, "normalized-input.json", "application/json", data
    )


def _upload(
    run_id: UUID,
    key: str,
    bound_url: str,
    name: str,
    mime: str,
    data: bytes,
    category: DocumentCategory = "tender",
) -> Upload:
    file_id = uuid5(run_id, key)
    path = f"/api/workbench/runs/{run_id}/documents/{file_id}"
    return Upload(
        document=Document(
            file_id=file_id,
            name=name,
            mime=mime,
            checksum=sha256(data).hexdigest(),
            storage_path=f"{bound_url.rstrip('/')}{path}",
        ),
        data=data,
        category=category,
    )


def has_readable_text(upload: Upload) -> bool:
    if upload.document.mime == "text/plain":
        return True
    if upload.document.mime != "application/pdf":
        return False
    try:
        reader = PdfReader(BytesIO(upload.data), strict=False)
        if reader.is_encrypted:
            raise ValueError("Снимите пароль с PDF перед загрузкой.")
        for page in reader.pages[:_MAX_PREVIEW_PAGES]:
            content = page.get_contents()
            if (
                content is not None
                and len(content.get_data()) <= _MAX_PAGE_BYTES
                and page.extract_text().strip()
            ):
                return True
    except PdfReadError, RecursionError:
        raise ValueError("Не удалось прочитать PDF. Проверьте, что файл открывается.") from None
    return False


def decimal_text(value: Decimal) -> str:
    return format(value, "f")
