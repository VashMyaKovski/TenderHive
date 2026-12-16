import asyncio
import json
from hashlib import sha256
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
from a2a.helpers.proto_helpers import get_data_parts
from a2a.types.a2a_pb2 import Task, TaskState
from docx import Document
from pypdf import PdfReader

from contracts.agent_task import AgentResult, AgentRole, EvidenceItem, LegalAgentTask
from contracts.models import Artifact
from tender_agents.demo import send
from tender_agents.infrastructure.artifacts import MIME_TYPES
from tender_agents.infrastructure.gateway import ModelGateway
from tender_agents.workflow.roles import analyze
from tests.test_a2a import ORIGIN, TEST_ARTIFACT_TOKEN, MemoryLedger, agent

_SOURCE = {"url": "https://example.invalid/tenders/9", "locator": "Schedule A, row 2"}


async def test_structured_sources_are_remapped_and_low_confidence_has_specific_question() -> None:
    payload = build_task(
        "legal",
        {
            "evidence": [
                {"source_id": 10, "text": "Payment clause", "category": "tender", "page": 3},
                {"source_id": 20, "text": "Approved rule", "category": "legal"},
            ]
        },
    )
    task = LegalAgentTask.model_validate(payload)

    def response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "job_id": str(task.job_id),
                "trace_id": str(task.trace_id),
                "prompt_version": "v1",
                "model_version": "fixture/model",
                "confidence": 0.9,
                "masked": True,
                "cached": False,
                "answer": {
                    "kind": "legal_review",
                    "confidence": 0.9,
                    "summary": "Check payment",
                    "items": [
                        {"source_id": 1, "confidence": 0.4, "text": "Условие оплаты неоднозначно."}
                    ],
                },
            },
        )

    async with httpx.AsyncClient(
        base_url="http://gateway", transport=httpx.MockTransport(response)
    ) as client:
        result = await analyze(task, ModelGateway(client, 5))
    assert result.status == "NEEDS_REVIEW"
    items = result.result["items"]
    assert isinstance(items, list) and isinstance(items[0], dict)
    assert items[0]["source_id"] == 10
    questions = result.result["questions"]
    assert isinstance(questions, list) and isinstance(questions[0], dict)
    question = questions[0]
    assert question["audience"] == "LAWYER" and question["source_ids"] == [10]
    assert "Условие оплаты" in str(question["question"])
    source = result.evidence[0]["source"]
    assert isinstance(source, dict) and source["text"] == "Payment clause"


async def test_question_sources_are_remapped_separately_from_findings() -> None:
    job_id, trace_id = uuid4(), uuid4()
    evidence = [EvidenceItem(source_id=30, text="A clause", category="tender")]

    def response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "job_id": str(job_id),
                "trace_id": str(trace_id),
                "prompt_version": "v1",
                "model_version": "fixture/model",
                "confidence": 0.5,
                "masked": True,
                "cached": False,
                "answer": {
                    "kind": "legal_review",
                    "confidence": 0.5,
                    "questions": [
                        {
                            "audience": "LAWYER",
                            "question": "Какой срок оплаты?",
                            "reason": "Срок отсутствует.",
                            "source_ids": [1],
                        }
                    ],
                },
            },
        )

    async with httpx.AsyncClient(
        base_url="http://gateway", transport=httpx.MockTransport(response)
    ) as client:
        result = await ModelGateway(client, 5).invoke_structured(
            "legal_review", job_id, trace_id, "v1", evidence
        )
    assert result.answer.questions[0].source_ids == [30]


def _gateway_unexpected(_: httpx.Request) -> httpx.Response:
    pytest.fail("deterministic agent roles must not contact the model gateway")


def build_task(role: AgentRole, data: dict[str, object]) -> dict[str, object]:
    return {
        "task_id": str(uuid4()),
        "job_id": str(uuid4()),
        "trace_id": str(uuid4()),
        "agent_role": role,
        "kb_version": "kb-demo-v1",
        "input": data,
    }


def get_result(response: Task) -> AgentResult:
    if response.status.state == TaskState.TASK_STATE_FAILED:
        return AgentResult.model_validate(get_data_parts(response.status.message.parts)[0])
    assert response.status.state == TaskState.TASK_STATE_COMPLETED
    return AgentResult.model_validate(get_data_parts(response.artifacts[0].parts)[0])


