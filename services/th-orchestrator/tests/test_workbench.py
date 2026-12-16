from base64 import b64encode
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from json import loads
from threading import Event
from typing import cast
from uuid import UUID, uuid4, uuid5

import httpx
from fastapi.testclient import TestClient
from pydantic import JsonValue, SecretStr, ValidationError
from pytest import MonkeyPatch, raises

from contracts.agent_task import AgentResult, AgentRole
from contracts.models import HumanDecision, Job, SolverResult
from tender_orchestrator import workbench
from tender_orchestrator.demo_flow import _pdf
from tender_orchestrator.workbench_components import mvp_flow, question_suggestions, workbench_flow
from tender_orchestrator.workbench_components.question_suggestions import (
    Suggestion,
    SuggestionUnavailable,
)
from tender_orchestrator.workbench_components.workbench_flow import Run, WorkbenchSettings
from tender_orchestrator.workbench_components.workbench_inputs import (
    DecisionInput,
    RunInput,
    has_readable_text,
    load_csv_uploads,
    load_uploads,
    normalization_record,
)
from tender_orchestrator.workflow.models import JobView, ReviewCard, SupplyConfirmation


def _incoming(name: str, data: bytes) -> dict[str, object]:
    return {
        "title": "Тестовая заявка",
        "context": "Предложение действительно в течение указанного срока.",
        "facts": {
            "quantity": "10",
            "offer_validity_workdays": 65,
            "unit_cost": "4.50",
            "offer_price": "180",
            "available_quantity": "12",
        },
        "documents": [
            {"name": name, "content_type": "", "content_base64": b64encode(data).decode("ascii")}
        ],
    }


def _settings() -> WorkbenchSettings:
    return WorkbenchSettings.model_validate(
        {
            "smtp_host": "mail-sandbox",
            "smtp_port": 3025,
            "recipient": "demo@example.test",
            "mail_url": "http://th-integrations:8000",
            "mail_token": "mail-token",
            "kb_url": "http://th-kb:8000",
            "kb_version": "kb-demo-v1",
            "solver_url": "http://th-solver:8000",
            "agents_url": "http://th-agents:8000",
            "artifact_token": "artifact-token",
            "orchestrator_url": "http://th-orchestrator:8000",
            "service_token": "service-token",
            "reviewer_tokens": {},
            "timeout_seconds": 15,
            "web_url": "http://th-workbench:8000",
            "web_port": 8000,
            "web_max_runs": 3,
            "web_model_gw_url": "http://th-modelgw:8000",
            "web_model_gw_timeout_seconds": 15,
            "web_allow_test_question_skip": False,
            "web_margin_threshold_percent": "10",
            "web_penalty_threshold_percent": "0.1",
            "web_profile_ref": "demo-profile",
        }
    )


def test_pdf_bytes_and_document_reference_are_preserved() -> None:
    data = _pdf()
    inputs = RunInput.model_validate(_incoming("Тендер.pdf", data))
    run_id = uuid4()
    [upload] = load_uploads(run_id, inputs, "http://th-workbench:8000")
    assert upload.document.checksum == sha256(data).hexdigest()
    assert upload.document.storage_path.endswith(
        f"/api/workbench/runs/{run_id}/documents/{upload.document.file_id}"
    )
    assert upload.data == data
    assert has_readable_text(upload)


def test_upload_rejects_unknown_content_and_absent_risk_context() -> None:
    inputs = RunInput.model_validate(_incoming("../tender.txt", b"Some text"))
    with raises(ValueError, match="Имя файла"):
        load_uploads(uuid4(), inputs, "http://th-workbench:8000")
    inputs = RunInput.model_validate(_incoming("tender.pdf", b"Fake PDF"))
    with raises(ValueError, match="неверный заголовок"):
        load_uploads(uuid4(), inputs, "http://th-workbench:8000")
    missing = _incoming("tender.txt", b"Some text")
    del missing["context"]
    with raises(ValidationError, match="вместе"):
        RunInput.model_validate(missing)


def test_local_api_keeps_documents_and_blocks_cross_site_writes(monkeypatch: MonkeyPatch) -> None:
    async def record(_: WorkbenchSettings, run: Run, _decision: object) -> None:
        run.message("extraction", "orchestrator", "DONE", "Вход проверен", None)

    monkeypatch.setattr(workbench, "work_run", record)
    data = b"Published tender terms are available."
    with TestClient(workbench.create_app(_settings()), base_url="http://localhost:8787") as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/healthz", headers={"Host": "external.example"}).status_code == 400
        incoming = _incoming("source.txt", data)
        assert (
            client.post(
                "/api/workbench/runs",
                json=incoming,
                headers={"Origin": "https://external.example"},
            ).status_code
            == 403
        )
        assert client.post("/api/workbench/runs", content="ignored").status_code == 415
        created = client.post(
            "/api/workbench/runs", json=incoming, headers={"Origin": "http://localhost:8787"}
        )
        assert created.status_code == 202
        run_id = created.json()["id"]
        file_id = uuid5(UUID(run_id), "attachment:0")
        assert created.json()["documents"] == [
            {"file_id": str(file_id), "name": "source.txt", "size": len(data)}
        ]
        assert created.headers["cache-control"] == "no-store"
        assert "service-token" not in created.text
        download = client.get(f"/api/workbench/runs/{run_id}/documents/{file_id}")
        assert download.content == data
        assert download.headers["content-disposition"].startswith("attachment;")
        assert client.get(f"/api/workbench/runs/{run_id}/artifacts/offer.docx").status_code == 404
        assert (
            client.post(
                f"/api/workbench/runs/{run_id}/decision", json={"decision": "APPROVED"}
            ).status_code
            == 409
        )


