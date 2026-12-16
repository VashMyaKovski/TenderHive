"""Bounded context and deterministic fallback for the one-page offer summary."""

from contracts.agent_task import AgentResult
from contracts.models import Estimate, Recommendation, SolverResult

_MAX_CONTEXT_CHARS = 12_000
_MAX_SUMMARY_CHARS = 2_600


def _shorten(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def summary_context(
    result: SolverResult,
    analysis: AgentResult | None,
    narrative: str | None,
) -> list[dict[str, str]]:
    """Build 4-5 short evidence fragments; never the full PDF or all evidence."""
    estimate = result.estimate if isinstance(result.estimate, Estimate) else None
    recommendation = (
        result.recommendation if isinstance(result.recommendation, Recommendation) else None
    )
    figures = [
        f"Вердикт: {recommendation.value if recommendation else result.status}.",
        f"Статус расчёта: {result.status}. Причины: {', '.join(map(str, result.stop_reasons))}.",
    ]
    if estimate is not None:
        figures.append(
            f"Цена: {estimate.offer_price} BYN. Затраты: {estimate.total_cost} BYN. "
            f"Маржа: {estimate.margin_percent}%. Порог: {estimate.threshold}%."
        )
    if recommendation is not None:
        figures.extend(f"Условие: {_shorten(item, 220)}" for item in recommendation.conditions)

    requirements = [
        f"{'Обязательное' if item.mandatory else 'Необязательное'}: {_shorten(item.text, 260)}"
        for item in result.requirements[:12]
    ]

    checks: list[str] = []
    for item in result.compliance[:8]:
        checks.append(f"Проверка: {_shorten(item.reason, 220)} — {item.status}.")
    for item in result.resources[:5]:
        checks.append(
            f"Ресурс {item.position_id}: покрыто={item.covered}, дефицит={item.shortage}, "
            f"срок={item.supply_deadline}."
        )
    for item in result.risks[:6]:
        checks.append(
            f"Риск {item.category}/{item.level}: {_shorten(item.basis, 260)}; "
            f"снижение: {_shorten(item.mitigation, 160)}"
        )

    role_summary = ""
    if analysis is not None:
        role_summary = _shorten(analysis.result.get("summary"), 800)

    sources: list[str] = []
    if analysis is not None:
        for item in analysis.evidence[:3]:
            source = item.get("source") if isinstance(item, dict) else None
            if isinstance(source, dict) and source.get("text"):
                sources.append(_shorten(source.get("text"), 600))
    if not sources and narrative:
        sources.append(_shorten(narrative, 800))

    context = [
        {"type": "evidence_text", "text": "\n".join(figures)[:_MAX_CONTEXT_CHARS]},
        {
            "type": "evidence_text",
            "text": "Ключевые требования:\n" + "\n".join(requirements)[:_MAX_CONTEXT_CHARS],
        },
        {
            "type": "evidence_text",
            "text": "Проверки и риски:\n"
            + "\n".join(checks)[:_MAX_CONTEXT_CHARS]
            + (f"\nИтог документа: {role_summary}" if role_summary else ""),
        },
        {
            "type": "evidence_text",
            "text": "Короткие источники:\n" + "\n".join(sources)[:_MAX_CONTEXT_CHARS],
        },
    ]
    return [item for item in context if item["text"].strip()]


def fallback_summary(result: SolverResult) -> tuple[str, list[str], list[str]]:
    """A deterministic summary when the summary model is disabled or unavailable."""
    estimate = result.estimate if isinstance(result.estimate, Estimate) else None
    recommendation = (
        result.recommendation if isinstance(result.recommendation, Recommendation) else None
    )
    parts = [f"Вердикт: {recommendation.value if recommendation else result.status}."]
    if estimate is not None:
        parts.append(
            f"Расчётная цена {estimate.offer_price} BYN при затратах {estimate.total_cost} BYN "
            f"и марже {estimate.margin_percent}% (порог {estimate.threshold}%)."
        )
    if result.stop_reasons:
        parts.append("Причины: " + "; ".join(map(str, result.stop_reasons)) + ".")
    parts.append(
        "Отчёт сформирован по проверенным данным. Полный технический отчёт доступен в offer.pdf."
    )
    conditions = [str(item) for item in recommendation.conditions] if recommendation else []
    next_steps = ["Проверить полный отчёт offer.pdf", "Подтвердить условия и сроки поставки"]
    summary = "\n\n".join(parts)[:_MAX_SUMMARY_CHARS]
    return summary, conditions[:6], next_steps[:6]