def requirement() -> dict[str, object]:
    return {
        "requirement_id": str(uuid4()),
        "text": "Deliver 8 replacement valves",
        "kind": "resource",
        "mandatory": True,
        "value": 8,
        "unit": "valves",
        "source": {
            "file_id": str(uuid4()),
            "page": 2,
            "block_id": str(uuid4()),
            "bbox": [1, 2, 3, 4],
        },
        "confidence": 0.93,
        "needs_review": False,
        "template_set_version": "normalized-v1",
    }


@pytest.mark.parametrize(
    ("role", "data", "field", "status"),
    [
        ("extraction", {"requirements": [requirement()]}, "requirements", "DONE"),
        (
            "legal",
            {
                "regime": "own_funds",
                "regime_source": _SOURCE,
                "clauses": [
                    {"text": "Unclear payment terms", "source": _SOURCE, "requires_review": True}
                ],
            },
            "clauses",
            "NEEDS_REVIEW",
        ),
        (
            "resource",
            {
                "positions": [
                    {
                        "position_id": "valve",
                        "required_quantity": "8",
                        "available_quantity": "5",
                        "source": _SOURCE,
                    }
                ]
            },
            "resources",
            "NEEDS_REVIEW",
        ),
        (
            "estimate",
            {
                "currency": "BYN",
                "offer_price": "100",
                "margin_threshold_percent": "20",
                "threshold_source": _SOURCE,
                "positions": [
                    {"position_id": "valve", "quantity": "8", "unit_cost": "10", "source": _SOURCE}
                ],
            },
            "estimate",
            "DONE",
        ),
        (
            "supply",
            {
                "positions": [
                    {
                        "position_id": "valve",
                        "required_quantity": "8",
                        "delivery_deadline": "2026-12-01T00:00:00Z",
                        "source": _SOURCE,
                        "offers": [
                            {
                                "supplier": "Sample Vendor",
                                "available_quantity": "8",
                                "delivery_at": "2026-12-02T00:00:00Z",
                                "source": _SOURCE,
                            }
                        ],
                    }
                ]
            },
            "positions",
            "NEEDS_REVIEW",
        ),
    ],
)
async def test_role_evidence_and_shared_task_replay(
    role: AgentRole, data: dict[str, object], field: str, status: str
) -> None:
    payload = build_task(role, data)
    ledger = MemoryLedger()
    async with agent(_gateway_unexpected, ledger) as client:
        first, replay = await asyncio.gather(
            send(client, ORIGIN, payload),
            send(client, ORIGIN, {**payload, "trace_id": str(uuid4())}),
        )
        conflicting = await send(client, ORIGIN, {**payload, "kb_version": "other-kb"})
    result = get_result(first)
    assert result == get_result(replay)
    assert result.status == status
    assert result.evidence and result.model_calls == [] and result.result[field]
    assert len(ledger.completions) == 1 and ledger.completions[0].payload == result
    assert get_result(conflicting).result == {"code": "task_id_conflict", "retryable": False}
    value = result.result[field]
    if role == "extraction":
        assert value == data["requirements"]
    if role == "resource":
        assert isinstance(value, list) and isinstance(value[0], dict)
        assert value[0]["shortage"] == "3"
    if role == "estimate":
        assert isinstance(value, dict) and value["margin_percent"] == "20.0000"
    if role == "supply":
        assert isinstance(value, list) and isinstance(value[0], dict)
        assert value[0]["covered"] is False


def document_task() -> dict[str, object]:
    task = build_task("document", {})
    requirement_data = requirement()
    task["input"] = {
        "solver_result": {
            "job_id": task["job_id"],
            "kb_version": task["kb_version"],
            "status": "READY",
            "requirements": [requirement_data],
            "compliance": [
                {
                    "requirement_id": requirement_data["requirement_id"],
                    "status": "MET",
                    "fact_ref": None,
                    "rule_id": "check-coverage",
                    "reason": "Stock verified",
                }
            ],
            "resources": [],
            "estimate": {
                "positions": [
                    {"position_id": "=2+2", "quantity": "8", "unit_cost": "4", "cost": "32"}
                ],
                "total_cost": "32",
                "offer_price": "40",
                "margin_percent": "20",
                "threshold": "10",
                "threshold_source": _SOURCE,
            },
            "risks": [
                {
                    "risk_id": str(uuid4()),
                    "category": "Delivery",
                    "level": "medium",
                    "basis": "Short lead time",
                    "mitigation": "Reserve a second vehicle",
                    "source_ref": _SOURCE,
                }
            ],
            "recommendation": {"value": "PARTICIPATE", "conditions": []},
            "plan": {"steps": ["Confirm stock"], "deadlines": [], "owners": []},
            "explanation": {
                "steps": [],
                "rule_trace": ["lead-time-check"],
                "source_refs": [_SOURCE],
            },
            "artifacts": [],
            "stop_reasons": [],
        },
        "approval": {
            "decision_id": str(uuid4()),
            "job_id": task["job_id"],
            "reason_code": "FINAL_APPROVAL",
            "role": "TENDER_SPECIALIST",
            "question": "Approve the proposal?",
            "deadline": "2026-11-30T18:00:00Z",
            "timeout": False,
            "decision": "APPROVED",
            "comment": "",
            "decided_at": "2026-11-30T17:00:00Z",
        },
    }
    return task


