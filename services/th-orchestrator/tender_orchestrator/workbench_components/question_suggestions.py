"""Hybrid answer drafts: deterministic rules first, the model second.

A suggestion never closes a question. It only fills an editable field for a human
to review, so all values are grounded in run facts, CSV rows or numbered evidence.
"""

import logging
from decimal import Decimal
from typing import Literal
from uuid import uuid5

import httpx
from pydantic import Field, HttpUrl, JsonValue, model_validator

from contracts.csv_v1 import SupplierOfferRow
from contracts.models import Contract
from tender_orchestrator.workbench_components.csv_inputs import parse_inventory, parse_offers
from tender_orchestrator.workbench_components.question_policy import Question, normalize
from tender_orchestrator.workbench_components.workbench_flow import Run, WorkbenchSettings
from tender_orchestrator.workbench_components.workbench_inputs import decimal_text

_LOG = logging.getLogger("uvicorn.error.workbench")
_SUGGESTION_PROMPT_VERSION = "v4"


class Suggestion(Contract):
    available: bool = False
    answer: str = ""
    origin: Literal["RULE", "MODEL"] | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    source_ids: list[int] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_draft(self) -> Suggestion:
        if self.available and (not self.answer.strip() or self.origin is None):
            raise ValueError("an available suggestion requires an answer and an origin")
        return self


class SuggestionUnavailable(Exception):
    """The model gateway cannot produce a draft right now."""


def rule_suggestion(run: Run, question: Question) -> Suggestion | None:
    text = normalize(question.get("question"))
    sources = _source_ids(question)
    facts = run.facts
    if "действ" in text and "срок" in text:
        if facts is not None and facts.offer_validity_workdays > 0:
            return _rule(f"{facts.offer_validity_workdays} рабочих дней", sources, confidence=0.9)
        return None
    if ("поставк" in text or "доставк" in text) and not any(
        marker in text for marker in ("встречн", "оплат")
    ):
        delivery = _delivery_date(run)
        if delivery is not None:
            return _rule(delivery, sources, confidence=0.85)
        return None
    if any(marker in text for marker in ("не хватает", "дефицит", "недостающ", "остат")):
        if facts is None:
            return None
        shortage = max(Decimal(0), facts.quantity - facts.available_quantity)
        if shortage == 0:
            return _rule("Доступного количества достаточно.", sources, confidence=0.9)
        unit = _unit(run)
        answer = f"Не хватает {decimal_text(shortage)}"
        if unit:
            answer += f" {unit}"
        return _rule(
            answer + ". Требуется закупка у поставщика.",
            sources,
            confidence=0.85,
            missing=[] if unit else ["единица измерения"],
        )
    if "количество" in text and not any(
        marker in text for marker in ("мест", "пассажир", "техническ")
    ):
        if facts is None:
            return None
        unit = _unit(run)
        answer = decimal_text(facts.quantity)
        if unit:
            answer += f" {unit}"
        return _rule(
            answer,
            sources,
            confidence=0.9,
            missing=[] if unit else ["единица измерения"],
        )
    if "единиц" in text and "измерен" in text:
        unit = _unit(run)
        return _rule(unit, sources, confidence=0.85) if unit else None
    if any(marker in text for marker in ("неустойк", "штраф", "пен")):
        if facts is not None and facts.penalty_daily_percent is not None:
            return _rule(f"{facts.penalty_daily_percent}% в день", sources, confidence=0.9)
        return None
    if "марж" in text:
        if run.target_margin is not None:
            return _rule(f"Целевая маржа {run.target_margin}%.", sources, confidence=0.85)
        return None
    if any(phrase in text for phrase in ("цена предложения", "стоимость закупки")):
        if facts is not None:
            return _rule(f"{decimal_text(facts.offer_price)} BYN", sources, confidence=0.8)
        return None
    return None


def _rule(
    answer: str,
    sources: list[int],
    *,
    confidence: float,
    missing: list[str] | None = None,
) -> Suggestion:
    return Suggestion(
        available=True,
        answer=answer,
        origin="RULE",
        confidence=confidence,
        source_ids=sources,
        missing=missing or [],
    )


async def model_suggestion(
    settings: WorkbenchSettings,
    run: Run,
    question: Question,
    client: httpx.AsyncClient | None = None,
) -> Suggestion:
    base_url = settings.web_model_gw_url
    timeout = settings.web_model_gw_timeout_seconds
    if base_url is None or timeout is None:
        raise SuggestionUnavailable
    if client is None:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as owned:
            return await _model_request(owned, base_url, run, question)
    return await _model_request(client, base_url, run, question)


