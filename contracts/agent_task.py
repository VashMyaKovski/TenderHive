from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, StringConstraints, model_validator

from contracts.docintel_v1 import SourceReference as DocumentSource
from contracts.models import (
    DocumentCategory,
    HumanDecision,
    QuestionAudience,
    Requirement,
    SolverResult,
    UtcDatetime,
)
from contracts.risk_task_v1 import (
    Confidence,
    Contract,
    Identifier,
    RiskInput,
    SourceReference,
    Text,
)

type AgentRole = Literal[
    "risk", "legal", "resource", "estimate", "supply", "extraction", "document"
]
type AgentStatus = Literal["DONE", "NEEDS_REVIEW", "FAILED"]
type Quantity = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=4)]
type PositiveQuantity = Annotated[Quantity, Field(gt=0)]
type Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
type Margin = Annotated[Decimal, Field(ge=-100, le=100, max_digits=7, decimal_places=4)]
type Supplier = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
# A2A carries numbers through a protobuf Struct, so integral floats must be accepted.
type SourceId = Annotated[int, Field(ge=1)]
type RequirementKind = Literal[
    "penalty", "deadline", "security", "qualification", "resource", "financial", "other"
]


class EvidenceItem(Contract):
    """A numbered piece of evidence sent to a model; the number is stable after masking."""

    source_id: SourceId
    text: Text
    category: DocumentCategory
    document_id: UUID | None = None
    page: int | None = None
    csv_row: int | None = None
    source: DocumentSource | None = None


class QuestionDraft(Contract):
    audience: QuestionAudience
    question: Text
    reason: Text
    source_ids: Annotated[list[SourceId], Field(max_length=24)] = Field(default_factory=list)


class ExtractedRequirementDraft(Contract):
    source_id: SourceId
    text: Text
    kind: RequirementKind
    mandatory: bool = False
    value: str | None = None
    unit: str | None = None
    confidence: Confidence


class ExtractionResult(Contract):
    items: Annotated[list[ExtractedRequirementDraft], Field(max_length=200)] = Field(
        default_factory=list
    )
    questions: Annotated[list[QuestionDraft], Field(max_length=50)] = Field(default_factory=list)
    summary: str = ""


class LegalFindingDraft(Contract):
    source_id: SourceId
    assessment: Text
    rule_ref: str | None = None
    severity: Literal["mandatory_breach", "recommendation", "unclear"] = "unclear"


class LegalResult(Contract):
    findings: Annotated[list[LegalFindingDraft], Field(max_length=100)] = Field(
        default_factory=list
    )
    questions: Annotated[list[QuestionDraft], Field(max_length=50)] = Field(default_factory=list)
    summary: str = ""


class SupplyMatchDraft(Contract):
    position_id: Identifier
    source_id: SourceId
    matches: bool
    reason: str = ""
    confidence: Confidence = 0


class SupplyResult(Contract):
    matches: Annotated[list[SupplyMatchDraft], Field(max_length=200)] = Field(default_factory=list)
    questions: Annotated[list[QuestionDraft], Field(max_length=50)] = Field(default_factory=list)
    summary: str = ""


class RiskFindingDraft(Contract):
    source_ids: list[SourceId]
    category: str
    level: str
    basis: str
    mitigation: str | None = None


class RiskReviewResult(Contract):
    risks: Annotated[list[RiskFindingDraft], Field(max_length=100)] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    verdict: Literal["PARTICIPATE", "PARTICIPATE_WITH_CONDITIONS", "NOT_PARTICIPATE"]
    questions: Annotated[list[QuestionDraft], Field(max_length=50)] = Field(default_factory=list)
    summary: str = ""


class DocumentResult(Contract):
    narrative: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)
    ]


class EvidenceInput(Contract):
    """Evidence-based input for roles that analyse text with an LLM."""

    evidence: Annotated[list[EvidenceItem], Field(min_length=1, max_length=24)]
    lot_id: Identifier | None = None
    prompt_version: Identifier = "v1"


class EvidenceExtractionInput(EvidenceInput):
    pass


class EvidenceLegalInput(EvidenceInput):
    pass


class EvidenceSupplyInput(EvidenceInput):
    pass


class EvidenceRiskInput(EvidenceInput):
    pass


class EvidenceDocumentInput(EvidenceInput):
    solver_result: SolverResult
    narrative: str | None = None


class _TaskHeader(Contract):
    task_id: UUID
    job_id: UUID
    kb_version: Identifier
    trace_id: UUID


class AgentTask(_TaskHeader):
    agent_role: AgentRole
    input: dict[str, JsonValue]


