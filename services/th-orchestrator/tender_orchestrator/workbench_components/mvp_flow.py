"""Seven-role MVP workflow for one tender lot.

All figures used by the solver come from validated CSV rows or from code; the LLM
only extracts, matches and explains. Every LLM item must reference numbered evidence.
"""

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Final, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from pydantic import JsonValue

from contracts.agent_task import AgentResult, EvidenceItem
from contracts.csv_v1 import InventoryRow, SupplierOfferRow
from contracts.models import (
    Artifact,
    Estimate,
    Job,
    LotSelection,
    Recommendation,
    Requirement,
    SolverResult,
)
from tender_orchestrator.demo_flow import _auth, _ok, _post_job, _url, _verify_content, agent
from tender_orchestrator.workbench_components.csv_inputs import parse_inventory, parse_offers
from tender_orchestrator.workbench_components.question_policy import (
    CLOSED_STATUSES,
    normalize,
    question_roles,
    record_question,
)
from tender_orchestrator.workbench_components.workbench_extraction import ExtractionReview, extract
from tender_orchestrator.workbench_components.workbench_flow import Run, WorkbenchSettings
from tender_orchestrator.workbench_components.workbench_inputs import decimal_text
from tender_orchestrator.workflow.models import JobView

_LOG = logging.getLogger("uvicorn.error.mvp")
_ROLES = ("extraction", "legal", "supply", "resource", "estimate", "risk", "document")
_MAX_EVIDENCE = 24
_WORD_NUMBERS: Final = {
    "один": 1,
    "одна": 1,
    "одно": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
}


def _objects(value: JsonValue | None) -> list[dict[str, JsonValue]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _unique_evidence(items: Sequence[JsonValue]) -> list[JsonValue]:
    unique: dict[float, JsonValue] = {}
    for item in items:
        if isinstance(item, dict) and isinstance(source_id := item.get("source_id"), int | float):
            unique.setdefault(float(source_id), item)
    return list(unique.values())


def _answered(run: Run, role: str, text: str) -> bool:
    return _closed_question(run, role, text, ("ANSWERED",))


def _closed_question(run: Run, role: str, text: str, statuses: Sequence[str]) -> bool:
    normalized = normalize(text)
    return any(
        role in question_roles(item)
        and item.get("status") in statuses
        and normalize(item.get("question")) == normalized
        for item in run.questions
    )


def _remember_question(run: Run, question: dict[str, JsonValue]) -> None:
    record_question(run.questions, question)


def _incomplete(run: Run, reason: str) -> None:
    run.report = {
        "verdict": "INCOMPLETE",
        "status": "INCOMPLETE",
        "preliminary": True,
        "price_options": [],
        "estimate": {},
        "reasons": [reason],
        "risks": [],
        "sources": [],
        "positions": {},
    }


def _evidence(
    source_id: int,
    text: str,
    category: str,
    *,
    page: int | None = None,
    csv_row: int | None = None,
    document_id: UUID | None = None,
) -> EvidenceItem:
    source = None
    if page is not None and document_id is not None:
        source = {
            "file_id": str(document_id),
            "page": page,
            "block_id": str(uuid5(NAMESPACE_URL, f"block:{source_id}")),
            "bbox": [0.0, 0.0, 0.0, 0.0],
        }
    return EvidenceItem.model_validate(
        {
            "source_id": source_id,
            "text": text[:12000],
            "category": category,
            "page": page,
            "csv_row": csv_row,
            "document_id": document_id,
            "source": source,
        }
    )


def _offer_text(row: SupplierOfferRow) -> str:
    return (
        f"Поставщик: {row.supplier}; товар: {row.product}; единица: {row.unit}; "
        f"количество: {decimal_text(row.quantity)}; цена за единицу BYN: "
        f"{decimal_text(row.unit_price_byn)}; доставка BYN: {decimal_text(row.delivery_cost_byn)}; "
        f"допрасходы BYN: {decimal_text(row.additional_cost_byn)}; дата предложения: "
        f"{row.offer_date.isoformat()}; действует до: "
        f"{row.valid_until.isoformat() if row.valid_until else 'не указано'}; "
        f"поставка: {row.delivery_date.isoformat()}; характеристики: {row.characteristics}"
    )


def _stock_text(row: InventoryRow) -> str:
    return (
        f"Наш остаток: {row.product}; единица: {row.unit}; количество: "
        f"{decimal_text(row.quantity)}; себестоимость BYN: {decimal_text(row.unit_cost_byn)}; "
        f"характеристики: {row.characteristics}"
    )


def _number(value: JsonValue | None) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, str | int | float | Decimal):
        return None
    text = str(value).strip().casefold()
    try:
        number = Decimal(text.replace(",", "."))
    except InvalidOperation:
        word = text.split(maxsplit=1)[0] if text else ""
        if word not in _WORD_NUMBERS:
            return None
        number = Decimal(_WORD_NUMBERS[word])
    return number if number.is_finite() and number > 0 else None