async def test_document_requires_trusted_final_approval_and_renders_valid_files() -> None:
    payload = document_task()
    ledger = MemoryLedger()
    async with agent(_gateway_unexpected, ledger) as client:
        unauthenticated = get_result(await send(client, ORIGIN, payload))
        assert unauthenticated.result["code"] == "document_unauthorized"
        assert ledger.completions == []
        client.headers["Authorization"] = f"Bearer {TEST_ARTIFACT_TOKEN}"

        invalid_payload = {**payload, "task_id": str(uuid4())}
        data = payload["input"]
        assert isinstance(data, dict)
        invalid_payload["input"] = {
            **data,
            "approval": {**data["approval"], "decision": "REJECTED"},
        }
        rejected = get_result(await send(client, ORIGIN, invalid_payload))
        assert rejected.result["code"] == "approval_required"

        completed = get_result(await send(client, ORIGIN, payload))
        duplicate = get_result(await send(client, ORIGIN, payload))
        assert completed == duplicate and completed.status == "DONE"
        assert len(ledger.completions) == 2
        assert ledger.completions[1].payload == completed

        references = completed.result["artifacts"]
        assert isinstance(references, list) and len(references) == 3
        expected_mime = {
            "DOCX": MIME_TYPES["docx"],
            "PDF": MIME_TYPES["pdf"],
            "XLSX": MIME_TYPES["xlsx"],
        }
        for reference in references:
            artifact = Artifact.model_validate(reference)
            response = await client.get(ORIGIN + artifact.file_path)
            assert response.status_code == 200
            assert response.headers["Content-Type"] == expected_mime[artifact.kind]
            assert sha256(response.content).hexdigest() == artifact.checksum
            assert artifact.kb_version == payload["kb_version"]
            if artifact.kind == "DOCX":
                doc = Document(BytesIO(response.content))
                assert doc.tables[0].rows[1].cells[0].text == "Deliver 8 replacement valves"
            elif artifact.kind == "PDF":
                report = PdfReader(BytesIO(response.content))
                assert "Short lead time" in report.pages[0].extract_text()
            else:
                with ZipFile(BytesIO(response.content)) as workbook:
                    assert b"=2+2" in workbook.read("xl/sharedStrings.xml")
                    sheet = workbook.read("xl/worksheets/sheet1.xml")
                    assert b"<f>" not in sheet
                    assert b"<v>32</v>" in sheet
        client.headers.clear()
        blocked = await client.get(ORIGIN + Artifact.model_validate(references[0]).file_path)
        assert blocked.status_code == 401


