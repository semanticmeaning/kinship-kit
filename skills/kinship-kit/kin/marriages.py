"""Проверка состояний браков и явно принятые косвенные выводы. Реестры не меняются."""
from __future__ import annotations

from collections import defaultdict

from .store import Case, KinError, split_ids


def load(case: Case) -> dict:
    site = case.config.get("site", {})
    if not isinstance(site, dict):
        raise KinError("site должен быть объектом")
    versions = site.get("versions") or {}
    if not isinstance(versions, dict):
        raise KinError("site.versions должен быть объектом")
    persons, rels, claims, arts = (case.index(r) for r in ("persons", "relationships", "claims", "artifacts"))
    spouse = {rid: r for rid, r in rels.items() if r["relationship_type"] == "spouse-of"}

    def person(pid):
        return isinstance(pid, str) and pid in persons and case.resolve_person(pid) == pid

    def pair(r):
        return {case.resolve_person(r["person_a_id"]), case.resolve_person(r["person_b_id"])}

    def ids(value, allowed):
        return (isinstance(value, list) and bool(value) and all(isinstance(x, str) and x in allowed for x in value)
                and len(set(value)) == len(value))

    def text(value):
        if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
            raise KinError("Настройка брака: нужно непустое однострочное пояснение без управляющих символов")
        return value.strip()

    raw_orders = versions.get("marriage_order") or {}
    if not isinstance(raw_orders, dict):
        raise KinError("site.versions.marriage_order: требуется объект P → список супругов")
    orders = {}
    for raw_pid, raw_seq in raw_orders.items():
        if (not isinstance(raw_pid, str) or raw_pid not in persons or not isinstance(raw_seq, list) or
                (raw_seq and not ids(raw_seq, persons))):
            raise KinError("site.versions.marriage_order: нужен список существующих P")
        pid, seq = case.resolve_person(raw_pid), [case.resolve_person(p) for p in raw_seq]
        if (pid in seq or len(set(seq)) != len(seq) or
                (pid in orders and orders[pid] != seq)):
            raise KinError("site.versions.marriage_order: повтор, самоссылка или несовместимый порядок после разрешения alias")
        orders[pid] = seq
    inferences = site.get("marriage_end_inferences", {})
    reviews = site.get("marriage_reviews", {})
    if not isinstance(inferences, dict) or not isinstance(reviews, dict):
        raise KinError("site.marriage_end_inferences и site.marriage_reviews должны быть объектами")
    parsed = {}
    for rid, spec in inferences.items():
        if (rid not in spouse or not isinstance(spec, dict) or
                set(spec) != {"person", "later_spouse", "claim_ids", "basis"}):
            raise KinError("site.marriage_end_inferences: нужны R брака, person, later_spouse, claim_ids, basis")
        pid, later = spec["person"], spec["later_spouse"]
        if (not person(pid) or not person(later) or len(pair(spouse[rid])) != 2 or
                pid not in pair(spouse[rid]) or later in pair(spouse[rid])):
            raise KinError("Косвенный вывод: участник и последующий супруг не соответствуют бракам")
        previous = next(p for p in pair(spouse[rid]) if p != pid)
        seq = orders.get(pid, [])
        if previous not in seq or later not in seq or seq.index(later) != seq.index(previous) + 1:
            raise KinError("Косвенный вывод требует явного порядка: прежний супруг, затем указанный последующий")
        following = [r for r, row in spouse.items() if pair(row) == {pid, later} and
                     row["status"] not in {"rejected", "superseded"}]
        basis = spec["claim_ids"]
        if (len(following) != 1 or not ids(basis, claims) or any(claims[c]["claim_type"] != "marriage" or
                {case.resolve_person(p) for p in split_ids(claims[c]["subject_person_ids"])} != {pid, later} for c in basis)):
            raise KinError("Косвенный вывод: нужны однозначная последующая R и C о браке этой пары")
        parsed[rid] = {**spec, "basis": text(spec["basis"]), "later_marriage": following[0]}
    checked = {}
    for pid, spec in reviews.items():
        if (not person(pid) or not isinstance(spec, dict) or
                set(spec) != {"relationship_ids", "artifact_ids", "text"} or
                not ids(spec["relationship_ids"], spouse) or not ids(spec["artifact_ids"], arts)):
            raise KinError("site.marriage_reviews: нужны участник, relationship_ids, artifact_ids и text")
        relevant = [spouse[r] for r in spec["relationship_ids"]]
        allowed = {a for r in relevant for a in split_ids(r.get("supporting_artifact_ids"))}
        for r in relevant:
            for cid in split_ids(r.get("claim_ids")):
                allowed.update(split_ids(claims.get(cid, {}).get("artifact_ids")))
        if any(pid not in pair(r) for r in relevant) or not set(spec["artifact_ids"]) <= allowed:
            raise KinError("Разбор браков: связи должны относиться к участнику, источники — к этим связям")
        checked[pid] = {**spec, "text": text(spec["text"])}
    return {"orders": orders, "inferences": parsed, "reviews": checked}