def test_internal_mode_requires_workbench_token() -> None:
    token = "workbench-test-token-" * 3
    settings = _settings().model_copy(update={"web_service_token": SecretStr(token)})
    with TestClient(workbench.create_app(settings), base_url="http://th-workbench:8000") as client:
        path = f"/api/workbench/runs/{uuid4()}"
        assert client.get("/healthz").status_code == 200
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"X-Workbench-Token": "incorrect"}).status_code == 401
        assert client.get(path, headers={"X-Workbench-Token": token}).status_code == 404


def _shortage_input() -> RunInput:
    data = RunInput.model_validate(_incoming("source.txt", b"Published tender terms."))
    assert data.facts is not None
    return data.model_copy(
        update={
            "facts": data.facts.model_copy(
                update={"available_quantity": Decimal(6), "delivery_deadline": date(2026, 12, 10)}
            )
        }
    )


def _run(inputs: RunInput) -> Run:
    run_id = uuid4()
    origin = "http://th-workbench:8000"
    return workbench_flow.new_run(
        run_id,
        inputs,
        load_uploads(run_id, inputs, origin),
        normalization_record(run_id, inputs, origin),
    )


def _view(run: Run) -> JobView:
    return JobView(
        job=Job(
            job_id=run.id,
            idempotency_key=str(run.id),
            source="web",
            created_at=datetime.now(UTC),
            status="PROCESSING",
            kb_version="kb-demo-v1",
            lot_ids=["uploaded-lot"],
            documents=[item.document for item in run.uploads],
            profile_ref="demo-profile",
            trace_id=uuid4(),
        ),
        phase="ready_for_next_stage",
        risk_attempts=0,
        risk_result=None,
        failure=None,
        cards=[],
        stage="solve",
        execution_id=uuid4(),
    )


async def test_mvp_stops_dependencies_and_keeps_independent_legal(monkeypatch: MonkeyPatch) -> None:
    run = _run(_shortage_input())
    run.view = _view(run)
    calls: list[str] = []

    async def legal(*args: object) -> list[object]:
        return []

    async def ask(
        http: httpx.AsyncClient,
        settings: WorkbenchSettings,
        view: JobView,
        role: AgentRole,
        payload: dict[str, object],
    ) -> AgentResult:
        calls.append(role)
        return AgentResult(
            task_id=uuid4(),
            job_id=run.id,
            agent_role=role,
            status="NEEDS_REVIEW" if role == "extraction" else "DONE",
            result={
                "questions": [
                    {
                        "audience": "SPECIALIST",
                        "question": "Уточните количество кондиционеров.",
                        "reason": "Количество расходится в двух документах.",
                        "source_ids": [1.0],
                    }
                ]
            }
            if role == "extraction"
            else {},
            evidence=[{"source_id": 1.0, "source": {"text": "Conflicting quantity", "page": 3}}],
            model_calls=[],
            trace_id=uuid4(),
        )

    monkeypatch.setattr(mvp_flow, "agent", ask)
    monkeypatch.setattr(mvp_flow, "_legal_evidence", legal)
    async with httpx.AsyncClient() as http:
        await mvp_flow.run_mvp(http, _settings(), run)
        await mvp_flow.run_mvp(http, _settings(), run)
    assert calls == ["extraction", "legal"]
    assert len(run.questions) == 1
    assert run.questions[0]["sources"] == [1]
    assert run.questions[0]["evidence"]
    assert run.snapshot()["phase"] == "awaiting_answers"
    assert run.snapshot()["status"] == "WAITING_HUMAN"
    assert run.report is None and not run.artifacts


async def test_mvp_answer_is_evidence_and_completed_role_is_cached(
    monkeypatch: MonkeyPatch,
) -> None:
    run = _run(_shortage_input())
    view = _view(run)
    run.questions.append(
        {
            "question_id": str(uuid4()),
            "role": "extraction",
            "status": "ANSWERED",
            "question": "Сколько единиц?",
            "answer": "Две единицы.",
        }
    )
    inputs: list[dict[str, object]] = []

    async def ask(
        http: httpx.AsyncClient,
        settings: WorkbenchSettings,
        view: JobView,
        role: AgentRole,
        payload: dict[str, object],
    ) -> AgentResult:
        inputs.append(payload)
        return AgentResult(
            task_id=uuid4(),
            job_id=run.id,
            agent_role=role,
            status="DONE",
            result={},
            evidence=[],
            model_calls=[],
            trace_id=uuid4(),
        )

    monkeypatch.setattr(mvp_flow, "agent", ask)
    async with httpx.AsyncClient() as http:
        for _ in range(2):
            await mvp_flow._call(
                http,
                _settings(),
                run,
                view,
                "extraction",
                {
                    "evidence": [{"source_id": 7, "text": "Tender", "category": "tender"}],
                },
            )
    assert len(inputs) == 1
    evidence = inputs[0]["evidence"]
    assert isinstance(evidence, list)
    assert evidence[-1]["source_id"] == 8
    assert "Две единицы" in evidence[-1]["text"]


def test_mvp_never_substitutes_one_for_unknown_quantity() -> None:
    run = _run(_shortage_input())
    run.facts = None
    result = AgentResult(
        task_id=uuid4(),
        job_id=run.id,
        agent_role="extraction",
        status="DONE",
        result={"items": []},
        evidence=[],
        model_calls=[],
        trace_id=uuid4(),
    )
    assert mvp_flow._required_quantity(run, result) is None
    result.result["items"] = [{"kind": "resource", "value": "2", "unit": "pcs"}]
    assert mvp_flow._required_quantity(run, result) == Decimal(2)
    result.result["items"] = [
        {"kind": "quantity_requirement", "value": "2", "unit": "кондиционеров + монтаж"}
    ]
    assert mvp_flow._required_quantity(run, result) == Decimal(2)
    result.result["items"] = [
        {"kind": "quantity_requirement", "value": "два кондиционера, монтаж", "unit": None}
    ]
    assert mvp_flow._required_quantity(run, result) == Decimal(2)


