from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

type Task = Literal[
    "risk_assessment",
    "document_draft",
    "embeddings",
    "vision",
    "requirement_extraction",
    "legal_review",
    "supply_matching",
    "risk_review",
    "report_narrative",
    "question_answer",
    "offer_summary",
]
type Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,199}$")
]
type Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12_000)
]
type Percent = Annotated[Decimal, Field(ge=0, le=100, max_digits=10, decimal_places=6)]
type Confidence = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False, strict=True)]
type Category = Literal["personal", "organization", "banking", "registration", "commercial"]
type ProviderReason = Literal["timeout", "auth", "rate_limit", "schema_mismatch", "unavailable"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class PublicText(Contract):
    type: Literal["public_text"]
    text: Text


class SyntheticText(Contract):
    type: Literal["synthetic_text"]
    text: Text


class SensitiveText(Contract):
    type: Literal["sensitive_text"]
    category: Category
    text: Text


class EvidenceText(Contract):
    """Structured evidence where quantities, prices and dates must survive masking."""

    type: Literal["evidence_text"]
    text: Text


class PublicImage(Contract):
    type: Literal["public_image"]
    data: Annotated[str, Field(min_length=1, max_length=2_800_000)]


class Penalty(Contract):
    type: Literal["penalty"]
    daily_percent: Percent


class Knowledge(Contract):
    type: Literal["knowledge"]
    rules_version: Identifier
    penalty_daily_threshold_percent: Percent


type ContextItem = Annotated[
    PublicText | SyntheticText | SensitiveText | EvidenceText | PublicImage | Penalty | Knowledge,
    Field(discriminator="type"),
]


class InferenceRequest(Contract):
    job_id: UUID
    task: Task
    context: Annotated[list[ContextItem], Field(min_length=1, max_length=24)]
    prompt_version: Identifier
    mask: Literal[True]

    @model_validator(mode="after")
    def validate_context_size(self) -> Self:
        if (
            self.task in {"risk_assessment", "document_draft", "embeddings", "vision"}
            and len(self.context) > 12
        ):
            raise ValueError("legacy tasks accept at most 12 context fragments")
        return self


class InvokeRequest(InferenceRequest):
    trace_id: UUID


class ModelRisk(Contract):
    summary: Text
    risk_level: Literal["low", "medium", "high"]
    penalty_daily_percent: Percent | None
    confidence: Confidence
    sources: Annotated[
        list[Annotated[int, Field(ge=1, strict=True)]], Field(min_length=1, max_length=12)
    ]


class ModelText(Contract):
    text: Text
    confidence: Confidence


type EmbeddingVector = Annotated[
    list[Annotated[float, Field(allow_inf_nan=False, strict=True)]],
    Field(min_length=1, max_length=8192),
]


class ModelEmbeddings(Contract):
    vectors: Annotated[list[EmbeddingVector], Field(min_length=1, max_length=12)]


class RiskAnswer(Contract):
    kind: Literal["risk_assessment"] = "risk_assessment"
    hypothesis: ModelRisk
    source_ids: list[int]
    rules_version: Identifier
    rule_id: Literal["R-RISK-04"] = "R-RISK-04"
    penalty_daily_percent: Percent
    penalty_daily_threshold_percent: Percent
    threshold_exceeded: bool
    conflict: bool
    human_reason: Literal["penalty_above_threshold", "unclear_requirements"] | None


class TextAnswer(Contract):
    kind: Literal["document_draft", "vision"]
    text: Text
    human_reason: Literal["unclear_requirements"] | None


class EmbeddingAnswer(ModelEmbeddings):
    kind: Literal["embeddings"] = "embeddings"
    source_ids: list[int]


class StructuredItem(Contract):
    """One extracted requirement, legal finding, supply match or risk finding."""

    source_id: Annotated[int, Field(ge=1, strict=True)]
    confidence: Confidence
    text: Annotated[str, StringConstraints(max_length=12000)] = ""
    kind: Annotated[str, StringConstraints(max_length=40)] | None = None
    value: Annotated[str, StringConstraints(max_length=200)] | None = None
    unit: Annotated[str, StringConstraints(max_length=50)] | None = None
    mandatory: bool = False
    assessment: Annotated[str, StringConstraints(max_length=4000)] = ""
    rule_ref: Annotated[str, StringConstraints(max_length=200)] | None = None
    severity: Literal["mandatory_breach", "recommendation", "unclear"] | None = None
    position_id: Annotated[str, StringConstraints(max_length=100)] | None = None
    matches: bool | None = None
    reason: Annotated[str, StringConstraints(max_length=2000)] = ""
    level: Annotated[str, StringConstraints(max_length=40)] | None = None
    category: Annotated[str, StringConstraints(max_length=100)] | None = None
    mitigation: Annotated[str, StringConstraints(max_length=2000)] | None = None


class QuestionAnswer(Contract):
    audience: Literal["SPECIALIST", "LAWYER"]
    question: Text
    reason: Text
    source_ids: list[Annotated[int, Field(ge=1, strict=True)]] = Field(default_factory=list)


class StructuredAnswer(Contract):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    kind: Literal[
        "requirement_extraction",
        "legal_review",
        "supply_matching",
        "risk_review",
        "report_narrative",
    ]
    confidence: Confidence
    items: Annotated[list[StructuredItem], Field(max_length=300)] = Field(default_factory=list)
    questions: Annotated[list[QuestionAnswer], Field(max_length=50)] = Field(default_factory=list)
    summary: Annotated[str, StringConstraints(max_length=12000)] = ""
    verdict: Literal["PARTICIPATE", "PARTICIPATE_WITH_CONDITIONS", "NOT_PARTICIPATE"] | None = None
    conditions: list[Annotated[str, StringConstraints(max_length=200)]] = Field(
        default_factory=list
    )
    narrative: Annotated[str, StringConstraints(max_length=12000)] | None = None


class QuestionAnswerSuggestion(Contract):
    """A draft answer grounded in numbered evidence; never a final decision."""

    kind: Literal["question_answer"] = "question_answer"
    answer: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12_000)] = ""
    confidence: Confidence
    source_ids: Annotated[list[Annotated[int, Field(ge=1, strict=True)]], Field(max_length=24)] = (
        Field(default_factory=list)
    )
    missing: Annotated[
        list[
            Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
        ],
        Field(max_length=10),
    ] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_answer(self) -> Self:
        if not self.answer and not self.missing:
            raise ValueError("an answer or missing data is required")
        return self


class OfferSummary(Contract):
    """A one-page human-readable summary generated from bounded verified facts."""

    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    kind: Literal["offer_summary"] = "offer_summary"
    summary: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6_000)
    ]
    conditions: Annotated[
        list[Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]],
        Field(max_length=8),
    ] = Field(default_factory=list)
    next_steps: Annotated[
        list[Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]],
        Field(max_length=8),
    ] = Field(default_factory=list)
    confidence: Confidence


class InferenceResponse(Contract):
    job_id: UUID
    answer: Annotated[
        RiskAnswer
        | TextAnswer
        | EmbeddingAnswer
        | StructuredAnswer
        | QuestionAnswerSuggestion
        | OfferSummary,
        Field(discriminator="kind"),
    ]
    confidence: Confidence
    model_version: Identifier
    prompt_version: Identifier
    masked: Literal[True] = True
    trace_id: UUID


class InvokeResponse(InferenceResponse):
    cached: bool


class UnavailableResponse(Contract):
    job_id: UUID
    status: Literal["UNAVAILABLE"] = "UNAVAILABLE"
    reason: ProviderReason
    trace_id: UUID