async def _model_request(
    http: httpx.AsyncClient,
    base_url: HttpUrl,
    run: Run,
    question: Question,
) -> Suggestion:
    fragments, mapping = _model_fragments(question)
    trace_id = uuid5(run.id, f"suggestion:{question.get('question_id')}")
    payload = {
        "job_id": str(run.id),
        "task": "question_answer",
        "context": fragments,
        "prompt_version": _SUGGESTION_PROMPT_VERSION,
        "mask": True,
        "trace_id": str(trace_id),
    }
    try:
        response = await http.post(
            _url(base_url, "/api/v1/invoke"),
            headers={"X-Trace-Id": str(trace_id)},
            json=payload,
        )
    except httpx.HTTPError as error:
        _LOG.warning("suggestion model_gw unavailable (%s)", type(error).__name__)
        raise SuggestionUnavailable from None
    if response.status_code != 200:
        _LOG.warning("suggestion model_gw status=%s", response.status_code)
        raise SuggestionUnavailable
    try:
        body = response.json()
    except ValueError:
        raise SuggestionUnavailable from None
    answer = body.get("answer") if isinstance(body, dict) else None
    if not isinstance(answer, dict) or answer.get("kind") != "question_answer":
        raise SuggestionUnavailable
    raw_source_ids = answer.get("source_ids")
    if not isinstance(raw_source_ids, list):
        raise SuggestionUnavailable
    source_ids: list[int] = []
    for raw in raw_source_ids:
        if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= len(fragments):
            raise SuggestionUnavailable
        original = mapping[raw - 1]
        if original is not None and original not in source_ids:
            source_ids.append(original)
    text = str(answer.get("answer") or "").strip()
    raw_missing = answer.get("missing")
    missing = (
        [str(item).strip() for item in raw_missing if str(item).strip()]
        if isinstance(raw_missing, list)
        else []
    )
    if not text and not missing:
        missing = ["Модель не нашла подтверждённых данных для ответа."]
    raw_confidence = answer.get("confidence")
    if isinstance(raw_confidence, bool) or not isinstance(raw_confidence, int | float):
        raise SuggestionUnavailable
    confidence = float(raw_confidence)
    if not 0 <= confidence <= 1:
        raise SuggestionUnavailable
    return Suggestion(
        available=bool(text),
        answer=text,
        origin="MODEL",
        confidence=confidence,
        source_ids=source_ids,
        missing=missing,
    )


def _model_fragments(question: Question) -> tuple[list[dict[str, JsonValue]], list[int | None]]:
    header = (
        f"Вопрос: {question.get('question', '')}\n"
        f"Причина: {question.get('reason', '')}\n"
        f"Роль: {question.get('role', '')}"
    )
    fragments: list[dict[str, JsonValue]] = [{"type": "evidence_text", "text": header[:12000]}]
    mapping: list[int | None] = [None]
    evidence = question.get("evidence")
    if isinstance(evidence, list):
        for item in evidence[:23]:
            text = _evidence_text(item)
            if not text:
                continue
            fragments.append({"type": "evidence_text", "text": text[:12000]})
            mapping.append(_int_id(item.get("source_id")) if isinstance(item, dict) else None)
    return fragments, mapping


def _evidence_text(item: JsonValue) -> str | None:
    if not isinstance(item, dict):
        return None
    direct = item.get("text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    source = item.get("source")
    if isinstance(source, dict):
        nested = source.get("text")
        if isinstance(nested, str) and nested.strip():
            return nested.strip()
    return None


def _source_ids(question: Question) -> list[int]:
    ids: list[int] = []
    raw = question.get("sources")
    if isinstance(raw, list):
        for item in raw:
            value = _int_id(item)
            if value is not None and value not in ids:
                ids.append(value)
    evidence = question.get("evidence")
    if isinstance(evidence, list):
        for item in evidence:
            value = _int_id(item.get("source_id")) if isinstance(item, dict) else None
            if value is not None and value not in ids:
                ids.append(value)
    return ids


def _int_id(value: JsonValue) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value < 1 or not float(value).is_integer():
        return None
    return int(value)


def _delivery_date(run: Run) -> str | None:
    if run.facts is not None and run.facts.delivery_deadline is not None:
        return run.facts.delivery_deadline.isoformat()
    rows = _offers(run)
    if rows:
        return min(row.delivery_date for row in rows).isoformat()
    return None


def _unit(run: Run) -> str | None:
    for upload, parser in ((run.stock_upload, parse_inventory), (run.offers_upload, parse_offers)):
        if upload is None:
            continue
        try:
            rows = parser(upload.data, upload.document.name)
        except ValueError:
            continue
        if rows:
            return rows[0].unit
    return None


def _offers(run: Run) -> list[SupplierOfferRow]:
    upload = run.offers_upload
    if upload is None:
        return []
    try:
        return parse_offers(upload.data, upload.document.name)
    except ValueError:
        return []


def _url(base: HttpUrl, path: str) -> str:
    return f"{str(base).rstrip('/')}{path}"
