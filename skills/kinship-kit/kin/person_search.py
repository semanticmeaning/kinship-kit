"""Приватное состояние конкретного поиска, производное от существующих T/H/S/Q."""
from __future__ import annotations

from collections import defaultdict

from . import workflow
from .store import Case, KinError, split_ids

FACT = {"single-source", "corroborated", "strongly-corroborated"}
CLOSED = {"completed", "closed-without-finding"}


def review_inputs(case: Case) -> dict[str, bool]:
    """Стабильный вход из журнала: меняется результат проверки, а не событие сборки/публикации."""
    if not workflow.requires_review(case, "hypothesis:accepted"):
        return {}
    return {h["hypothesis_id"]: workflow.review_ok(case, h["hypothesis_id"], "hypothesis:accepted")[0]
            for h in case.rows("hypotheses") if h["status"] == "accepted"}


def _text(value: str) -> str:
    value = " ".join(value.split())
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
        raise KinError("Поиск человека: управляющие символы в тексте не допускаются")
    return value


def _fields(row: dict, names: tuple[str, ...]) -> dict:
    return {name: _text(row.get(name, "")) for name in names if row.get(name)}


def _state(case: Case, task: dict, hyp: dict, requests: list[dict]) -> str:
    if hyp.get("status") == "parked":
        return "paused"
    if task["status"] == "in-review":
        return "review"
    gated = workflow.task_gate(case, task) is not None
    if task["status"] == "in-progress":
        return "blocked" if gated else "working"
    statuses = {r["status"] for r in requests}
    if "sent" in statuses:
        return "waiting"
    if task["status"] == "blocked" or gated:
        return "blocked"
    if "ready" in statuses:
        return "request-ready"
    if "draft" in statuses:
        return "request-draft"
    if "answered" in statuses:
        return "materials"
    return "ready" if task["status"] == "ready" else "queued"


def build(case: Case, visible: set[str], visible_claims: set[str]) -> dict:
    """Только для private. Скрытый участник исключает связанную задачу целиком."""
    hyps, claims = case.index("hypotheses"), case.index("claims")
    searches, requests = case.rows("searches"), case.rows("requests")
    tasks = case.rows("tasks")
    reviewed = review_inputs(case)
    owned = {sid for task in tasks for sid in split_ids(task.get("search_ids"))}
    checks_by_task, requests_by_task = defaultdict(list), defaultdict(list)
    for row in searches:
        if row.get("task_id"):
            checks_by_task[row["task_id"]].append(row)
    for row in requests:
        if row.get("task_id"):
            requests_by_task[row["task_id"]].append(row)
    by_search = {s["search_id"]: s for s in searches}
    result = {}

    def people(ids):
        return {case.resolve_person(pid) for pid in split_ids(ids)}

    def bundle(pid):
        return result.setdefault(pid, {"active": [], "history": [], "checked": []})

    def check(row):
        return {"id": row["search_id"], "result": row["result"], **_fields(row, (
            "date", "source", "query", "period", "source_limits", "allowed_conclusions",
            "disallowed_conclusions", "repeat_when", "next_step"))}

    for task in tasks:
        hid = task.get("hypothesis_id")
        if hid and hid not in hyps:
            continue
        hyp = hyps.get(hid, {})
        cids = split_ids(hyp.get("claim_ids"))
        if not set(cids) <= visible_claims:
            continue
        targets = people(hyp.get("person_ids"))
        if not targets:
            targets = {p for cid in cids for p in people(claims[cid]["subject_person_ids"])}
        checks = {s["search_id"]: s for s in checks_by_task[task["task_id"]]}
        for sid in split_ids(task.get("search_ids")):
            s = by_search.get(sid)
            if s and not s.get("task_id"):
                checks[sid] = s
        for s in checks.values():
            targets.update(people(s.get("target_person_ids")))
        if not targets or not targets <= visible:
            continue
        checks = sorted(checks.values(), key=lambda s: (s["date"], s["search_id"]))
        qs = requests_by_task[task["task_id"]]
        # У «other» нет признака положительного факта: это может быть ограниченный отрицательный результат.
        resolved = (bool(cids) and hyp.get("status") == "accepted" and
                    all(claims[c]["status"] in FACT and claims[c]["claim_type"] != "other" for c in cids))
        if resolved and workflow.requires_review(case, "hypothesis:accepted"):
            resolved = reviewed.get(hid, False)
        item = {"id": task["task_id"], "status": task["status"], "resolved": resolved,
                **_fields(task, ("goal", "sources_to_check", "next_step", "constraints", "close_reason")),
                "checks": [check(s) for s in checks],
                "requests": [{"id": q["request_id"], "status": q["status"], **_fields(q, (
                    "recipient", "subject", "sent_date", "due_date"))} for q in sorted(qs, key=lambda q: q["request_id"])]}
        if not item.get("next_step"):
            item["next_step"] = next((_text(s["next_step"]) for s in reversed(checks) if s.get("next_step")), "")
        if hyp.get("reopen_conditions"):
            item["reopen_conditions"] = _text(hyp["reopen_conditions"])
        item["rejected"] = hyp.get("status") == "rejected"
        group = "history" if task["status"] in CLOSED or resolved else "active"
        if group == "active":
            item["state"] = _state(case, task, hyp, qs)
        for pid in sorted(targets):
            bundle(pid)[group].append(item)
    for row in searches:
        if row.get("task_id") or row["search_id"] in owned:
            continue
        targets = people(row.get("target_person_ids"))
        if targets and targets <= visible:
            for pid in sorted(targets):
                bundle(pid)["checked"].append(check(row))
    return result