async def _call(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
    view: JobView,
    role: str,
    payload: dict[str, object],
) -> AgentResult:
    cached = run.role_results.get(role)
    if cached is not None:
        return cached
    evidence = payload.get("evidence")
    if isinstance(evidence, list):
        evidence = list(evidence)
        for question in run.questions:
            if question.get("status") in CLOSED_STATUSES and role in question_roles(question):
                evidence.append(
                    {
                        "source_id": max((int(item["source_id"]) for item in evidence), default=0)
                        + 1,
                        "text": f"Уточнение сотрудника. Вопрос: {question['question']}. "
                        f"Ответ: {question.get('answer') or 'Ответ отсутствует. Данные не подтверждены.'}",
                        "category": "normalization",
                    }
                )
        if len(evidence) > _MAX_EVIDENCE:
            evidence = [*evidence[: _MAX_EVIDENCE - 8], *evidence[-8:]]
        payload = {**payload, "evidence": evidence}
    run.message("orchestrator", role, "SENT", role, None)
    if view.execution_id is None:
        raise ValueError("Agent execution requires an execution ID")
    task_view = (
        view.model_copy(update={"execution_id": uuid5(view.execution_id, str(run.attempt))})
        if run.attempt
        else view
    )
    result = await agent(http, settings, task_view, role, payload)
    run.role_results[role] = result
    run.message(
        role,
        "orchestrator",
        result.status,
        role,
        {"task_id": str(result.task_id), "result": result.result},
    )
    if result.status == "FAILED":
        run.stage_errors[role] = str(result.result.get("code", "agent_failed"))
    else:
        run.stage_errors.pop(role, None)
    _questions(result, run, prefix=role)
    drafts = _objects(result.result.get("questions"))
    if (
        result.status == "NEEDS_REVIEW"
        and result.agent_role != "document"
        and drafts
        and all(_answered(run, role, str(item.get("question", ""))) for item in drafts)
    ):
        result = result.model_copy(update={"status": "DONE"})
        run.role_results[role] = result
    await run.checkpoint()
    return result


def _questions(result: AgentResult, run: Run, *, prefix: str) -> None:
    history = [item for item in run.questions if result.agent_role in question_roles(item)]
    previous_round = max(
        (
            int(question_round)
            for item in history
            if isinstance(question_round := item.get("round", 1), int | float)
        ),
        default=0,
    )
    question_round = (
        previous_round
        if any(item.get("status") == "OPEN" for item in history)
        else previous_round + 1
    )
    for raw in _objects(result.result.get("questions")):
        text = str(raw.get("question", "")).strip()
        if not text:
            continue
        if _closed_question(run, result.agent_role, text, ("ANSWERED", "SKIPPED", "DEFERRED")):
            continue
        identifier = str(uuid5(run.id, f"question:{prefix}:{text.casefold().strip()}"))
        raw_sources = raw.get("source_ids")
        source_ids = (
            [
                int(item)
                for item in raw_sources
                if isinstance(item, int | float)
                and not isinstance(item, bool)
                and item >= 1
                and float(item).is_integer()
            ]
            if isinstance(raw_sources, list)
            else []
        )
        question: dict[str, JsonValue] = {
            "question_id": identifier,
            "audience": raw.get("audience", "SPECIALIST"),
            "role": result.agent_role,
            "roles": cast(JsonValue, [result.agent_role]),
            "question": text,
            "reason": raw.get("reason", ""),
            "sources": cast(JsonValue, source_ids),
            "evidence": _unique_evidence(
                [item for item in result.evidence if item.get("source_id") in source_ids]
            ),
            "round": question_round,
            "status": "OPEN",
            "closure_reason": None,
        }
        record_question(run.questions, question)


