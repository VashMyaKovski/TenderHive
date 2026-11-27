"""Seven-role MVP workflow for one tender lot.

All figures used by the solver come from validated CSV rows or from code; the LLM
only extracts, matches and explains. Every LLM item must reference numbered evidence.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, time
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from pydantic import JsonValue

from contracts.agent_task import AgentResult, EvidenceItem
from contracts.csv_v1 import InventoryRow, SupplierOfferRow
from contracts.models import Artifact, Estimate, Job, Recommendation, Requirement, SolverResult
from tender_orchestrator.csv_inputs import parse_inventory, parse_offers
from tender_orchestrator.demo_flow import _auth, _ok, _post_job, _url, _verify_content, agent
from tender_orchestrator.models import JobView
from tender_orchestrator.workbench_extraction import ExtractionReview, extract
from tender_orchestrator.workbench_flow import Run, WorkbenchSettings
from tender_orchestrator.workbench_inputs import decimal_text

_LOG = logging.getLogger("uvicorn.error.mvp")
_ROLES = ("extraction", "legal", "supply", "resource", "estimate", "risk", "document")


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
    try:
        number = Decimal(str(value).replace(",", "."))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number > 0 else None


async def _call(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
    view: JobView,
    role: str,
    payload: dict[str, object],
) -> AgentResult:
    run.message("orchestrator", role, "SENT", role, None)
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
    await run.checkpoint()
    return result


def _questions(result: AgentResult, run: Run, *, prefix: str) -> None:
    for raw in result.result.get("questions", []):
        if not isinstance(raw, dict):
            continue
        question = {
            "question_id": str(uuid5(run.id, f"question:{prefix}:{len(run.questions)}")),
            "audience": raw.get("audience", "SPECIALIST"),
            "role": result.agent_role,
            "question": raw.get("question", ""),
            "reason": raw.get("reason", ""),
            "sources": raw.get("source_ids", []),
            "status": "OPEN",
        }
        if question not in run.questions:
            run.questions.append(question)


async def _tender_evidence(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
) -> tuple[list[EvidenceItem], ExtractionReview | None]:
    evidence: list[EvidenceItem] = []
    review: ExtractionReview | None = None
    if settings.web_docintel_url is not None and run.uploads:
        review = await extract(
            http, settings.web_docintel_url, run.id, uuid5(run.id, "trace"), run.uploads
        )
        for index, item in enumerate(review.requirements, 1):
            upload = next(
                (u for u in run.uploads if u.document.file_id == item.source.file_id), None
            )
            evidence.append(
                _evidence(
                    index,
                    f"{item.text} | значение: {item.value} | единица: {item.unit}",
                    "tender",
                    page=item.source.page,
                    document_id=upload.document.file_id if upload else None,
                )
            )
    if not evidence:
        texts = [
            f"{run.title}. Лот: {run.lot_id}.",
            *(f"{item.document.name}: {item.data[:4000].decode('utf-8', 'replace')}" for item in run.uploads),
        ]
        if run.context:
            texts.append(run.context)
        evidence = [
            _evidence(index, text, "tender") for index, text in enumerate(texts, 1) if text.strip()
        ]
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
    except (httpx.HTTPError, ValueError, RuntimeError):
        run.questions.append(
            {
                "question_id": str(uuid5(run.id, "question:kb")),
                "audience": "LAWYER",
                "role": "legal",
                "question": "База знаний недоступна. Проверьте применённые правила вручную.",
                "reason": "Не удалось получить утверждённую версию знаний.",
                "sources": [],
                "status": "OPEN",
            }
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
    for index, raw in enumerate(extraction.result.get("items", [])):
        if not isinstance(raw, dict) or not raw.get("text"):
            continue
        source = by_source.get(raw.get("source_id"))  # type: ignore[arg-type]
        confidence = raw.get("confidence", 0.5)
        page = source.page if source and source.page else 1
        document_id = source.document_id if source and source.document_id else uuid5(run.id, "tender")
        result.append(
            Requirement.model_validate(
                {
                    "requirement_id": str(uuid5(run.id, f"requirement:{index}")),
                    "text": str(raw["text"])[:12000],
                    "kind": raw.get("kind") if raw.get("kind") in {
                        "penalty", "deadline", "security", "qualification",
                        "resource", "financial", "other"
                    } else "other",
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
                    "needs_review": bool(raw.get("confidence", 1) < 0.6),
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
        source = by_source.get(raw.get("source_id"))  # type: ignore[arg-type]
        if source is None or source.csv_row is None:
            continue
        row = next((item for item in offers if item.source.row == source.csv_row), None)
        if row is None:
            continue
        today = datetime.now(UTC).date()
        if row.offer_date > today or (row.valid_until is not None and row.valid_until < today):
            continue
        if row.valid_until is None:
            run.questions.append(
                {
                    "question_id": str(uuid5(run.id, f"question:validity:{row.source.row}")),
                    "audience": "SPECIALIST",
                    "role": "supply",
                    "question": f"Подтвердите срок действия предложения {row.supplier}, строка {row.source.row}.",
                    "reason": "Срок действия не указан в CSV.",
                    "sources": [raw.get("source_id")],
                    "status": "OPEN",
                }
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
) -> tuple[SolverResult, dict[str, JsonValue]]:
    needed = _number(run.facts.quantity) if run.facts else Decimal(1)
    needed = needed or Decimal(1)
    search_text = " ".join([run.title, *(row.product for row in offers)])
    stock_quantity, stock_cost, stock_row = _match_stock(search_text, stock, needed)
    purchases: list[dict[str, JsonValue]] = []
    purchase_cost = Decimal(0)
    remaining = needed - stock_quantity
    if remaining > 0 and supply is not None:
        purchases, purchase_cost, remaining = _select_purchases(
            run, remaining, offers, supply.result.get("items", []), offer_evidence
        )
    if remaining > 0:
        run.questions.append(
            {
                "question_id": str(uuid5(run.id, "question:shortage")),
                "audience": "SPECIALIST",
                "role": "supply",
                "question": f"Не хватает {decimal_text(remaining)} ед. Предложите поставщика или подтвердите закупку.",
                "reason": "Недостаточно подтверждённых остатков и предложений.",
                "sources": [],
                "status": "OPEN",
            }
        )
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
                "text": f"Вердикт: {result.recommendation.value}. Причины: {result.stop_reasons}.",
                "category": "normalization",
            }
        ],
        "solver_result": result.model_dump(mode="json"),
        "narrative": narrative if isinstance(narrative, str) else "Отчёт сформирован по проверенным данным.",
    }
    generated = await _call(http, settings, run, view, "document", payload)
    raw = generated.result.get("artifacts")
    if not isinstance(raw, list):
        raise RuntimeError("document agent returned no artifacts")
    artifacts: dict[str, bytes] = {}
    for item in raw:
        artifact = Artifact.model_validate(item)
        response = _ok(
            await http.get(
                _url(settings.agents_url, artifact.file_path), headers=_auth(settings.artifact_token)
            )
        )
        _verify_content(artifact, response.content)
        artifacts[f"offer.{artifact.kind.lower()}"] = response.content
    return artifacts, raw


async def run_mvp(
    http: httpx.AsyncClient,
    settings: WorkbenchSettings,
    run: Run,
) -> None:
    """Execute all seven roles, then compute and publish the recommendation."""
    run.error = None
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
            lot={"lot_id": run.lot_id, "lot_title": run.title},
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
    offers = parse_offers(run.offers_upload.data, run.offers_upload.document.name) if run.offers_upload else []
    stock = parse_inventory(run.stock_upload.data, run.stock_upload.document.name) if run.stock_upload else []
    offer_evidence = [
        _evidence(index, _offer_text(row), "supplier_offers", csv_row=row.source.row)
        for index, row in enumerate(offers, len(tender) + 1)
    ]
    stock_evidence = [
        _evidence(index, _stock_text(row), "own_stock", csv_row=row.source.row)
        for index, row in enumerate(stock, len(tender) + len(offer_evidence) + 1)
    ]
    legal_evidence = await _legal_evidence(http, settings, run, len(tender) + len(offer_evidence) + len(stock_evidence) + 1)

    extraction = await _call(
        http, settings, run, view, "extraction", {"evidence": [i.model_dump(mode="json") for i in tender], "lot_id": run.lot_id}
    )
    _questions(extraction, run, prefix="extraction")
    legal = await _call(
        http, settings, run, view, "legal", {"evidence": [i.model_dump(mode="json") for i in [*tender, *legal_evidence]]}
    )
    _questions(legal, run, prefix="legal")
    supply_input = {
        "evidence": [i.model_dump(mode="json") for i in [*tender, *offer_evidence]],
        "lot_id": run.lot_id,
    }
    supply = await _call(http, settings, run, view, "supply", supply_input) if offers else None
    if supply is not None:
        _questions(supply, run, prefix="supply")
    for role, payload in (
        ("resource", {"positions": [{
            "position_id": run.lot_id,
            "required_quantity": decimal_text(run.facts.quantity if run.facts else Decimal(1)),
            "available_quantity": decimal_text(sum((row.quantity for row in stock), Decimal(0))),
            "source": {"url": run.normalization.document.storage_path, "locator": run.title},
        }]}),
        ("estimate", {
            "currency": "BYN",
            "offer_price": decimal_text((run.target_margin and Decimal(1)) or Decimal(1)),
            "margin_threshold_percent": decimal_text(run.target_margin or Decimal(0)),
            "threshold_source": {"url": run.normalization.document.storage_path, "locator": run.title},
            "positions": [{
                "position_id": run.lot_id,
                "quantity": decimal_text(run.facts.quantity if run.facts else Decimal(1)),
                "unit_cost": decimal_text(stock[0].unit_cost_byn if stock else Decimal(0)),
                "source": {"url": run.normalization.document.storage_path, "locator": run.title},
            }],
        }),
    ):
        await _call(http, settings, run, view, role, payload)

    requirements = _requirements(run, extraction, tender)
    agent_results = [item for item in run.role_results.values() if item.agent_role != "document"]
    result, position = await _solve(
        http, settings, run, view, requirements, agent_results, offers, stock, offer_evidence, supply
    )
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
    risk_start = len(tender) + 1
    risk_evidence = [
        _evidence(
            risk_start,
            f"Вердикт решателя: {verdict}; причины: {result.stop_reasons}.",
            "normalization",
        ),
        _evidence(risk_start + 1, f"Рекомендуемая цена: {price} BYN.", "normalization"),
    ]
    risk = await _call(
        http,
        settings,
        run,
        view,
        "risk",
        {"evidence": [i.model_dump(mode="json") for i in [*tender, *risk_evidence]]},
    )
    _questions(risk, run, prefix="risk")
    artifacts, raw = await _documents(http, settings, run, view, result)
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
    run.report = {
        "verdict": verdict,
        "status": result.status,
        "preliminary": bool(run.questions),
        "price_options": [item.model_dump(mode="json") for item in result.price_options],
        "estimate": result.estimate.model_dump(mode="json"),
        "reasons": [str(item) for item in result.stop_reasons],
        "risks": [item.model_dump(mode="json") for item in result.risks],
        "positions": position,
        "sources": [item.model_dump(mode="json") for item in [*tender, *offer_evidence, *stock_evidence]],
    }
    await run.checkpoint()
