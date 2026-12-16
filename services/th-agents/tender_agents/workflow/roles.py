from decimal import Decimal, localcontext
from typing import Literal

from pydantic import JsonValue

from contracts.agent_task import (
    AgentResult,
    DocumentAgentTask,
    EstimateAgentTask,
    EstimateInput,
    EvidenceDocumentInput,
    EvidenceExtractionInput,
    EvidenceInput,
    EvidenceLegalInput,
    EvidenceRiskInput,
    EvidenceSupplyInput,
    ExtractionAgentTask,
    ExtractionInput,
    LegalAgentTask,
    LegalInput,
    ModelCall,
    ResourceAgentTask,
    ResourceInput,
    RiskAgentTask,
    SupplyAgentTask,
    SupplyInput,
    TypedAgentTask,
)
from tender_agents.infrastructure.gateway import (
    GatewayFailure,
    ModelGateway,
    StructuredResponse,
    StructuredTask,
)

type Evidence = list[dict[str, JsonValue]]
type Findings = tuple[dict[str, JsonValue], Evidence, bool, list[ModelCall]]
type AnalysisTask = (
    ExtractionAgentTask
    | LegalAgentTask
    | ResourceAgentTask
    | EstimateAgentTask
    | SupplyAgentTask
    | RiskAgentTask
)
type EvidenceTask = (
    ExtractionAgentTask | LegalAgentTask | SupplyAgentTask | DocumentAgentTask | RiskAgentTask
)

_MIN_CONFIDENCE = 0.6


def finding_result(
    task: TypedAgentTask,
    result: dict[str, JsonValue],
    evidence: Evidence,
    status: Literal["DONE", "NEEDS_REVIEW", "FAILED"],
    model_calls: list[ModelCall] | None = None,
) -> AgentResult:
    return AgentResult(
        task_id=task.task_id,
        job_id=task.job_id,
        agent_role=task.agent_role,
        status=status,
        result=result,
        evidence=evidence,
        model_calls=model_calls or [],
        trace_id=task.trace_id,
    )


async def _structured(
    task: EvidenceTask,
    data: EvidenceInput,
    gateway: ModelGateway,
    model_task: StructuredTask,
) -> Findings:
    response: StructuredResponse = await gateway.invoke_structured(
        model_task, task.job_id, task.trace_id, data.prompt_version, data.evidence
    )
    answer = response.answer
    sources = {item.source_id: item for item in data.evidence}
    evidence: Evidence = [
        {
            "source_id": item.source_id,
            "category": item.category,
            "source": sources[item.source_id].model_dump(mode="json"),
        }
        for item in answer.items
        if item.source_id in sources
    ]
    for question in answer.questions:
        for source_id in question.source_ids:
            if source_id in sources:
                evidence.append(
                    {
                        "source_id": source_id,
                        "kind": "question",
                        "question": question.question,
                        "source": sources[source_id].model_dump(mode="json"),
                    }
                )
    result: dict[str, JsonValue] = {
        "kind": answer.kind,
        "summary": answer.summary,
        "confidence": answer.confidence,
        "items": [item.model_dump(mode="json") for item in answer.items],
        "questions": [question.model_dump(mode="json") for question in answer.questions],
    }
    if answer.verdict is not None:
        result["verdict"] = answer.verdict
    if answer.conditions:
        conditions: list[JsonValue] = list(answer.conditions)
        result["conditions"] = conditions
    if answer.narrative is not None:
        result["narrative"] = answer.narrative
    uncertain = [item for item in answer.items if item.confidence < _MIN_CONFIDENCE]
    if not answer.questions and (answer.confidence < _MIN_CONFIDENCE or uncertain):
        result["questions"] = [
            {
                "audience": "LAWYER" if task.agent_role == "legal" else "SPECIALIST",
                "question": "Уточните данные: "
                + (
                    "; ".join(item.text for item in uncertain)
                    or answer.summary
                    or "недостаточно подтверждённых сведений для этого этапа"
                ),
                "reason": "Уверенность модели ниже допустимого уровня 60%.",
                "source_ids": [item.source_id for item in uncertain]
                or [item.source_id for item in data.evidence],
            }
        ]
    review = bool(result["questions"])
    calls = [
        ModelCall(
            trace_id=task.trace_id,
            model_version=response.model_version,
            prompt_version=response.prompt_version,
        )
    ]
    return result, evidence, review, calls