def _blocked(run: Run, roles: Sequence[str]) -> bool:
    return any(role in run.stage_errors for role in roles) or any(
        item.get("status") == "OPEN" and item.get("role") in roles for item in run.questions
    )


def _required_quantity(run: Run, extraction: AgentResult) -> Decimal | None:
    if run.facts is not None:
        return run.facts.quantity
    quantities = {
        number
        for item in _objects(extraction.result.get("items"))
        if _is_quantity(item) and (number := _number(item.get("value"))) is not None
    }
    return next(iter(quantities)) if len(quantities) == 1 else None


def _is_quantity(item: dict[str, JsonValue]) -> bool:
    kind = str(item.get("kind", "")).casefold()
    return "quantity" in kind or "resource" in kind


async def _tender_evidence(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
) -> tuple[list[EvidenceItem], ExtractionReview | None]:
    evidence: list[EvidenceItem] = []
    review: ExtractionReview | None = None
    binary_uploads = [item for item in run.uploads if item.document.mime != "text/plain"]
    if settings.web_docintel_url is not None and binary_uploads:
        review = run.extraction_review or await extract(
            http, settings.web_docintel_url, run.id, uuid5(run.id, "trace"), binary_uploads
        )
        # Docintel returns many paragraph blocks. Group them by page so the model gets
        # the whole document within the 24-fragment contract instead of losing its tail.
        grouped: dict[tuple[UUID, int], list[object]] = {}
        for item in review.text_blocks or review.requirements:
            grouped.setdefault((item.source.file_id, item.source.page), []).append(item)
        for (file_id, page), items in list(grouped.items())[:18]:
            text = "\n".join(str(getattr(item, "text", "")) for item in items).strip()[:12000]
            if not text:
                continue
            evidence.append(
                _evidence(
                    len(evidence) + 1,
                    text,
                    "tender",
                    page=page,
                    document_id=file_id,
                )
            )
    for upload in run.uploads:
        if upload.document.mime == "text/plain":
            evidence.append(
                _evidence(
                    len(evidence) + 1,
                    upload.data.decode("utf-8-sig"),
                    "tender",
                    page=1,
                    document_id=upload.document.file_id,
                )
            )
    if not evidence and review is None and not binary_uploads:
        texts = [
            f"{run.title}. Лот: {run.lot_id}.",
            *(
                f"{item.document.name}: {item.data[:4000].decode('utf-8', 'replace')}"
                for item in run.uploads
                if item.document.mime == "text/plain"
            ),
        ]
        if run.context:
            texts.append(run.context)
        evidence = [
            _evidence(index, text, "tender") for index, text in enumerate(texts, 1) if text.strip()
        ]
    if run.budget is not None:
        evidence.append(
            _evidence(
                len(evidence) + 1,
                f"Параметры прогона, введённые сотрудником: выбранный лот {run.lot_id}; "
                f"бюджет заказчика {decimal_text(run.budget)} BYN с НДС; "
                f"целевая маржа {run.target_margin}%.",
                "normalization",
            )
        )
    return evidence, review


async def _legal_evidence(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
    start: int,
) -> list[EvidenceItem]:
    """Fetch the approved knowledge context; an unavailable KB becomes a lawyer question."""
    try:
        response = await http.get(
            _url(settings.kb_url, "/api/v1/context"),
            params={"version": settings.kb_version, "as_of": datetime.now(UTC).date().isoformat()},
            headers=_auth(settings.service_token),
        )
        if not response.is_success:
            raise RuntimeError("kb unavailable")
        payload = response.json()
        fragments = payload.get("corpus_fragments", []) if isinstance(payload, dict) else []
        texts = [
            str(item.get("text", ""))[:12000]
            for item in fragments
            if isinstance(item, dict) and item.get("text")
        ][:8]
    except httpx.HTTPError, ValueError, RuntimeError:
        _remember_question(
            run,
            {
                "question_id": str(uuid5(run.id, "question:kb")),
                "audience": "LAWYER",
                "role": "legal",
                "question": "База знаний недоступна. Проверьте применённые правила вручную.",
                "reason": "Не удалось получить утверждённую версию знаний.",
                "sources": [],
                "status": "OPEN",
            },
        )
        texts = []
    return [
        _evidence(start + index, f"Правило базы знаний: {text}", "legal")
        for index, text in enumerate(texts, 1)
    ]