class ExtractionInput(Contract):
    requirements: Annotated[list[Requirement], Field(max_length=200)]

    @model_validator(mode="after")
    def validate_requirement_ids(self) -> ExtractionInput:
        if len({item.requirement_id for item in self.requirements}) != len(self.requirements):
            raise ValueError("requirement IDs must be unique")
        return self


class LegalClause(Contract):
    text: Text
    source: SourceReference
    requires_review: bool


class LegalInput(Contract):
    regime: Literal["state", "own_funds", "commercial"]
    regime_source: SourceReference
    clauses: Annotated[list[LegalClause], Field(max_length=200)]


class ResourcePosition(Contract):
    position_id: Identifier
    required_quantity: PositiveQuantity
    available_quantity: Quantity
    source: SourceReference


class EstimatePosition(Contract):
    position_id: Identifier
    quantity: PositiveQuantity
    unit_cost: Quantity
    source: SourceReference


class SupplyOffer(Contract):
    supplier: Supplier
    available_quantity: Quantity
    delivery_at: UtcDatetime
    source: SourceReference


class SupplyPosition(Contract):
    position_id: Identifier
    required_quantity: PositiveQuantity
    delivery_deadline: UtcDatetime
    source: SourceReference
    offers: Annotated[list[SupplyOffer], Field(max_length=100)]


class ResourceInput(Contract):
    positions: Annotated[list[ResourcePosition], Field(min_length=1, max_length=200)]

    @model_validator(mode="after")
    def validate_position_ids(self) -> ResourceInput:
        _check_positions(self.positions)
        return self


class EstimateInput(Contract):
    currency: Currency
    offer_price: PositiveQuantity
    margin_threshold_percent: Margin
    threshold_source: SourceReference
    positions: Annotated[list[EstimatePosition], Field(min_length=1, max_length=200)]

    @model_validator(mode="after")
    def validate_position_ids(self) -> EstimateInput:
        _check_positions(self.positions)
        return self


class SupplyInput(Contract):
    positions: Annotated[list[SupplyPosition], Field(min_length=1, max_length=200)]

    @model_validator(mode="after")
    def validate_position_ids(self) -> SupplyInput:
        _check_positions(self.positions)
        return self


def _check_positions(
    positions: list[ResourcePosition] | list[EstimatePosition] | list[SupplyPosition],
) -> None:
    if len({item.position_id for item in positions}) != len(positions):
        raise ValueError("position IDs must be unique")


class DocumentInput(Contract):
    solver_result: SolverResult
    approval: HumanDecision | None = None
    narrative: str | None = None

    @model_validator(mode="after")
    def validate_handoff(self) -> DocumentInput:
        if self.approval is None and not self.narrative:
            raise ValueError("a document task requires an approval or a verified narrative")
        return self


class RiskAgentTask(_TaskHeader):
    agent_role: Literal["risk"]
    input: RiskInput | EvidenceRiskInput


class ExtractionAgentTask(_TaskHeader):
    agent_role: Literal["extraction"]
    input: ExtractionInput | EvidenceExtractionInput


class LegalAgentTask(_TaskHeader):
    agent_role: Literal["legal"]
    input: LegalInput | EvidenceLegalInput


class ResourceAgentTask(_TaskHeader):
    agent_role: Literal["resource"]
    input: ResourceInput


class EstimateAgentTask(_TaskHeader):
    agent_role: Literal["estimate"]
    input: EstimateInput


class SupplyAgentTask(_TaskHeader):
    agent_role: Literal["supply"]
    input: SupplyInput | EvidenceSupplyInput


class DocumentAgentTask(_TaskHeader):
    agent_role: Literal["document"]
    input: DocumentInput | EvidenceDocumentInput


type TypedAgentTask = Annotated[
    RiskAgentTask
    | ExtractionAgentTask
    | LegalAgentTask
    | ResourceAgentTask
    | EstimateAgentTask
    | SupplyAgentTask
    | DocumentAgentTask,
    Field(discriminator="agent_role"),
]


class ModelCall(Contract):
    trace_id: UUID
    model_version: Identifier
    prompt_version: Identifier


class AgentResult(Contract):
    task_id: UUID
    job_id: UUID
    agent_role: AgentRole
    status: AgentStatus
    result: dict[str, JsonValue]
    evidence: list[dict[str, JsonValue]]
    model_calls: list[ModelCall]
    trace_id: UUID


AGENT_COMPLETED_TOPIC = "tender.agent.completed"


class AgentCompleted(Contract):
    event_id: UUID
    version: Literal[1]
    event_type: Literal["tender.agent.completed"]
    job_id: UUID
    occurred_at: UtcDatetime
    payload: AgentResult