async def analyze(task: AnalysisTask | DocumentAgentTask, gateway: ModelGateway) -> AgentResult:
    match task:
        case ExtractionAgentTask(input=EvidenceExtractionInput() as data):
            result, evidence, review, calls = await _structured(
                task, data, gateway, "requirement_extraction"
            )
        case LegalAgentTask(input=EvidenceLegalInput() as data):
            result, evidence, review, calls = await _structured(task, data, gateway, "legal_review")
        case SupplyAgentTask(input=EvidenceSupplyInput() as data):
            result, evidence, review, calls = await _structured(
                task, data, gateway, "supply_matching"
            )
            review = review or _supply_conflicts(result, data)
        case DocumentAgentTask(input=EvidenceDocumentInput() as data):
            result, evidence, review, calls = await _structured(
                task, data, gateway, "report_narrative"
            )
        case RiskAgentTask(input=EvidenceRiskInput() as data):
            result, evidence, review, calls = await _structured(task, data, gateway, "risk_review")
        case ExtractionAgentTask(input=ExtractionInput() as data):
            result, evidence, review, calls = _extract(data)
        case LegalAgentTask(input=LegalInput() as data):
            result, evidence, review, calls = _legal(data)
        case ResourceAgentTask(input=data):
            result, evidence, review, calls = _resource(data)
        case EstimateAgentTask(input=data):
            result, evidence, review, calls = _estimate(data)
        case SupplyAgentTask(input=SupplyInput() as data):
            result, evidence, review, calls = _supply(data)
        case _:
            raise GatewayFailure("invalid_request", task.trace_id)
    return finding_result(task, result, evidence, "NEEDS_REVIEW" if review else "DONE", calls)


def _supply_conflicts(result: dict[str, JsonValue], data: EvidenceSupplyInput) -> bool:
    """Do not accept an LLM match that the supplied offer data cannot support."""
    by_source = {item.source_id: item for item in data.evidence}
    items = result.get("items")
    if not isinstance(items, list):
        return True
    for raw in items:
        if not isinstance(raw, dict) or raw.get("matches") is not True:
            continue
        source = by_source.get(raw.get("source_id"))  # type: ignore[arg-type]
        if source is None or not source.text.strip():
            return True
    return False


def _extract(data: ExtractionInput) -> Findings:
    requirements: list[JsonValue] = [item.model_dump(mode="json") for item in data.requirements]
    review_ids: list[JsonValue] = [
        str(item.requirement_id) for item in data.requirements if item.needs_review
    ]
    return (
        {"requirements": requirements, "review_requirement_ids": review_ids},
        [
            {
                "requirement_id": str(item.requirement_id),
                "source": item.source.model_dump(mode="json"),
                "confidence": item.confidence,
            }
            for item in data.requirements
        ],
        not requirements or bool(review_ids),
        [],
    )


def _legal(data: LegalInput) -> Findings:
    clauses: list[JsonValue] = [clause.model_dump(mode="json") for clause in data.clauses]
    review = not clauses or any(clause.requires_review for clause in data.clauses)
    return (
        {"regime": data.regime, "clauses": clauses},
        [
            {"kind": "regime", "source": data.regime_source.model_dump(mode="json")},
            *(
                {"kind": "clause", "source": clause.source.model_dump(mode="json")}
                for clause in data.clauses
            ),
        ],
        review,
        [],
    )