def _requirements(
    run: Run, extraction: AgentResult, tender: Sequence[EvidenceItem]
) -> list[Requirement]:
    by_source = {item.source_id: item for item in tender}
    result: list[Requirement] = []
    for index, raw in enumerate(_objects(extraction.result.get("items"))):
        if not isinstance(raw, dict) or not raw.get("text"):
            continue
        raw_source = raw.get("source_id")
        source = (
            by_source.get(int(raw_source))
            if isinstance(raw_source, int | float) and int(raw_source) == raw_source
            else None
        )
        confidence = raw.get("confidence", 0.5)
        page = source.page if source and source.page else 1
        document_id = (
            source.document_id if source and source.document_id else uuid5(run.id, "tender")
        )
        result.append(
            Requirement.model_validate(
                {
                    "requirement_id": str(uuid5(run.id, f"requirement:{index}")),
                    "text": str(raw["text"])[:12000],
                    "kind": raw.get("kind")
                    if raw.get("kind")
                    in {
                        "penalty",
                        "deadline",
                        "security",
                        "qualification",
                        "resource",
                        "financial",
                        "other",
                    }
                    else "other",
                    "mandatory": bool(raw.get("mandatory", False)),
                    "value": raw.get("value"),
                    "unit": raw.get("unit"),
                    "source": {
                        "file_id": str(document_id),
                        "page": page,
                        "block_id": str(uuid5(run.id, f"block:{index}")),
                        "bbox": [0.0, 0.0, 0.0, 0.0],
                    },
                    "confidence": confidence if isinstance(confidence, float | int) else 0.5,
                    "needs_review": confidence < 0.6
                    if isinstance(confidence, float | int)
                    else True,
                    "template_set_version": "mvp-v1",
                }
            )
        )
    return result


def _match_stock(
    text: str, stock: Sequence[InventoryRow], needed: Decimal
) -> tuple[Decimal, Decimal, InventoryRow | None]:
    tokens = {word for word in text.casefold().split() if len(word) > 3}
    best: InventoryRow | None = None
    score = 0
    for row in stock:
        candidate = {word for word in row.product.casefold().split() if len(word) > 3}
        current = len(tokens & candidate)
        if current > score:
            best, score = row, current
    if best is None or score == 0:
        return Decimal(0), Decimal(0), None
    quantity = min(needed, best.quantity)
    return quantity, quantity * best.unit_cost_byn, best


def _select_purchases(
    run: Run,
    needed: Decimal,
    offers: Sequence[SupplierOfferRow],
    matches: Sequence[JsonValue],
    offer_evidence: Sequence[EvidenceItem],
) -> tuple[list[dict[str, JsonValue]], Decimal, Decimal]:
    by_source = {item.source_id: item for item in offer_evidence}
    candidates: list[tuple[Decimal, SupplierOfferRow]] = []
    for raw in matches:
        if not isinstance(raw, dict) or raw.get("matches") is not True:
            continue
        raw_source = raw.get("source_id")
        source = (
            by_source.get(int(raw_source))
            if isinstance(raw_source, int | float) and int(raw_source) == raw_source
            else None
        )
        if source is None or source.csv_row is None:
            continue
        row = next((item for item in offers if item.source.row == source.csv_row), None)
        if row is None:
            continue
        today = datetime.now(UTC).date()
        if row.offer_date > today or (row.valid_until is not None and row.valid_until < today):
            continue
        if row.valid_until is None:
            _remember_question(
                run,
                {
                    "question_id": str(uuid5(run.id, f"question:validity:{row.source.row}")),
                    "audience": "SPECIALIST",
                    "role": "supply",
                    "question": f"Подтвердите срок действия предложения {row.supplier}, строка {row.source.row}.",
                    "reason": "Срок действия не указан в CSV.",
                    "sources": [raw.get("source_id")],
                    "status": "OPEN",
                },
            )
            continue
        candidates.append(
            (
                row.quantity * row.unit_price_byn + row.delivery_cost_byn + row.additional_cost_byn,
                row,
            )
        )
    purchases: list[dict[str, JsonValue]] = []
    remaining = needed
    total = Decimal(0)
    for _, row in sorted(candidates, key=lambda item: (item[0], item[1].source.row)):
        if remaining <= 0:
            break
        quantity = min(remaining, row.quantity)
        line_cost = quantity * row.unit_price_byn + row.delivery_cost_byn + row.additional_cost_byn
        purchases.append(
            {
                "supplier": row.supplier,
                "quantity": decimal_text(quantity),
                "unit_price": decimal_text(row.unit_price_byn),
                "delivery_cost": decimal_text(row.delivery_cost_byn),
                "additional_cost": decimal_text(row.additional_cost_byn),
                "delivery_date": row.delivery_date.isoformat(),
                "source": f"{row.source.filename}:{row.source.row}",
            }
        )
        total += line_cost
        remaining -= quantity
    return purchases, total, remaining