def build(case: Case, edges: list, claims: dict, sources: dict, visible: set) -> tuple[list, dict]:
    """Только опубликованные основания. Direct end уже выбран прежним общим валидатором."""
    cfg = load(case)
    spouses = {e["id"]: e for e in edges if e["t"] == "spouse" and e["lv"] != "rejected"}
    raw_rels, raw_claims = case.index("relationships"), case.index("claims")

    def safe_claim(cid):
        return (cid in claims and claims[cid]["lv"] != "rejected" and
                set(split_ids(raw_claims[cid].get("artifact_ids"))) <= sources.keys())

    def safe_edge(rid):
        raw = raw_rels.get(rid, {})
        return (rid in spouses and all(safe_claim(c) for c in split_ids(raw.get("claim_ids"))) and
                set(split_ids(raw.get("supporting_artifact_ids"))) <= sources.keys())

    for pid, seq in cfg["orders"].items():
        if pid not in visible or any(p not in visible or not any({e["a"], e["b"]} == {pid, p}
                for e in spouses.values()) for p in seq):
            continue
        for e in spouses.values():
            if pid in (e["a"], e["b"]):
                partner = e["b"] if e["a"] == pid else e["a"]
                if partner in seq:
                    e.setdefault("marriage_order", {})[pid] = seq.index(partner) + 1
    for rid, spec in cfg["inferences"].items():
        later = spec["later_marriage"]
        if not safe_edge(rid) or not safe_edge(later) or any(not safe_claim(c) for c in spec["claim_ids"]):
            continue
        e = spouses[rid]
        if not e.get("end"):
            e["end"] = {"kind": "widow", "who": spec["person"], "inferred": True, "lv": "research",
                        "claims": spec["claim_ids"], "text": spec["basis"], "later_marriage": later}
    reviews = {pid: spec for pid, spec in cfg["reviews"].items() if pid in visible and
               all(safe_edge(r) for r in spec["relationship_ids"]) and set(spec["artifact_ids"]) <= sources.keys()}
    by_person = defaultdict(list)
    for e in spouses.values():
        e["marriage_state"] = e["end"]["kind"] if e.get("end") else "active"
        for pid in (e["a"], e["b"]):
            by_person[pid].append(e)
    conflicts = []
    for pid, rows in sorted(by_person.items()):
        active = [e for e in rows if not e.get("end")]
        partners = {e["b"] if e["a"] == pid else e["a"] for e in active}
        earlier = any(e.get("marriage_order", {}).get(pid, 0) and any(
            r.get("marriage_order", {}).get(pid, 0) > e["marriage_order"][pid] for r in rows) for e in active)
        if len(partners) > 1 or earlier:
            conflicts.append({"person": pid, "marriages": [e["id"] for e in active],
                              **({"review": reviews[pid]} if pid in reviews else {})})
    return conflicts, reviews