def _resource(data: ResourceInput) -> Findings:
    positions: list[JsonValue] = []
    evidence: Evidence = []
    review = False
    for position in data.positions:
        shortage = max(Decimal(0), position.required_quantity - position.available_quantity)
        positions.append(
            {
                "position_id": position.position_id,
                "required_quantity": str(position.required_quantity),
                "available_quantity": str(position.available_quantity),
                "covered": shortage == 0,
                "shortage": str(shortage),
                "supply_deadline": None,
                "alternatives": [],
            }
        )
        review |= shortage > 0
        evidence.append(
            {"position_id": position.position_id, "source": position.source.model_dump(mode="json")}
        )
    return {"resources": positions}, evidence, review, []


def _estimate(data: EstimateInput) -> Findings:
    lines: list[JsonValue] = []
    evidence: Evidence = []
    with localcontext() as context:
        context.prec = 40
        total_cost = Decimal(0)
        for position in data.positions:
            cost = position.quantity * position.unit_cost
            total_cost += cost
            lines.append(
                {
                    "position_id": position.position_id,
                    "quantity": str(position.quantity),
                    "unit_cost": str(position.unit_cost),
                    "cost": str(cost),
                }
            )
            evidence.append(
                {
                    "position_id": position.position_id,
                    "source": position.source.model_dump(mode="json"),
                }
            )
        margin = (data.offer_price - total_cost) * 100 / data.offer_price
        below_threshold = (data.offer_price - total_cost) * 100 < (
            data.margin_threshold_percent * data.offer_price
        )
        display_margin = str(margin.quantize(Decimal("0.0001")))
    evidence.append(
        {"kind": "margin_threshold", "source": data.threshold_source.model_dump(mode="json")}
    )
    return (
        {
            "estimate": {
                "positions": lines,
                "total_cost": str(total_cost),
                "offer_price": str(data.offer_price),
                "margin_percent": display_margin,
                "threshold": str(data.margin_threshold_percent),
                "threshold_source": data.threshold_source.model_dump(mode="json"),
            },
            "currency": data.currency,
            "below_threshold": below_threshold,
        },
        evidence,
        below_threshold,
        [],
    )


def _supply(data: SupplyInput) -> Findings:
    positions: list[JsonValue] = []
    evidence: Evidence = []
    review = False
    for position in data.positions:
        alternatives: list[JsonValue] = []
        covered = False
        for offer in sorted(position.offers, key=lambda item: (item.delivery_at, item.supplier)):
            viable = (
                offer.available_quantity >= position.required_quantity
                and offer.delivery_at <= position.delivery_deadline
            )
            covered |= viable
            alternatives.append({**offer.model_dump(mode="json"), "eligible": viable})
            evidence.append(
                {
                    "position_id": position.position_id,
                    "supplier": offer.supplier,
                    "source": offer.source.model_dump(mode="json"),
                }
            )
        review |= not covered
        positions.append(
            {
                "position_id": position.position_id,
                "required_quantity": str(position.required_quantity),
                "delivery_deadline": position.delivery_deadline.isoformat(),
                "covered": covered,
                "alternatives": alternatives,
            }
        )
        evidence.append(
            {"position_id": position.position_id, "source": position.source.model_dump(mode="json")}
        )
    return {"positions": positions}, evidence, review, []


def approved_handoff(task: DocumentAgentTask) -> bool:
    if isinstance(task.input, EvidenceDocumentInput):
        return task.input.solver_result.job_id == task.job_id
    result = task.input.solver_result if hasattr(task.input, "solver_result") else None
    approval = getattr(task.input, "approval", None)
    if result is None:
        return False
    if approval is None:
        return result.status == "READY" and bool(getattr(task.input, "narrative", None))
    return (
        result.job_id == approval.job_id == task.job_id
        and result.kb_version == task.kb_version
        and result.status == "READY"
        and approval.reason_code == "FINAL_APPROVAL"
        and approval.decision == "APPROVED"
        and not approval.timeout
    )