async def _solve(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
    view: JobView,
    requirements: list[Requirement],
    agent_results: list[AgentResult],
    offers: list[SupplierOfferRow],
    stock: list[InventoryRow],
    offer_evidence: Sequence[EvidenceItem],
    supply: AgentResult | None,
    needed: Decimal,
) -> tuple[SolverResult | None, dict[str, JsonValue]]:
    search_text = " ".join([run.title, *(row.product for row in offers)])
    stock_quantity, stock_cost, stock_row = _match_stock(search_text, stock, needed)
    purchases: list[dict[str, JsonValue]] = []
    purchase_cost = Decimal(0)
    remaining = needed - stock_quantity
    if remaining > 0 and supply is not None:
        purchases, purchase_cost, remaining = _select_purchases(
            run,
            remaining,
            offers,
            _objects(supply.result.get("items")),
            offer_evidence,
        )
    if remaining > 0:
        _remember_question(
            run,
            {
                "question_id": str(uuid5(run.id, "question:shortage")),
                "audience": "SPECIALIST",
                "role": "supply",
                "question": f"Не хватает {decimal_text(remaining)} ед. Предложите поставщика или подтвердите закупку.",
                "reason": "Недостаточно подтверждённых остатков и предложений.",
                "sources": [],
                "status": "OPEN",
            },
        )
        if not _blocked(run, ("supply",)):
            _incomplete(
                run,
                "Недостаточно подтверждённых предложений для покрытия потребности. Цена не рассчитана.",
            )
        await run.checkpoint()
        return None, {}
    unit_cost = stock_row.unit_cost_byn if stock_row is not None else Decimal(0)
    offer_unit = (stock_cost + purchase_cost) / needed
    if offer_unit <= 0:
        offer_unit = Decimal("0.01")
    deadline = run.facts.delivery_deadline if run.facts else None
    source_ref = run.normalization.document.storage_path
    position = {
        "position_id": run.lot_id,
        "description": run.title,
        "quantity": decimal_text(needed),
        "available": decimal_text(stock_quantity),
        "unit_cost": decimal_text(unit_cost),
        "offer_unit_price": decimal_text(offer_unit),
        "supply_deadline": datetime.combine(deadline, time.min, UTC).isoformat()
        if deadline
        else None,
        "purchases": purchases,
        "alternatives": [],
    }
    if _blocked(run, _ROLES):
        await run.checkpoint()
        return None, position
    total_cost = stock_cost + purchase_cost
    target = run.target_margin if run.target_margin is not None else Decimal(0)
    recommended_price = total_cost * 100 / (100 - target) if total_cost else Decimal("0.01")
    estimate = await _call(
        http,
        settings,
        run,
        view,
        "estimate",
        {
            "currency": "BYN",
            "offer_price": decimal_text(recommended_price),
            "margin_threshold_percent": decimal_text(target),
            "threshold_source": {"url": source_ref, "locator": run.title},
            "positions": [
                {
                    "position_id": run.lot_id,
                    "quantity": decimal_text(needed),
                    "unit_cost": decimal_text(total_cost / needed),
                    "source": {"url": source_ref, "locator": run.title},
                }
            ],
        },
    )
    if estimate.status == "FAILED":
        return None, position
    agent_results = [item for item in run.role_results.values() if item.agent_role != "document"]
    trace = str(view.job.trace_id) or str(uuid5(run.id, "trace"))
    response = _ok(
        await http.post(
            _url(settings.solver_url, "/api/v1/solve"),
            headers={"X-Trace-Id": trace},
            json={
                "job_id": str(run.id),
                "kb_version": view.job.kb_version,
                "trace_id": trace,
                "as_of": datetime.now(UTC).date().isoformat(),
                "lot_ids": [run.lot_id],
                "requirements": [item.model_dump(mode="json") for item in requirements],
                "facts": [
                    {
                        "fact_id": str(uuid5(run.id, "stock-fact")),
                        "key": "own_stock_quantity",
                        "value": float(stock_quantity),
                        "source": source_ref,
                    }
                ],
                "profile": {
                    "regime": "commercial",
                    "task_class": "supply",
                    "positions": [position],
                    "target_margin_percent": decimal_text(run.target_margin)
                    if run.target_margin is not None
                    else None,
                    "budget_byn": decimal_text(run.budget) if run.budget is not None else None,
                },
                "agent_results": [item.model_dump(mode="json") for item in agent_results],
            },
        )
    )
    return SolverResult.model_validate_json(response.content), position


