"""Производные сведения о рождении: варианты собственных C и явно подписанный контекст."""
from __future__ import annotations

from collections import defaultdict

from . import edtf
from .store import Case, KinError, split_ids

PLACE_ROLES = {"birth", "baptism", "registration", "parents-residence", "origin", "related"}


def subjects(case: Case, claim: dict, mentions: dict, *, allowed_roles=frozenset({"child", "subject"})) -> set[str]:
    """Участники собственного события; родители и свидетели не получают дату ребёнка."""
    people = {case.resolve_person(pid) for pid in split_ids(claim["subject_person_ids"])}
    linked = split_ids(claim.get("mention_ids"))
    if not linked:
        return people if len(people) == 1 else set()
    sources = set(split_ids(claim.get("artifact_ids")))
    roles: dict[str, set[str]] = defaultdict(set)
    for mid in linked:
        m = mentions.get(mid, {})
        if (m.get("artifact_id") not in sources or m.get("link_status") not in ("probable", "confirmed")
                or not m.get("person_id")):
            continue
        pid = case.resolve_person(m["person_id"])
        if pid in people:
            roles[pid].add(m.get("role", ""))
    return {pid for pid, values in roles.items() if values and values <= allowed_roles}


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
        raise KinError(f"site.birth_context: {label} — непустая строка без управляющих символов")
    return " ".join(value.split())


def load(case: Case) -> dict:
    site = case.config.get("site", {})
    if not isinstance(site, dict):
        raise KinError("case.json: site должен быть объектом")
    contexts = site.get("birth_context", {})
    if not isinstance(contexts, dict):
        raise KinError("site.birth_context: требуется объект P-ID → контекст")
    persons, claims, mentions = case.index("persons"), case.index("claims"), case.index("mentions")
    result = {}
    for pid, context in contexts.items():
        if pid not in persons or case.resolve_person(pid) != pid or not isinstance(context, dict) or set(context) - {"dates", "place", "ages"}:
            raise KinError("site.birth_context: нужны действующий P-ID и только dates, place, ages")
        parsed = result[pid] = {}

        def claim_for(entry, pid=pid):
            cid = entry.get("claim")
            c = claims.get(cid) if isinstance(cid, str) else None
            if not c or pid not in {case.resolve_person(p) for p in split_ids(c["subject_person_ids"])}:
                raise KinError(f"{pid}: claim контекста должен относиться к этому человеку")
            return c

        dates = context.get("dates", {})
        if not isinstance(dates, dict):
            raise KinError(f"{pid}: dates — объект EDTF → {{claim, note}}")
        parsed["dates"] = {}
        for value, entry in dates.items():
            if not isinstance(entry, dict) or "claim" not in entry or set(entry) - {"claim", "note"}:
                raise KinError(f"{pid}: вариант даты содержит claim и необязательный note")
            c = claim_for(entry)
            if (not value or not edtf.parse(value) or edtf.parse(value) != edtf.parse(c.get("date", "")) or
                    c["claim_type"] != "birth" or pid not in subjects(case, c, mentions)):
                raise KinError(f"{pid}: дата должна совпадать с собственным birth-утверждением, включая точность")
            parsed["dates"][c["date"]] = {"claim": c["claim_id"],
                                      **({"note": _text(entry["note"], "note")} if "note" in entry else {})}
        if "place" in context:
            entry = context["place"]
            if not isinstance(entry, dict) or not {"t", "claim", "role"} <= set(entry) or set(entry) - {"t", "claim", "role", "note"}:
                raise KinError(f"{pid}: place содержит t, claim, role и необязательный note")
            c, value, role = claim_for(entry), _text(entry["t"], "place.t"), entry["role"]
            if not isinstance(role, str) or role not in PLACE_ROLES:
                raise KinError(f"{pid}: неизвестная роль места")
            if role in {"birth", "baptism"} and (c["claim_type"] != role or pid not in subjects(case, c, mentions) or
                                                 value.casefold() != " ".join(c.get("place", "").split()).casefold()):
                raise KinError(f"{pid}: место собственного события должно совпадать с birth/baptism-утверждением")
            parsed["place"] = {"t": value, "claim": c["claim_id"], "role": role,
                               **({"note": _text(entry["note"], "note")} if "note" in entry else {})}
        ages = context.get("ages", [])
        if not isinstance(ages, list):
            raise KinError(f"{pid}: ages — список {{year, claim, text}}")
        parsed["ages"] = []
        for entry in ages:
            if (not isinstance(entry, dict) or set(entry) != {"year", "claim", "text"} or
                    type(entry["year"]) is not int or not 1 <= entry["year"] <= 9999):
                raise KinError(f"{pid}: ages содержит year (1–9999), claim, text")
            c = claim_for(entry)
            parsed["ages"].append({"year": entry["year"], "claim": c["claim_id"], "text": _text(entry["text"], "age.text")})
    return result


def build(pid: str, birth: dict | None, estimate: str, fallback_place: dict, context: dict,
          claims: list, published: dict, own_subjects: dict, lang: str) -> dict:
    """Только опубликованные C; ни статусы, ни выбранные значения в реестре не меняются."""
    live = {c["id"]: c for c in claims if c["lv"] != "rejected"}
    options, places = [], []
    for cid, c in sorted(live.items()):
        raw = published[cid]
        if c["type"] not in {"birth", "baptism"} or pid not in own_subjects.get(cid, set()):
            continue
        if c["type"] == "birth" and raw.get("date"):
            value = raw["date"]
            entry = context.get("dates", {}).get(value, {})
            note = entry.get("note", "") if entry.get("claim") == cid else ""
            options.append({"value": value, "t": edtf.human(value, lang), "y": edtf.sort_year(value),
                            "claim": cid, "lv": c["lv"], "ok": c["lv"] in {"doc1", "doc2"},
                            **({"note": note} if note else {})})
        if raw.get("place"):
            places.append({"t": raw["place"], "role": c["type"], "claim": cid, "lv": c["lv"],
                           "ok": c["type"] == "birth" and c["lv"] in {"doc1", "doc2"},
                           **({"year": edtf.sort_year(raw["date"])} if raw.get("date") else {}),
                           **({"date": edtf.human(raw["date"], lang)}
                              if c["type"] == "baptism" and raw.get("date") else {})})
    if options and birth:
        values = {o["value"] for o in options}
        birth = dict(birth)
        birth["options"] = options
        birth["conflict"] = len(values) > 1
        if len(values) > 1:
            birth["ok"] = False
        if estimate and estimate not in values:
            birth["estimate"] = edtf.human(estimate, lang)
    entry = context.get("place")
    if entry and entry["claim"] in live:
        c = live[entry["claim"]]
        previous = next((p for p in places if p["claim"] == entry["claim"] and p["role"] == entry["role"]), {})
        places = [p for p in places if not (p["claim"] == entry["claim"] and p["role"] == entry["role"])]
        places.append({**previous, **entry, "lv": c["lv"], "ok": entry["role"] == "birth" and c["lv"] in {"doc1", "doc2"}})
    if not places and fallback_place.get("t"):
        places.append({"t": fallback_place["t"], "role": "related", "ok": False})
    ages = [{**entry, "lv": live[entry["claim"]]["lv"]} for entry in context.get("ages", []) if entry["claim"] in live]
    return {"b": birth, "birth_places": places, "ages": ages,
            **({"birth_options": options} if options and not birth else {})}