async def test_document_with_summary_renders_one_page_and_keeps_full_pdf() -> None:
    payload = document_task()

    def summary_response(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["task"] == "offer_summary"
        assert body["prompt_version"] == "v5"
        assert len(body["context"]) == 4
        return httpx.Response(
            200,
            json={
                "job_id": body["job_id"],
                "trace_id": body["trace_id"],
                "prompt_version": "v5",
                "model_version": "fixture/summary",
                "confidence": 0.9,
                "masked": True,
                "cached": False,
                "answer": {
                    "kind": "offer_summary",
                    "summary": "Краткое резюме предложения для человека.\n\n"
                    "Цена и маржа подтверждены проверенным расчётом.",
                    "conditions": ["Уточнить количество"],
                    "next_steps": ["Проверить полный отчёт"],
                    "confidence": 0.9,
                },
            },
        )

    async with agent(summary_response, MemoryLedger(), summary_prompt_version="v5") as client:
        client.headers["Authorization"] = f"Bearer {TEST_ARTIFACT_TOKEN}"
        completed = get_result(await send(client, ORIGIN, payload))

        references = completed.result["artifacts"]
        assert isinstance(references, list) and len(references) == 4
        artifacts = [Artifact.model_validate(item) for item in references]
        summary = next(item for item in artifacts if item.version == "summary-v1")
        full = next(
            item for item in artifacts if item.kind == "PDF" and item.version != "summary-v1"
        )
        assert summary.kind == "PDF"
        response = await client.get(ORIGIN + summary.file_path)
        full_response = await client.get(ORIGIN + full.file_path)
        assert response.status_code == 200 and full_response.status_code == 200
        report = PdfReader(BytesIO(response.content))
        full_report = PdfReader(BytesIO(full_response.content))
        assert len(report.pages) == 1
        assert report.metadata is not None and full_report.metadata is not None
        assert report.metadata.title == "Краткое резюме предложения"
        assert full_report.metadata.title == "Tender risk report"
        assert response.content != full_response.content
        assert completed.model_calls[-1].prompt_version == "v5"
        assert completed.model_calls[-1].model_version == "fixture/summary"


async def test_document_question_preserves_explanation_and_produces_no_files() -> None:
    payload = document_task()
    original = payload["input"]
    assert isinstance(original, dict)
    payload["input"] = {
        "solver_result": original["solver_result"],
        "evidence": [
            {"source_id": 8, "text": "Проверенный расчёт: 32 BYN.", "category": "normalization"}
        ],
    }

    def response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "job_id": str(payload["job_id"]),
                "trace_id": str(payload["trace_id"]),
                "prompt_version": "v1",
                "model_version": "fixture/model",
                "confidence": 0.5,
                "masked": True,
                "cached": False,
                "answer": {
                    "kind": "report_narrative",
                    "confidence": 0.5,
                    "summary": "Нужно уточнение",
                    "questions": [
                        {
                            "audience": "SPECIALIST",
                            "question": "Уточните состав затрат.",
                            "reason": "Неясно, включена ли доставка.",
                            "source_ids": [1],
                        }
                    ],
                },
            },
        )

    async with agent(response, MemoryLedger()) as client:
        client.headers["Authorization"] = f"Bearer {TEST_ARTIFACT_TOKEN}"
        result = get_result(await send(client, ORIGIN, payload))
    assert result.status == "NEEDS_REVIEW"
    assert "artifacts" not in result.result
    questions = result.result["questions"]
    assert isinstance(questions, list) and isinstance(questions[0], dict)
    assert questions[0]["reason"] == "Неясно, включена ли доставка."


@pytest.mark.parametrize("preliminary", [False, True])
async def test_mvp_document_renders_pdf_and_xlsx_without_final_approval(preliminary: bool) -> None:
    payload = document_task()
    original = payload["input"]
    assert isinstance(original, dict)
    original["solver_result"]["preliminary"] = preliminary
    payload["input"] = {
        "solver_result": original["solver_result"],
        "evidence": [
            {"source_id": 5, "text": "Затраты 32 BYN, цена 40 BYN.", "category": "normalization"}
        ],
    }
    narrative = "Проверенные затраты составляют 32 BYN, цена предложения 40 BYN."

    def response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "job_id": str(payload["job_id"]),
                "trace_id": str(payload["trace_id"]),
                "prompt_version": "v1",
                "model_version": "fixture/model",
                "confidence": 0.95,
                "masked": True,
                "cached": False,
                "answer": {"kind": "report_narrative", "confidence": 0.95, "narrative": narrative},
            },
        )

    async with agent(response, MemoryLedger()) as client:
        client.headers["Authorization"] = f"Bearer {TEST_ARTIFACT_TOKEN}"
        result = get_result(await send(client, ORIGIN, payload))
        assert result.status == "DONE" and result.result["narrative"] == narrative
        references = result.result["artifacts"]
        assert isinstance(references, list)
        artifacts = [Artifact.model_validate(item) for item in references]
        assert {item.kind for item in artifacts} == {"PDF", "XLSX"}
        for artifact in artifacts:
            downloaded = await client.get(ORIGIN + artifact.file_path)
            assert sha256(downloaded.content).hexdigest() == artifact.checksum
            if artifact.kind == "PDF":
                text = PdfReader(BytesIO(downloaded.content)).pages[0].extract_text()
                assert "32 BYN" in text
                assert ("PRELIMINARY:" in text) is preliminary
            else:
                with ZipFile(BytesIO(downloaded.content)) as workbook:
                    assert ("Статус" in workbook.read("xl/workbook.xml").decode()) is preliminary