async def _documents(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
    view: JobView,
    result: SolverResult,
) -> tuple[dict[str, bytes], list[JsonValue]]:
    narrative_result = run.role_results.get("document")
    narrative = narrative_result.result.get("narrative") if narrative_result else None
    payload = {
        "evidence": [
            {
                "source_id": 1,
                "text": f"Вердикт: {result.recommendation.value if isinstance(result.recommendation, Recommendation) else result.status}. Причины: {result.stop_reasons}.",
                "category": "normalization",
            },
            {
                "source_id": 2,
                "text": result.estimate.model_dump_json(),
                "category": "normalization",
            },
            {
                "source_id": 3,
                "text": "\n".join(item.text for item in result.requirements) or run.title,
                "category": "normalization",
            },
            {
                "source_id": 4,
                "text": "\n".join(
                    str(item.result.get("summary", ""))
                    for item in run.role_results.values()
                    if item.agent_role != "document"
                )
                or run.title,
                "category": "normalization",
            },
        ],
        "solver_result": result.model_dump(mode="json"),
        "narrative": narrative
        if isinstance(narrative, str)
        else "Отчёт сформирован по проверенным данным.",
    }
    generated = await _call(http, settings, run, view, "document", payload)
    if generated.status == "DONE":
        raw = generated.result.get("artifacts")
        if isinstance(raw, list):
            raw = _mvp_artifacts(raw)
            return await _download_artifacts(http, settings, raw), raw
    # The document agent can keep asking questions after every answer. Once a
    # human resolved its questions, do not loop forever or fail the run: render a
    # preliminary package from the validated solver result and known narrative.
    narrative = generated.result.get("narrative")
    if not isinstance(narrative, str) or not narrative.strip():
        narrative = "Отчёт сформирован по проверенным данным."
    rendering = result.model_copy(update={"status": "READY", "preliminary": True})
    render_view = (
        view.model_copy(
            update={"execution_id": uuid5(view.execution_id, f"artifacts:{run.attempt}")}
        )
        if view.execution_id is not None
        else view
    )
    rendered = await agent(
        http,
        settings,
        render_view,
        "document",
        {
            "solver_result": rendering.model_dump(mode="json"),
            "narrative": narrative,
        },
    )
    raw = rendered.result.get("artifacts")
    if rendered.status == "DONE" and isinstance(raw, list):
        raw = _mvp_artifacts(raw)
        if not raw:
            return {}, []
        run.role_results["document"] = rendered
        run.stage_errors.pop("document", None)
        run.message(
            "document",
            "orchestrator",
            rendered.status,
            "document",
            {"task_id": str(rendered.task_id), "result": {**rendered.result, "artifacts": raw}},
        )
        return await _download_artifacts(http, settings, raw), raw
    return {}, []


