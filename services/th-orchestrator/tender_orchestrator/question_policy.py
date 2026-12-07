"""Deterministic merging of clarification questions.

The model produces questions independently for each role. Questions that ask the
same thing to the same audience are merged so the employee sees one blocking item
with every citation. Every remaining question stays open until a human answers or
skips it: the run never drops a question because an artificial cap was reached.
"""

from typing import Final, cast

from pydantic import JsonValue

type Question = dict[str, JsonValue]

OPEN: Final = "OPEN"
DEFERRED: Final = "DEFERRED"
CLOSED_STATUSES: Final = frozenset({"ANSWERED", "SKIPPED", "DEFERRED", "CANCELLED"})


def question_roles(question: Question) -> list[str]:
    """Return every role that must be restarted after this question is answered."""
    raw = question.get("roles")
    roles = [str(role) for role in raw] if isinstance(raw, list) else []
    primary = question.get("role")
    if isinstance(primary, str) and primary and primary not in roles:
        roles.insert(0, primary)
    return roles


def add_role(question: Question, role: str) -> None:
    roles = question_roles(question)
    if role not in roles:
        roles.append(role)
    question["roles"] = cast(JsonValue, roles)


def normalize(text: object) -> str:
    return " ".join(str(text or "").casefold().split()).rstrip(" .?!")


def question_key(question: Question) -> tuple[str, str]:
    return normalize(question.get("question")), str(question.get("audience", "SPECIALIST"))


def merge_question(questions: list[Question], incoming: Question) -> bool:
    """Merge an equivalent question from another role and keep every citation."""
    key = question_key(incoming)
    for existing in questions:
        if question_key(existing) != key:
            continue
        for role in question_roles(incoming):
            add_role(existing, role)
        _merge_list(existing, incoming, "sources")
        _merge_evidence(existing, incoming)
        return True
    return False


def record_question(questions: list[Question], incoming: Question) -> None:
    if not merge_question(questions, incoming):
        questions.append(incoming)


def _merge_list(existing: Question, incoming: Question, field: str) -> None:
    values = existing.get(field)
    merged = list(values) if isinstance(values, list) else []
    incoming_values = incoming.get(field)
    if isinstance(incoming_values, list):
        for value in incoming_values:
            if value not in merged:
                merged.append(value)
    if merged:
        existing[field] = merged


def _merge_evidence(existing: Question, incoming: Question) -> None:
    merged = existing.get("evidence")
    merged = list(merged) if isinstance(merged, list) else []
    incoming_values = incoming.get("evidence")
    if isinstance(incoming_values, list):
        for item in incoming_values:
            if not isinstance(item, dict):
                continue
            source_id = item.get("source_id")
            if not any(
                isinstance(current, dict) and current.get("source_id") == source_id
                for current in merged
            ):
                merged.append(item)
    if merged:
        existing["evidence"] = merged