async def test_document_role_without_artifacts_does_not_crash_the_run(
    monkeypatch: MonkeyPatch,
) -> None:
    run = _run(_shortage_input())
    view = _view(run)
    run.questions.append(
        {
            "question_id": str(uuid4()),
            "role": "document",
            "roles": ["document"],
            "audience": "SPECIALIST",
            "question": "Уточните даты поставки.",
            "status": "ANSWERED",
            "answer": "Даты подтверждены.",
        }
    )
    result = SolverResult.model_validate(
        {
            "job_id": run.id,
            "kb_version": view.job.kb_version,
            "status": "READY",
            "requirements": [],
            "compliance": [],
            "resources": [],
            "estimate": {},
            "risks": [],
            "recommendation": {"value": "PARTICIPATE", "conditions": []},
            "plan": {},
            "explanation": {"steps": [], "rule_trace": [], "source_refs": []},
            "artifacts": [],
            "stop_reasons": [],
        }
    )

    calls: list[dict[str, object]] = []
    content = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF"
    checksum = sha256(content).hexdigest()

    async def ask(
        _http: httpx.AsyncClient,
        _settings: WorkbenchSettings,
        _view: JobView,
        role: AgentRole,
        payload: dict[str, object],
    ) -> AgentResult:
        calls.append(payload)
        if "evidence" in payload:
            return AgentResult(
                task_id=uuid4(),
                job_id=run.id,
                agent_role=role,
                status="NEEDS_REVIEW",
                result={
                    "questions": [{"question": "Уточните даты поставки.", "reason": "Нет даты"}],
                    "narrative": "Предварительный отчёт.",
                },
                evidence=[],
                model_calls=[],
                trace_id=uuid4(),
            )
        solver = cast(dict[str, object], payload["solver_result"])
        assert solver["status"] == "READY"
        assert solver["preliminary"] is True
        assert payload["narrative"]
        return AgentResult(
            task_id=uuid4(),
            job_id=run.id,
            agent_role=role,
            status="DONE",
            result={
                "artifacts": [
                    {
                        "artifact_id": str(uuid4()),
                        "kind": "PDF",
                        "file_path": f"/api/v1/artifacts/{run.id}/{uuid4()}/pdf",
                        "version": "proposal-v1",
                        "kb_version": view.job.kb_version,
                        "checksum": checksum,
                    },
                    {
                        "artifact_id": str(uuid4()),
                        "kind": "PDF",
                        "file_path": f"/api/v1/artifacts/{run.id}/{uuid4()}/pdf",
                        "version": "summary-v1",
                        "kb_version": view.job.kb_version,
                        "checksum": checksum,
                    },
                ]
            },
            evidence=[],
            model_calls=[],
            trace_id=uuid4(),
        )

    def reply(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content)

    monkeypatch.setattr(mvp_flow, "agent", ask)
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        artifacts, raw = await mvp_flow._documents(http, _settings(), run, view, result)

    assert len(calls) == 2
    assert artifacts == {"offer.pdf": content, "offer-summary.pdf": content}
    assert len(raw) == 2
    assert run.role_results["document"].status == "DONE"


def test_answered_question_does_not_reopen_on_repeated_model_output() -> None:
    run = _run(_shortage_input())
    question: dict[str, JsonValue] = {
        "role": "legal",
        "question": "Уточните срок оплаты?",
        "status": "ANSWERED",
        "answer": "10 дней",
    }
    run.questions.append(question)
    result = AgentResult(
        task_id=uuid4(),
        job_id=run.id,
        agent_role="legal",
        status="NEEDS_REVIEW",
        result={
            "questions": [
                {"question": "Уточните срок оплаты?", "reason": "Неясен срок", "source_ids": [1.0]}
            ]
        },
        evidence=[],
        model_calls=[],
        trace_id=uuid4(),
    )
    mvp_flow._questions(result, run, prefix="legal")
    assert run.questions == [question]


def test_rephrased_questions_in_later_rounds_stay_open() -> None:
    run = _run(_shortage_input())
    observed: list[tuple[int, str]] = []
    for index in range(4):
        result = AgentResult(
            task_id=uuid4(),
            job_id=run.id,
            agent_role="legal",
            status="NEEDS_REVIEW",
            result={
                "questions": [
                    {
                        "question": f"Уточните условие {index}",
                        "reason": "Нужен источник",
                        "audience": "LAWYER",
                        "source_ids": [1],
                    }
                ]
            },
            evidence=[],
            model_calls=[],
            trace_id=uuid4(),
        )
        mvp_flow._questions(result, run, prefix="legal")
        question = run.questions[-1]
        observed.append((cast(int, question["round"]), cast(str, question["status"])))
        question["status"] = "ANSWERED"
        question["answer"] = "Подтверждено"

    assert observed == [(1, "OPEN"), (2, "OPEN"), (3, "OPEN"), (4, "OPEN")]


def test_skipped_system_question_is_not_recreated_and_price_is_not_invented() -> None:
    run = _run(_shortage_input())
    question: dict[str, JsonValue] = {
        "question_id": "stock-shortage",
        "role": "supply",
        "status": "SKIPPED",
    }
    run.questions.append(question)
    mvp_flow._remember_question(run, {**question, "status": "OPEN"})
    assert run.questions == [question]
    assert run.phase == "incomplete"


def test_answer_contract_requires_answer_unless_explicitly_skipped() -> None:
    question_id = uuid4()
    with raises(ValidationError):
        workbench.AnswerQuestionInput(question_id=question_id, answer=" ")
    assert workbench.AnswerQuestionInput(question_id=question_id, answer="", skip_for_test=True)
    with raises(ValidationError):
        workbench.AnswerQuestionInput(
            question_id=question_id, answer="Confirmed", skip_for_test=True
        )