def _mvp_artifacts(raw: list[JsonValue]) -> list[JsonValue]:
    """The MVP receipt accepts PDF and XLSX only; legacy rendering also adds DOCX."""
    return [item for item in raw if isinstance(item, dict) and item.get("kind") in {"PDF", "XLSX"}]


async def _download_artifacts(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    raw: list[JsonValue],
) -> dict[str, bytes]:
    artifacts: dict[str, bytes] = {}
    for item in raw:
        artifact = Artifact.model_validate(item)
        response = _ok(
            await http.get(
                _url(settings.agents_url, artifact.file_path),
                headers=_auth(settings.artifact_token),
            )
        )
        _verify_content(artifact, response.content)
        artifacts[artifact.display_name] = response.content
    return artifacts


async def run_mvp(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
) -> None:
    """Execute all seven roles, then compute and publish the recommendation."""
    run.error = None
    for question in run.questions:
        evidence = question.get("evidence")
        if isinstance(evidence, list):
            question["evidence"] = _unique_evidence(evidence)
    if run.view is None:
        job = Job(
            job_id=run.id,
            idempotency_key=str(run.id),
            source="web",
            created_at=run.created_at,
            status="ACCEPTED",
            kb_version=settings.kb_version,
            lot_ids=[run.lot_id],
            documents=[
                item.document
                for item in [
                    *run.uploads,
                    run.normalization,
                    *(x for x in (run.offers_upload, run.stock_upload) if x is not None),
                ]
            ],
            profile_ref=settings.web_profile_ref,
            trace_id=uuid5(run.id, "trace"),
            lot=LotSelection(lot_id=run.lot_id, lot_title=run.title),
            own_stock_absent=run.no_own_stock,
            document_categories={
                item.document.file_id: item.category
                for item in [
                    *run.uploads,
                    run.normalization,
                    *(x for x in (run.offers_upload, run.stock_upload) if x is not None),
                ]
            },
            skip_reviews=True,
            no_final_approval=True,
        )
        response = _ok(
            await http.post(
                _url(settings.orchestrator_url, "/api/v1/jobs"),
                headers=_auth(settings.service_token),
                json=job.model_dump(mode="json"),
            )
        )
        run.view = JobView.model_validate_json(response.content)
        await run.checkpoint()
    view = run.view
    tender, review = await _tender_evidence(http, settings, run)
    run.extraction_review = review
    run.extraction_confirmed = True
    if not tender:
        run.stage_errors["extraction"] = (
            "Не удалось получить читаемый текст документов. Повторите извлечение."
        )
        await run.checkpoint()
        return
    offers = (
        parse_offers(run.offers_upload.data, run.offers_upload.document.name)
        if run.offers_upload
        else []
    )
    stock = (
        parse_inventory(run.stock_upload.data, run.stock_upload.document.name)
        if run.stock_upload
        else []
    )
    offer_evidence = [
        _evidence(index, _offer_text(row), "supplier_offers", csv_row=row.source.row)
        for index, row in enumerate(offers, len(tender) + 1)
    ]
    stock_evidence = [
        _evidence(index, _stock_text(row), "own_stock", csv_row=row.source.row)
        for index, row in enumerate(stock, len(tender) + len(offer_evidence) + 1)
    ]
    legal_evidence = await _legal_evidence(
        http,
        settings,
        run,
        len(tender) + len(offer_evidence) + len(stock_evidence) + 1,
    )

    extraction = await _call(
        http,
        settings,
        run,
        view,
        "extraction",
        {"evidence": [i.model_dump(mode="json") for i in tender], "lot_id": run.lot_id},
    )
    await _call(
        http,
        settings,
        run,
        view,
        "legal",
        {"evidence": [i.model_dump(mode="json") for i in [*tender, *legal_evidence]]},
    )
    if _blocked(run, ("extraction",)):
        return
    needed = _required_quantity(run, extraction)
    if needed is None:
        _questions(
            extraction.model_copy(
                update={
                    "result": {
                        "questions": [
                            {
                                "audience": "SPECIALIST",
                                "question": "Укажите количество товара и единицу измерения выбранного лота.",
                                "reason": "В извлечённых требованиях нет однозначного подтверждённого количества. Расчёт остановлен.",
                                "source_ids": [item.source_id for item in tender],
                            }
                        ]
                    }
                }
            ),
            run,
            prefix="quantity",
        )
        if not _blocked(run, ("extraction",)):
            _incomplete(run, "Количество товара не подтверждено. Цена не рассчитана.")
        await run.checkpoint()
        return
    supply_input = {
        "evidence": [i.model_dump(mode="json") for i in [*tender, *offer_evidence]],
        "lot_id": run.lot_id,
    }
    supply = await _call(http, settings, run, view, "supply", supply_input) if offers else None
    stock_quantity, _, _ = _match_stock(
        " ".join([run.title, *(row.product for row in offers)]), stock, needed
    )
    await _call(
        http,
        settings,
        run,
        view,
        "resource",
        {
            "positions": [
                {
                    "position_id": run.lot_id,
                    "required_quantity": decimal_text(needed),
                    "available_quantity": decimal_text(stock_quantity),
                    "source": {
                        "url": run.normalization.document.storage_path,
                        "locator": run.title,
                    },
                }
            ]
        },
    )
    if _blocked(run, ("extraction", "legal", "supply", "resource", "estimate")):
        return
    requirements = _requirements(run, extraction, tender)
    agent_results = [item for item in run.role_results.values() if item.agent_role != "document"]
    if view.solver_result is not None:
        result = view.solver_result
        position = run.report.get("positions", {}) if run.report else {}
    else:
        result, position = await _solve(
            http,
            settings,
            run,
            view,
            requirements,
            agent_results,
            offers,
            stock,
            offer_evidence,
            supply,
            needed,
        )
    if result is None:
        return
    if any(item.get("status") in {"SKIPPED", "DEFERRED"} for item in run.questions):
        result = result.model_copy(update={"preliminary": True})
    if view.solver_result is None:
        run.view = await _post_job(
            http,
            settings,
            view,
            "solver-result",
            {"execution_id": str(view.execution_id), "result": result.model_dump(mode="json")},
        )
    view = run.view

    verdict = (
        result.recommendation.value
        if isinstance(result.recommendation, Recommendation)
        else result.status
    )
    price = result.estimate.offer_price if isinstance(result.estimate, Estimate) else "нет расчёта"
    run.report = {
        "verdict": verdict,
        "status": result.status,
        "preliminary": True,
        "price_options": [item.model_dump(mode="json") for item in result.price_options],
        "estimate": result.estimate.model_dump(mode="json"),
        "reasons": [str(item) for item in result.stop_reasons],
        "risks": [item.model_dump(mode="json") for item in result.risks],
        "positions": position,
        "sources": [
            item.model_dump(mode="json") for item in [*tender, *offer_evidence, *stock_evidence]
        ],
    }
    await run.checkpoint()
    risk_start = len(tender) + 1
    risk_evidence = [
        _evidence(
            risk_start,
            f"Вердикт решателя: {verdict}; причины: {result.stop_reasons}.",
            "normalization",
        ),
        _evidence(risk_start + 1, f"Рекомендуемая цена: {price} BYN.", "normalization"),
    ]
    for role_result in run.role_results.values():
        if role_result.agent_role in {"legal", "resource", "supply", "estimate"}:
            risk_evidence.append(
                _evidence(
                    risk_start + len(risk_evidence),
                    json.dumps(role_result.result, ensure_ascii=False),
                    "normalization",
                )
            )
    await _call(
        http,
        settings,
        run,
        view,
        "risk",
        {"evidence": [i.model_dump(mode="json") for i in [*tender, *risk_evidence]]},
    )
    if _blocked(run, ("risk",)):
        return
    if any(item.get("status") in {"SKIPPED", "DEFERRED"} for item in run.questions):
        result = result.model_copy(update={"preliminary": True})
    artifacts, raw = await _documents(http, settings, run, view, result)
    if _blocked(run, ("document",)):
        return
    if not artifacts:
        return
    run.artifacts.update(artifacts)
    await run.checkpoint()
    run.view = await _post_job(
        http,
        settings,
        view,
        "artifacts",
        {
            "execution_id": str(view.execution_id),
            "artifacts": raw,
            "contract_version": 2,
        },
    )
    if run.report is not None:
        run.report["preliminary"] = any(
            item.get("status") in {"SKIPPED", "DEFERRED"} for item in run.questions
        )
    await run.checkpoint()
