"""Явные роли существующих утверждений о боковом родстве; без новых записей реестра."""
from __future__ import annotations

import json

from .store import Case, KinError, split_ids

LEVELS = ["doc2", "doc1", "family", "research", "rejected"]


def connected(a: str, b: str, kind: str, parents: dict[str, set[str]]) -> bool:
    pa, pb = parents.get(a, set()), parents.get(b, set())
    if kind == "sibling":
        return bool(pa & pb)
    branches = pa if kind == "cousin" else {a}
    return any(x != y and parents.get(x, set()) & parents.get(y, set()) for x in branches for y in pb)


def load(case: Case) -> dict[str, list[dict]]:
    site = case.config.get("site", {})
    if not isinstance(site, dict):
        raise KinError("case.json: site должен быть объектом")
    roles = site.get("relation_roles", {})
    if not isinstance(roles, dict):
        raise KinError("site.relation_roles: требуется объект C-ID → список ролей")
    claims, persons, rels = case.index("claims"), case.index("persons"), case.index("relationships")
    result = {}
    for cid, entries in roles.items():
        claim = claims.get(cid)
        if not claim or claim["claim_type"] not in {"sibling", "kinship"} or not isinstance(entries, list):
            raise KinError("site.relation_roles: нужны существующее sibling/kinship-утверждение и список ролей")
        subjects = {case.resolve_person(p) for p in split_ids(claim["subject_person_ids"])}
        seen, result[cid] = set(), []
        for item in entries:
            if (not isinstance(item, dict) or not {"a", "b", "t"} <= set(item) or
                    set(item) - {"a", "b", "t", "rel", "basis"}):
                raise KinError(f"{cid}: роль содержит a, b, t и необязательные rel, basis")
            a, b, t = item["a"], item["b"], item["t"]
            if (not isinstance(a, str) or not isinstance(b, str) or a == b or
                    not {a, b} <= subjects or any(p not in persons or case.resolve_person(p) != p for p in (a, b))):
                raise KinError(f"{cid}: a и b — разные действующие участники утверждения")
            if (t not in ("sibling", "cousin", "kinship") or
                    (claim["claim_type"] == "sibling" and t != "sibling") or
                    ("rel" in item and (t != "kinship" or item["rel"] != "uncle-of"))):
                raise KinError(f"{cid}: поддерживаются sibling, cousin, kinship и rel=uncle-of для kinship")
            key = (t, a, b) if item.get("rel") else (t, *sorted((a, b)))
            if key in seen:
                raise KinError(f"{cid}: повторная роль")
            seen.add(key)
            entry = {"a": a, "b": b, "t": t, **({"rel": item["rel"]} if "rel" in item else {})}
            if "basis" in item:
                basis = item["basis"]
                if (not isinstance(basis, list) or not basis or any(not isinstance(r, str) for r in basis) or
                        len(set(basis)) != len(basis) or (t == "kinship" and not item.get("rel"))):
                    raise KinError(f"{cid}: basis — непустой список разных родительских R-ID для точной степени")
                parents: dict[str, set[str]] = {}
                for rid in basis:
                    r = rels.get(rid)
                    if not r or r["relationship_type"] != "parent-of" or r["status"] in {"rejected", "superseded"}:
                        raise KinError(f"{cid}: отсутствует действующее родительское основание {rid}")
                    parent, child = (case.resolve_person(r[k]) for k in ("person_a_id", "person_b_id"))
                    parents.setdefault(child, set()).add(parent)
                if not connected(a, b, t, parents):
                    raise KinError(f"{cid}: основания не образуют заявленную степень родства")
                entry["basis"] = sorted(basis)
            result[cid].append(entry)
    return result


def edges(roles: dict, claims: dict, published_edges: list, lang: str) -> list[dict]:
    """Использовать только опубликованные основания, после удаления циклов; скрытые пути не восстанавливать."""
    named = {e["id"]: e for e in published_edges if e["t"] == "parent" and e["lv"] != "rejected"}
    result = []
    for cid, entries in roles.items():
        c = claims.get(cid)
        if not c:
            continue
        for entry in entries:
            a, b = entry["a"], entry["b"]
            if not {a, b} <= set(c["subj"]):
                continue
            basis = entry.get("basis", [])
            if any(rid not in named for rid in basis):
                continue
            lv = "research" if c["lv"] in {"hyp", "open"} else c["lv"]
            lv = max([lv] + [named[rid]["lv"] for rid in basis], key=LEVELS.index)
            prefix = (("Derived from parent relationships " if lang == "en" else "Вычислено по родительским связям ") +
                      ", ".join(basis) + ". ") if basis else ""
            sources = [c] + [named[rid] for rid in basis]
            docs = {json.dumps(d, sort_keys=True): d for s in sources for d in s.get("docs", [])}
            result.append({"id": cid, **entry, "lv": lv, "st": c["st"], "claims": [cid],
                           "arts": sorted({aid for s in sources for aid in s.get("arts", [])}),
                           "docs": list(docs.values()), "why": prefix + c["text"], "need": c["next"]})
    return sorted(result, key=lambda e: (LEVELS.index(e["lv"]), e["id"], e["t"], e["a"], e["b"]))


def align_generations(gen: dict, edges: list, root: str | None) -> None:
    """Разместить отдельные семьи по точной роли, не переписывая уже связанную родительскую цепь."""
    groups = {pid: {pid} for pid in gen}

    def join(a, b):
        merged = groups[a] | groups[b]
        for pid in merged:
            groups[pid] = merged

    for e in edges:
        if e["lv"] != "rejected" and (e["t"] in {"parent", "spouse"} or
                                       (e["t"] == "sibling" and e["id"].startswith("R-"))):
            join(e["a"], e["b"])
    for e in sorted(edges, key=lambda e: (LEVELS.index(e["lv"]), e["id"], e["a"], e["b"])):
        if e["lv"] == "rejected" or not (e["t"] in {"sibling", "cousin"} or e.get("rel") == "uncle-of"):
            continue
        a, b = e["a"], e["b"]
        if groups[a] is groups[b]:
            continue  # Несовместимая степень остаётся в панели, не перестраивает именных родителей.
        delta = gen[a] + (1 if e.get("rel") == "uncle-of" else 0) - gen[b]
        moving, shift = (groups[a], -delta) if root in groups[b] else (groups[b], delta)
        for pid in moving:
            gen[pid] += shift
        join(a, b)