def test_test_skip_is_gated_and_does_not_rerun_the_skipped_role(monkeypatch: MonkeyPatch) -> None:
    reused_role: list[bool] = []

    async def prepare(http: httpx.AsyncClient, settings: WorkbenchSettings, run: Run) -> None:
        if not run.questions:
            for index in range(2):
                run.questions.append(
                    {
                        "question_id": str(uuid5(run.id, str(index))),
                        "role": "legal",
                        "audience": "LAWYER",
                        "question": f"Question {index}",
                        "reason": "Unknown",
                        "status": "OPEN",
                    }
                )
        else:
            reused_role.append("legal" in run.role_results)
        run.role_results["legal"] = AgentResult(
            task_id=uuid4(),
            job_id=run.id,
            agent_role="legal",
            status="NEEDS_REVIEW",
            result={},
            evidence=[],
            model_calls=[],
            trace_id=uuid4(),
        )

    monkeypatch.setattr(workbench, "run_mvp", prepare)
    for enabled in (False, True):
        settings = _settings().model_copy(update={"web_allow_test_question_skip": enabled})
        with TestClient(workbench.create_app(settings), base_url="http://localhost:8787") as client:
            incoming = {**_incoming("source.txt", b"Published tender terms."), "no_own_stock": True}
            created = client.post("/api/workbench/runs", json=incoming)
            assert created.status_code == 202
            run_id = created.json()["id"]
            state = client.get(f"/api/workbench/runs/{run_id}").json()
            assert state["can_skip_questions"] is enabled
            question_id = str(uuid5(UUID(run_id), "0"))
            path = f"/api/workbench/runs/{run_id}/questions/answer"
            response = client.post(
                path, json={"question_id": question_id, "answer": "", "skip_for_test": True}
            )
            assert response.status_code == (202 if enabled else 403)
            if enabled:
                skipped = response.json()["questions"][0]
                assert skipped["status"] == "SKIPPED" and skipped["answer"] is None
                assert skipped["answered"] is False
                assert response.json()["roles"][0]["status"] == "NEEDS_REVIEW"
                assert (
                    client.post(
                        path, json={"question_id": question_id, "answer": "", "skip_for_test": True}
                    ).status_code
                    == 409
                )
                second_id = str(uuid5(UUID(run_id), "1"))
                assert (
                    client.post(
                        path, json={"question_id": second_id, "answer": "", "skip_for_test": True}
                    ).status_code
                    == 202
                )
                finished = client.get(f"/api/workbench/runs/{run_id}").json()
                assert finished["phase"] == "incomplete"
                assert all(question["status"] == "SKIPPED" for question in finished["questions"])
                assert reused_role[-1] is True
                mixed = client.post("/api/workbench/runs", json=incoming).json()["id"]
                mixed_path = f"/api/workbench/runs/{mixed}/questions/answer"
                assert (
                    client.post(
                        mixed_path,
                        json={
                            "question_id": str(uuid5(UUID(mixed), "0")),
                            "answer": "A real clarification",
                        },
                    ).status_code
                    == 202
                )
                assert (
                    client.post(
                        mixed_path,
                        json={
                            "question_id": str(uuid5(UUID(mixed), "1")),
                            "answer": "",
                            "skip_for_test": True,
                        },
                    ).status_code
                    == 202
                )
                client.get(f"/api/workbench/runs/{mixed}")
                assert reused_role[-1] is False


async def test_skipped_question_is_not_sent_as_a_confirmed_answer(monkeypatch: MonkeyPatch) -> None:
    run = _run(_shortage_input())
    run.questions.append(
        {"role": "legal", "question": "Подтвердите норму", "status": "SKIPPED", "answer": None}
    )
    captured: list[dict[str, object]] = []

    async def ask(
        http: httpx.AsyncClient,
        settings: WorkbenchSettings,
        view: JobView,
        role: AgentRole,
        payload: dict[str, object],
    ) -> AgentResult:
        captured.append(payload)
        return AgentResult(
            task_id=uuid4(),
            job_id=run.id,
            agent_role=role,
            status="DONE",
            result={},
            evidence=[],
            model_calls=[],
            trace_id=uuid4(),
        )

    monkeypatch.setattr(mvp_flow, "agent", ask)
    async with httpx.AsyncClient() as http:
        await mvp_flow._call(
            http,
            _settings(),
            run,
            _view(run),
            "legal",
            {
                "evidence": [{"source_id": 1, "text": "Legal clause", "category": "tender"}],
            },
        )
    evidence = captured[0]["evidence"]
    assert isinstance(evidence, list)
    assert "Ответ отсутствует" in evidence[-1]["text"]
    assert "Данные не подтверждены" in evidence[-1]["text"]


def _card(run: Run, *, risk: bool = False) -> ReviewCard:
    return ReviewCard(
        card_id=uuid4(),
        job_id=run.id,
        step="risk_review" if risk else "review",
        reason_code="PENALTY_ABOVE_THRESHOLD" if risk else "RESOURCE_GAP",
        role="LAWYER" if risk else "SUPPLY",
        question="Условие согласовано?",
        deadline=datetime.now(UTC),
        state="open",
        timeout=False,
        decision=None,
    )


def test_workbench_requires_confirmation_before_dispatching_supply_approval(
    monkeypatch: MonkeyPatch,
) -> None:
    ready = Event()
    received = Event()
    submissions: list[DecisionInput] = []

    async def record(
        _: WorkbenchSettings, run: Run, decision: tuple[ReviewCard, DecisionInput] | None
    ) -> None:
        if decision is None:
            run.view = _view(run).model_copy(update={"cards": [_card(run)]})
            ready.set()
        else:
            submissions.append(decision[1])
            received.set()

    monkeypatch.setattr(workbench, "work_run", record)
    with TestClient(workbench.create_app(_settings()), base_url="http://localhost:8787") as client:
        response = client.post(
            "/api/workbench/runs", json=_shortage_input().model_dump(mode="json")
        )
        assert response.status_code == 202
        assert ready.wait(2)
        url = f"/api/workbench/runs/{response.json()['id']}"
        card = client.get(url).json()["card"]
        assert card["supply"] == {"shortage": "4", "delivery_deadline": "2026-12-10"}
        approval = {"decision": "APPROVED", "card_id": card["id"]}
        assert client.post(f"{url}/decision", json=approval).status_code == 422
        confirmation = {"quantity": "4", "delivery_date": "2026-12-08", "additional_cost": "50"}
        assert (
            client.post(
                f"{url}/decision",
                json={
                    **approval,
                    "card_id": str(uuid4()),
                    "supply_confirmation": confirmation,
                },
            ).status_code
            == 409
        )
        assert submissions == []
        assert (
            client.post(
                f"{url}/decision", json={**approval, "supply_confirmation": confirmation}
            ).status_code
            == 202
        )
        assert received.wait(2)
        assert submissions[0].supply_confirmation == SupplyConfirmation.model_validate(confirmation)


def test_risk_decision_remains_visible_in_run_snapshot() -> None:
    run = _run(_shortage_input())
    card = _card(run, risk=True)
    decision = HumanDecision(
        decision_id=uuid4(),
        job_id=run.id,
        reason_code=card.reason_code,
        role=card.role,
        question=card.question,
        deadline=card.deadline,
        timeout=False,
        decision="APPROVED",
        comment="Принимаем риск в пределах лимита договора.",
        decided_at=datetime.now(UTC),
    )
    run.view = _view(run).model_copy(
        update={"cards": [card.model_copy(update={"state": "decided", "decision": decision})]}
    )
    assert run.snapshot()["risk_decisions"] == [
        {
            "reason": "PENALTY_ABOVE_THRESHOLD",
            "role": "LAWYER",
            "decision": "APPROVED",
            "comment": decision.comment,
        }
    ]


def _extraction(run: Run, view: JobView) -> AgentResult:
    return AgentResult.model_validate(
        {
            "task_id": uuid4(),
            "job_id": run.id,
            "agent_role": "extraction",
            "status": "DONE",
            "result": {"requirements": []},
            "evidence": [],
            "model_calls": [],
            "trace_id": view.job.trace_id,
        }
    )


async def test_loss_is_sent_to_solver_before_risk(monkeypatch: MonkeyPatch) -> None:
    inputs = _shortage_input()
    assert inputs.facts is not None
    inputs = inputs.model_copy(
        update={"facts": inputs.facts.model_copy(update={"offer_price": Decimal(10)})}
    )
    run = _run(inputs)
    view = _view(run).model_copy(update={"phase": "accepted", "stage": "extract"})
    calls: list[str] = []

    def register(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, content=view.model_dump_json())

    async def extract(*_: object) -> AgentResult:
        return _extraction(run, view)

    async def solve(*_: object) -> JobView:
        calls.append("solve")
        return view.model_copy(update={"phase": "declined"})

    monkeypatch.setattr(workbench_flow, "_ask", extract)
    monkeypatch.setattr(workbench_flow, "_solve", solve)
    async with httpx.AsyncClient(transport=httpx.MockTransport(register)) as http:
        await workbench_flow._start(http, _settings(), run)
    assert run.phase == "declined"
    assert calls == ["/api/v1/jobs", "solve"]


async def test_document_only_intake_waits_for_confirmation_and_preserves_source() -> None:
    incoming = _incoming("source.pdf", _pdf())
    del incoming["facts"]
    del incoming["context"]
    run = _run(RunInput.model_validate(incoming))
    file_id = run.uploads[0].document.file_id
    requirement_id = uuid4()
    block_id = uuid4()
    trace_id = uuid5(run.id, "trace")
    settings = _settings().model_copy(
        update={"web_docintel_url": httpx.URL("http://th-docintel:8006")}
    )

    def response(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/extract"
        assert request.headers["X-Trace-Id"] == str(trace_id)
        assert str(file_id).encode() in request.read()
        return httpx.Response(
            200,
            json={
                "job_id": str(run.id),
                "trace_id": str(trace_id),
                "status": "INCOMPLETE",
                "status_reason": "Проверьте условие",
                "requirements": [
                    {
                        "requirement_id": str(requirement_id),
                        "text": "Пеня 0,15 % за каждый день просрочки.",
                        "kind": "penalty",
                        "mandatory": True,
                        "value": "0.0015",
                        "unit": "fraction_per_day",
                        "source": {
                            "file_id": str(file_id),
                            "page": 2,
                            "block_id": str(block_id),
                            "bbox": [0, 10, 100, 20],
                        },
                        "confidence": 0.4,
                        "needs_review": True,
                        "template_set_version": "ts-2026-11-1",
                    }
                ],
                "numbers": [],
                "table": {"rows": [], "sum_check": None},
                "warnings": [],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as http:
        await workbench_flow._start(http, settings, run)

    assert run.phase == "awaiting_extraction_confirmation"
    assert run.view is None
    assert run.extraction_review is not None
    requirement = run.extraction_review.requirements[0]
    assert requirement.source.file_id == file_id and requirement.source.page == 2
    assert requirement.needs_review


async def test_corrected_solve_keeps_original_inputs_and_forwards_persisted_confirmation(
    monkeypatch: MonkeyPatch,
) -> None:
    run = _run(_shortage_input())
    view = _view(run)
    confirmation = SupplyConfirmation.model_validate(
        {"quantity": "4", "delivery_date": "2026-12-10", "additional_cost": "50"}
    )
    view = view.model_copy(
        update={
            "cards": [
                _card(run).model_copy(
                    update={"state": "decided", "supply_confirmation": confirmation}
                )
            ]
        }
    )
    run.extraction = _extraction(run, view)
    result = SolverResult.model_validate(
        {
            "job_id": run.id,
            "kb_version": view.job.kb_version,
            "status": "READY",
            "requirements": [],
            "compliance": [],
            "resources": [],
            "estimate": {},
            "risks": [],
            "recommendation": {"value": "PARTICIPATE", "conditions": []},
            "plan": {},
            "explanation": {"steps": [], "rule_trace": [], "source_refs": []},
            "artifacts": [],
            "stop_reasons": [],
        }
    )

    async def ask(
        _: httpx.AsyncClient,
        _settings: WorkbenchSettings,
        _run: Run,
        _view: JobView,
        role: str,
        payload: dict[str, object],
    ) -> AgentResult:
        if role == "resource":
            assert payload["positions"] == [
                {
                    "position_id": "uploaded-lot",
                    "required_quantity": "10",
                    "available_quantity": "10",
                    "source": workbench_flow._source(run),
                }
            ]
        return _extraction(run, view).model_copy(update={"agent_role": role})

    def solve(request: httpx.Request) -> httpx.Response:
        payload = loads(request.content)
        if request.url.path == "/api/v1/solve":
            position = payload["profile"]["positions"][0]
            assert position["available"] == "6"
            assert position["unit_cost"] == "4.50"
            assert position["offer_total_price"] == "180"
            assert position["supply_deadline"] == "2026-12-10T00:00:00+00:00"
            assert position["supply_confirmation"] == confirmation.model_dump(mode="json")
            return httpx.Response(200, content=result.model_dump_json())
        assert request.url.path == f"/api/v1/jobs/{run.id}/solver-result"
        assert payload["execution_id"] == str(view.execution_id)
        return httpx.Response(
            200, content=view.model_copy(update={"solver_result": result}).model_dump_json()
        )

    monkeypatch.setattr(workbench_flow, "_ask", ask)
    async with httpx.AsyncClient(transport=httpx.MockTransport(solve)) as http:
        updated = await workbench_flow._solve(http, _settings(), run, view)
    assert updated.solver_result == result


def _mvp_payload() -> dict[str, object]:
    return {**_shortage_input().model_dump(mode="json"), "no_own_stock": True}


def _question_result(
    run: Run,
    role: AgentRole,
    questions: list[dict[str, JsonValue]],
    evidence: list[dict[str, JsonValue]] | None = None,
) -> AgentResult:
    return AgentResult(
        task_id=uuid4(),
        job_id=run.id,
        agent_role=role,
        status="NEEDS_REVIEW",
        result={"questions": cast(JsonValue, questions)},
        evidence=evidence or [],
        model_calls=[],
        trace_id=uuid4(),
    )


async def test_model_evidence_never_exceeds_the_contract(monkeypatch: MonkeyPatch) -> None:
    run = _run(_shortage_input())
    view = _view(run)
    captured: dict[str, object] = {}

    async def ask(
        http: httpx.AsyncClient,
        settings: WorkbenchSettings,
        view: JobView,
        role: AgentRole,
        payload: dict[str, object],
    ) -> AgentResult:
        captured["evidence"] = payload["evidence"]
        return AgentResult(
            task_id=uuid4(),
            job_id=run.id,
            agent_role=role,
            status="DONE",
            result={},
            evidence=[],
            model_calls=[],
            trace_id=uuid4(),
        )

    monkeypatch.setattr(mvp_flow, "agent", ask)
    evidence = [
        {"source_id": index, "text": f"Fragment {index}", "category": "tender"}
        for index in range(1, 62)
    ]
    async with httpx.AsyncClient() as http:
        await mvp_flow._call(http, _settings(), run, view, "extraction", {"evidence": evidence})

    assert len(cast(list[object], captured["evidence"])) == 24


def test_all_questions_stay_open_without_a_limit() -> None:
    run = _run(_shortage_input())
    result = _question_result(
        run,
        "extraction",
        [
            {
                "audience": "SPECIALIST",
                "question": f"Уточните условие {index}",
                "reason": "Нужен источник",
                "source_ids": [1.0],
            }
            for index in range(6)
        ],
        [{"source_id": 1.0, "source": {"text": "Условие"}}],
    )

    mvp_flow._questions(result, run, prefix="extraction")

    assert len(run.questions) == 6
    assert [item["status"] for item in run.questions] == ["OPEN"] * 6
    assert not any(item["status"] == "DEFERRED" for item in run.questions)


def test_same_question_from_two_roles_merges_and_keeps_sources() -> None:
    run = _run(_shortage_input())
    text = "Уточните количество кондиционеров."
    for role, source_id in (("extraction", 1.0), ("legal", 2.0)):
        result = _question_result(
            run,
            cast(AgentRole, role),
            [
                {
                    "audience": "SPECIALIST",
                    "question": text,
                    "reason": "Количество расходится в документах",
                    "source_ids": [source_id],
                }
            ],
            [{"source_id": source_id, "source": {"text": f"Фрагмент {source_id}"}}],
        )
        mvp_flow._questions(result, run, prefix=role)

    question = next(iter(run.questions))
    assert len(run.questions) == 1
    assert set(cast(list[str], question["roles"])) == {"extraction", "legal"}
    assert set(cast(list[int], question["sources"])) == {1, 2}
    evidence = cast(list[dict[str, JsonValue]], question["evidence"])
    assert {cast(int, item["source_id"]) for item in evidence} == {1, 2}


def test_deferred_questions_do_not_block_a_stage() -> None:
    run = _run(_shortage_input())
    run.questions.append(
        {
            "question_id": str(uuid4()),
            "role": "legal",
            "roles": ["legal"],
            "audience": "LAWYER",
            "question": "Уточните условие",
            "reason": "Неясно",
            "status": "DEFERRED",
        }
    )

    assert not mvp_flow._blocked(run, ("legal",))
    assert run.phase == "incomplete"


def test_answering_a_merged_question_restarts_every_role(monkeypatch: MonkeyPatch) -> None:
    ready = Event()
    rerun = Event()
    calls = [0]
    observed: dict[str, set[str]] = {}
    question_id = str(uuid4())

    async def prepare(_: object, __: object, run: Run) -> None:
        calls[0] += 1
        if calls[0] == 1:
            run.questions = [
                {
                    "question_id": question_id,
                    "role": "extraction",
                    "roles": ["extraction", "legal"],
                    "audience": "SPECIALIST",
                    "question": "Уточните количество.",
                    "reason": "Нужен источник",
                    "sources": [1],
                    "status": "OPEN",
                }
            ]
            run.role_results = {
                role: _extraction(run, _view(run)).model_copy(update={"agent_role": role})
                for role in (
                    "extraction",
                    "legal",
                    "supply",
                    "resource",
                    "estimate",
                    "risk",
                    "document",
                )
            }
            ready.set()
        else:
            observed["roles"] = set(run.role_results)
            rerun.set()

    monkeypatch.setattr(workbench, "run_mvp", prepare)
    with TestClient(workbench.create_app(_settings()), base_url="http://localhost:8787") as client:
        created = client.post("/api/workbench/runs", json=_mvp_payload())
        assert created.status_code == 202
        assert ready.wait(2)
        run_id = created.json()["id"]
        response = client.post(
            f"/api/workbench/runs/{run_id}/questions/answer",
            json={"question_id": question_id, "answer": "Подтверждено"},
        )
        assert response.status_code == 202
        assert rerun.wait(2)

    assert observed["roles"] == set()


def _run_with_stock() -> Run:
    incoming = _incoming("source.txt", b"Published tender terms.")
    csv = (
        "product,unit,quantity,unit_cost_byn,characteristics\n"
        "Кондиционер,шт,10,4.50,тестовый остаток\n"
    )
    payload = {
        **incoming,
        "own_stock_csv": {
            "name": "own-stock.csv",
            "content_type": "text/csv",
            "content_base64": b64encode(csv.encode()).decode("ascii"),
        },
    }
    inputs = RunInput.model_validate(payload)
    run_id = uuid4()
    origin = "http://th-workbench:8000"
    offers, stock = load_csv_uploads(run_id, inputs, origin)
    return workbench_flow.new_run(
        run_id,
        inputs,
        load_uploads(run_id, inputs, origin),
        normalization_record(run_id, inputs, origin),
        offers,
        stock,
    )


def test_rule_suggestions_cover_quantity_unit_delivery_validity_and_shortage() -> None:
    run = _run(_shortage_input())
    quantity = question_suggestions.rule_suggestion(
        run, {"question": "Уточните количество товара.", "sources": [1]}
    )
    validity = question_suggestions.rule_suggestion(
        run, {"question": "Уточните срок действия предложения.", "sources": [1]}
    )
    delivery = question_suggestions.rule_suggestion(
        run, {"question": "Уточните дату поставки.", "sources": [1]}
    )
    shortage = question_suggestions.rule_suggestion(
        run, {"question": "Не хватает товара. Подтвердите закупку.", "sources": [1]}
    )

    assert quantity is not None and quantity.answer == "10"
    assert quantity.missing == ["единица измерения"]
    assert validity is not None and validity.answer == "65 рабочих дней"
    assert delivery is not None and delivery.answer == "2026-12-10"
    assert shortage is not None and shortage.answer.startswith("Не хватает 4")

    stocked = _run_with_stock()
    unit = question_suggestions.rule_suggestion(
        stocked, {"question": "Уточните единицу измерения.", "sources": [1]}
    )
    quantity_with_unit = question_suggestions.rule_suggestion(
        stocked, {"question": "Уточните количество товара.", "sources": [1]}
    )
    assert unit is not None and unit.answer == "шт"
    assert quantity_with_unit is not None and quantity_with_unit.answer == "10 шт"
    assert quantity_with_unit.missing == []
    assert (
        question_suggestions.rule_suggestion(
            run,
            {"question": "Уточнить, является ли встречная поставка маслосемян условием оплаты."},
        )
        is None
    )
    assert (
        question_suggestions.rule_suggestion(
            run, {"question": "Уточните количество мест в кабине."}
        )
        is None
    )


async def test_model_suggestion_maps_numbered_sources_and_missing_data() -> None:
    run = _run(_shortage_input())
    question: dict[str, JsonValue] = {
        "question_id": str(uuid4()),
        "role": "legal",
        "audience": "LAWYER",
        "question": "Подтвердите наличие дилерского договора.",
        "reason": "Требуется подтверждающий документ.",
        "sources": [3],
        "evidence": [
            {
                "source_id": 3,
                "source": {"text": "Обязательное условие: дилерский договор."},
            }
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        payload = loads(request.content)
        assert payload["task"] == "question_answer"
        assert payload["prompt_version"] == "v4"
        assert str(request.headers["X-Trace-Id"]) == payload["trace_id"]
        return httpx.Response(
            200,
            json={
                "answer": {
                    "kind": "question_answer",
                    "answer": "Требуется дилерский договор.",
                    "confidence": 0.8,
                    "source_ids": [2],
                    "missing": [],
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        suggestion = await question_suggestions.model_suggestion(_settings(), run, question, http)

    assert suggestion.available
    assert suggestion.origin == "MODEL"
    assert suggestion.source_ids == [3]
    assert suggestion.answer == "Требуется дилерский договор."


async def test_model_suggestion_rejects_an_unknown_source() -> None:
    run = _run(_shortage_input())
    question: dict[str, JsonValue] = {
        "question_id": str(uuid4()),
        "question": "Подтвердите документ.",
        "sources": [1],
    }

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "answer": {
                    "kind": "question_answer",
                    "answer": "Ответ",
                    "confidence": 0.8,
                    "source_ids": [9],
                    "missing": [],
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with raises(SuggestionUnavailable):
            await question_suggestions.model_suggestion(_settings(), run, question, http)


def _seeded_client(monkeypatch: MonkeyPatch, questions: list[dict[str, JsonValue]]):
    ready = Event()

    async def prepare(_: object, __: object, run: Run) -> None:
        if not run.questions:
            run.questions = questions
            ready.set()

    monkeypatch.setattr(workbench, "run_mvp", prepare)
    client = TestClient(workbench.create_app(_settings()), base_url="http://localhost:8787")
    return client, ready


def test_suggestion_endpoint_returns_a_draft_without_closing_the_question(
    monkeypatch: MonkeyPatch,
) -> None:
    question_id = str(uuid4())
    questions: list[dict[str, JsonValue]] = [
        {
            "question_id": question_id,
            "role": "extraction",
            "roles": ["extraction"],
            "audience": "SPECIALIST",
            "question": "Уточните количество товара.",
            "reason": "Нужен источник",
            "sources": [1],
            "status": "OPEN",
        }
    ]
    client, ready = _seeded_client(monkeypatch, questions)
    with client:
        created = client.post("/api/workbench/runs", json=_mvp_payload())
        assert ready.wait(2)
        run_id = created.json()["id"]
        url = f"/api/workbench/runs/{run_id}/questions/{question_id}/suggest"
        assert client.post(url, json={"actor_role": "LAWYER"}).status_code == 403
        response = client.post(url, json={"actor_role": "SPECIALIST"})
        assert response.status_code == 200
        body = response.json()
        assert body["available"] is True and body["origin"] == "RULE"
        state = client.get(f"/api/workbench/runs/{run_id}").json()
        question = state["questions"][0]
        assert question["status"] == "OPEN" and question.get("answer") is None
        assert question["suggestion"]["answer"] == "10"


def test_suggestion_endpoint_rejects_a_closed_question(monkeypatch: MonkeyPatch) -> None:
    question_id = str(uuid4())
    questions: list[dict[str, JsonValue]] = [
        {
            "question_id": question_id,
            "role": "extraction",
            "roles": ["extraction"],
            "audience": "SPECIALIST",
            "question": "Уточните количество товара.",
            "reason": "Нужен источник",
            "sources": [1],
            "status": "DEFERRED",
        }
    ]
    client, ready = _seeded_client(monkeypatch, questions)
    with client:
        created = client.post("/api/workbench/runs", json=_mvp_payload())
        assert ready.wait(2)
        run_id = created.json()["id"]
        response = client.post(
            f"/api/workbench/runs/{run_id}/questions/{question_id}/suggest",
            json={"actor_role": "SPECIALIST"},
        )
        assert response.status_code == 409


def test_suggestion_endpoint_reports_model_unavailability(monkeypatch: MonkeyPatch) -> None:
    question_id = str(uuid4())
    questions: list[dict[str, JsonValue]] = [
        {
            "question_id": question_id,
            "role": "legal",
            "roles": ["legal"],
            "audience": "LAWYER",
            "question": "Подтвердите наличие дилерского договора.",
            "reason": "Нужен документ",
            "sources": [1],
            "status": "OPEN",
        }
    ]

    async def unavailable(*_: object) -> Suggestion:
        raise SuggestionUnavailable

    monkeypatch.setattr(workbench, "model_suggestion", unavailable)
    client, ready = _seeded_client(monkeypatch, questions)
    with client:
        created = client.post("/api/workbench/runs", json=_mvp_payload())
        assert ready.wait(2)
        run_id = created.json()["id"]
        response = client.post(
            f"/api/workbench/runs/{run_id}/questions/{question_id}/suggest",
            json={"actor_role": "LAWYER"},
        )
        assert response.status_code == 503
        assert "Подсказка недоступна" in response.json()["detail"]


def test_suggestion_is_cached_and_model_is_not_called_twice(monkeypatch: MonkeyPatch) -> None:
    question_id = str(uuid4())
    questions: list[dict[str, JsonValue]] = [
        {
            "question_id": question_id,
            "role": "legal",
            "roles": ["legal"],
            "audience": "LAWYER",
            "question": "Подтвердите наличие дилерского договора.",
            "reason": "Нужен документ",
            "sources": [1],
            "status": "OPEN",
        }
    ]
    calls: list[int] = []

    async def suggestion(*_: object) -> Suggestion:
        calls.append(1)
        return Suggestion(
            available=True,
            answer="Требуется дилерский договор.",
            origin="MODEL",
            confidence=0.8,
        )

    monkeypatch.setattr(workbench, "model_suggestion", suggestion)
    client, ready = _seeded_client(monkeypatch, questions)
    with client:
        created = client.post("/api/workbench/runs", json=_mvp_payload())
        assert ready.wait(2)
        run_id = created.json()["id"]
        url = f"/api/workbench/runs/{run_id}/questions/{question_id}/suggest"
        first = client.post(url, json={"actor_role": "LAWYER"})
        second = client.post(url, json={"actor_role": "LAWYER"})
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()
        assert calls == [1]


def test_disabled_model_gateway_keeps_manual_answers_available(
    monkeypatch: MonkeyPatch,
) -> None:
    question_id = str(uuid4())
    questions: list[dict[str, JsonValue]] = [
        {
            "question_id": question_id,
            "role": "legal",
            "roles": ["legal"],
            "audience": "LAWYER",
            "question": "Подтвердите наличие дилерского договора.",
            "reason": "Нужен документ",
            "sources": [1],
            "status": "OPEN",
        }
    ]
    ready = Event()

    async def prepare(_: object, __: object, run: Run) -> None:
        if not run.questions:
            run.questions = questions
            ready.set()

    monkeypatch.setattr(workbench, "run_mvp", prepare)
    settings = _settings().model_copy(
        update={"web_model_gw_url": None, "web_model_gw_timeout_seconds": None}
    )
    with TestClient(workbench.create_app(settings), base_url="http://localhost:8787") as client:
        created = client.post("/api/workbench/runs", json=_mvp_payload())
        assert ready.wait(2)
        run_id = created.json()["id"]
        suggest = client.post(
            f"/api/workbench/runs/{run_id}/questions/{question_id}/suggest",
            json={"actor_role": "LAWYER"},
        )
        answer = client.post(
            f"/api/workbench/runs/{run_id}/questions/answer",
            json={"question_id": question_id, "answer": "Договор приложен."},
        )
        assert suggest.status_code == 503
        assert answer.status_code == 202
