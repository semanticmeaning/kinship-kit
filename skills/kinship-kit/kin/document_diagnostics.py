"""Диагностика пар C/R–A. Только чтение, без назначения привязок и оценки доказательности."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import stat
from pathlib import Path

from . import document_links, identity_versions
from .store import Case, KinError, split_ids

SCHEMA = "kinship-kit.document-report.v1"
ITEM = re.compile(r"[CR]-\d{4,}")
ARTIFACT = re.compile(r"A-\d{4,}")


def _read_json(path: Path):
    try:
        raw = path.read_bytes()
        return json.loads(raw), hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, UnicodeError) as exc:
        raise KinError("Не удалось прочитать JSON отчёта или экспорта") from exc


def _pdf(path: Path, specs: list[dict]) -> list[str]:
    if path.suffix.lower() != ".pdf":
        return []
    count = document_links.pdf_pages(path)
    pages = [s.get("pdf_page") for s in specs] or [None]
    reasons = []
    if count is None:
        reasons.append("pdf-page-unverified")
    if any(p is None for p in pages) and (count is None or count > 1):
        reasons.append("pdf-page-unbound")
    if count is not None and any(p is not None and p > count for p in pages):
        reasons.append("pdf-page-out-of-range")
    return reasons


def registry(case: Case) -> tuple[list[dict], list[dict], int]:
    """Включает опровержения и источники C, на которые ссылается R."""
    artifacts, claims, rels = (case.index(r) for r in ("artifacts", "claims", "relationships"))
    site = case.config.get("site", {})
    links = site.get("document_links", {}) if isinstance(site, dict) else None
    if not isinstance(links, dict):
        raise KinError("site.document_links: требуется объект")
    parsed, issues, invalid = {}, [], {}
    for iid, entries in links.items():
        row = claims.get(iid, rels.get(iid))
        if row is None:
            raise KinError("site.document_links: неизвестный C/R")
        allowed = set(split_ids(row.get("artifact_ids", row.get("supporting_artifact_ids"))))
        for cid in split_ids(row.get("claim_ids")):
            allowed.update(split_ids(claims.get(cid, {}).get("artifact_ids")))
        parsed[iid] = {}
        groups: dict[str, list] = {}
        if not isinstance(entries, list):
            invalid[iid] = {None}
        else:
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("artifact"), str):
                    invalid.setdefault(iid, set()).add(None)
                else:
                    groups.setdefault(entry["artifact"], []).append(entry)
        for aid, group in groups.items():
            try:
                parsed[iid].update(document_links.parse_entries(case, group, allowed, iid, check_pages=False))
            except KinError:
                invalid.setdefault(iid, set()).add(aid)
        if iid in invalid:
            issues.append({"item_id": iid, "reason": "invalid-binding"})
    pairs, examined = [], 0

    def bad_binding(iid, aid):
        return bool({None, aid} & invalid.get(iid, set()))

    for iid, row in {**claims, **rels}.items():
        roles: dict[str, set] = {}
        for field, role in (("artifact_ids", "supporting"), ("supporting_artifact_ids", "supporting"),
                            ("contradicting_artifact_ids", "contradicting")):
            for aid in split_ids(row.get(field)):
                roles.setdefault(aid, set()).add(role)
        inherited = split_ids(row.get("claim_ids"))
        for cid in inherited:
            claim = claims.get(cid, {})
            for field, role in (("artifact_ids", "inherited-supporting"),
                                ("contradicting_artifact_ids", "inherited-contradicting")):
                for aid in split_ids(claim.get(field)):
                    roles.setdefault(aid, set()).add(role)
        for aid, source_roles in roles.items():
            examined += 1
            reasons = []
            explicit = parsed.get(iid, {}).get(aid)
            source = artifacts.get(aid)
            if source is None:
                reasons.append("source-missing")
            elif source.get("kind") not in {"family-oral", "family-tree"}:
                file = source.get("file", "")
                path = (case.root / file).resolve()
                if not file:
                    reasons.append("external-only" if source.get("url") else "no-local-file")
                elif case.root / "sources" not in path.parents or not path.is_file():
                    reasons.append("source-file-missing")
                else:
                    specs = explicit
                    if specs is None:
                        specs = [s for cid in inherited for s in parsed.get(cid, {}).get(aid, [])]
                    reasons.extend(_pdf(path, specs))
            if bad_binding(iid, aid) or (explicit is None and any(bad_binding(cid, aid) for cid in inherited)):
                reasons.append("invalid-binding")
            if reasons:
                pairs.append({"item_id": iid, "artifact_id": aid, "reasons": sorted(set(reasons)),
                              "source_roles": sorted(source_roles)})
    # У пары версий личности свой выбор документов, независимо от общей строки C.
    try:
        identity = identity_versions.load(case, check_pages=False)
    except KinError:
        identity = {}
        issues.append({"reason": "invalid-identity-binding"})
    by_key = {(p["item_id"], p["artifact_id"]): p for p in pairs}
    for binding in identity.values():
        for aid, specs in binding["documents"].items():
            reasons = _pdf((case.root / artifacts[aid]["file"]).resolve(), specs)
            if reasons:
                key = binding["claim"], aid
                pair = by_key.setdefault(key, {"item_id": key[0], "artifact_id": aid,
                                               "source_roles": ["supporting"], "reasons": []})
                pair["reasons"] = sorted(set(pair["reasons"] + reasons))
    return list(by_key.values()), issues, examined


def _filename(value) -> bool:
    return (isinstance(value, str) and value not in {"", ".", ".."} and
            not any(c in value for c in "/\\:") and not any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value))


def published(path: Path, profile: str) -> tuple[list[dict], dict, int]:
    """Только фактический tree.json и файлы рядом. Реестры дела не читаются."""
    data, digest = _read_json(path)
    if not isinstance(data, dict):
        raise KinError("Некорректный экспорт сайта")
    meta, arts = data.get("meta"), data.get("arts")
    if (not isinstance(meta, dict) or meta.get("profile") != profile or
            not isinstance(meta.get("schema"), str) or not meta["schema"].startswith("kinship-kit ") or
            not isinstance(arts, dict) or not isinstance(data.get("claims"), list) or
            not isinstance(data.get("edges"), list)):
        raise KinError("Некорректный экспорт сайта или другой профиль")
    root = path.resolve().parent
    for aid, art in arts.items():
        if (not ARTIFACT.fullmatch(aid) or not isinstance(art, dict) or not isinstance(art.get("type"), str) or
                not isinstance(art.get("files"), list) or any(not isinstance(f, dict) or
                not _filename(f.get("n")) for f in art["files"])):
            raise KinError("Некорректные файлы источника в экспорте")
    problems, examined = {}, set()
    for row in data["claims"] + data["edges"]:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str) or
                not ITEM.fullmatch(row["id"]) or not isinstance(row.get("arts"), list) or
                any(not isinstance(a, str) or a not in arts for a in row["arts"]) or
                not isinstance(row.get("docs"), list)):
            raise KinError("Некорректные C/R в экспорте")
        grouped: dict[str, list] = {}
        for doc in row["docs"]:
            if (not isinstance(doc, dict) or not isinstance(doc.get("a"), str) or doc["a"] not in row["arts"] or
                    not isinstance(doc.get("f"), list) or not doc["f"] or
                    any(not _filename(f) for f in doc["f"]) or
                    ("pdf_page" in doc and (type(doc["pdf_page"]) is not int or
                                            not 1 <= doc["pdf_page"] <= 2147483647))):
                raise KinError("Некорректная адресная привязка в экспорте")
            names = {f["n"] for f in arts[doc["a"]]["files"]}
            if not set(doc["f"]) <= names:
                raise KinError("Привязка ссылается на файл вне манифеста источника")
            grouped.setdefault(doc["a"], []).append(doc)
        for aid in row["arts"]:
            key = row["id"], aid
            examined.add(key)
            art, specs = arts[aid], grouped.get(aid, [])
            reasons = set()
            if art.get("type") not in {"family-oral", "family-tree"}:
                names = [f["n"] for f in art["files"]]
                if not names:
                    reasons.add("file-not-published")
                elif not specs:
                    reasons.add("document-link-missing")
                for name in names:
                    base = root / "docs" / aid
                    for part in (root / "docs", base, base / name):
                        try:
                            info = part.lstat()
                        except FileNotFoundError:
                            continue
                        if (stat.S_ISLNK(info.st_mode) or
                                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                            raise KinError("Файл документа выходит за пределы экспорта")
                    file = (base / name).resolve()
                    if not file.is_relative_to(root):
                        raise KinError("Файл документа выходит за пределы экспорта")
                    if not file.is_file():
                        reasons.add("published-file-missing")
                    else:
                        selected = [s for s in specs if name in s["f"]]
                        if selected:
                            if file.suffix.lower() != ".pdf" and any("pdf_page" in s for s in selected):
                                reasons.add("invalid-binding")
                            reasons.update(_pdf(file, selected))
            if reasons:
                problems.setdefault(key, set()).update(reasons)
    pairs = [{"item_id": i, "artifact_id": a, "reasons": sorted(reasons)}
             for (i, a), reasons in sorted(problems.items())]
    provenance = {"sha256": digest, "schema": meta["schema"], "profile": profile,
                  "version": meta.get("version"), "commit": meta.get("change")}
    return pairs, provenance, len(examined)


def _categories(path: Path) -> dict:
    result = {}
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not {"item_id", "artifact_id", "category"} <= set(reader.fieldnames or []):
                raise KinError("Категории: нужны item_id, artifact_id, category")
            for row in reader:
                iid, aid, category = (str(row.get(k) or "").strip() for k in ("item_id", "artifact_id", "category"))
                key = iid, aid
                if (not ITEM.fullmatch(iid) or not ARTIFACT.fullmatch(aid) or not category or
                        (key in result and result[key] != category)):
                    raise KinError("Категории: неверная строка или противоречащий повтор")
                result[key] = category
    except (OSError, UnicodeError, csv.Error) as exc:
        raise KinError("Не удалось прочитать CSV категорий") from exc
    return result


def report(case: Case, *, scope="registry", profile="public", export: Path | None = None,
           categories: Path | None = None, compare: Path | None = None) -> dict:
    if scope not in {"registry", "published"} or profile not in {"public", "private"}:
        raise KinError("Неизвестная область или профиль отчёта")
    if export is not None and scope != "published":
        raise KinError("--export допустим только с --scope published")
    out = {"schema": SCHEMA, "case_id": case.config["case_id"], "scope": scope,
           "profile": profile if scope == "published" else None}
    if scope == "registry":
        pairs, issues, examined = registry(case)
        out["issues"] = issues
    else:
        pairs, provenance, examined = published(export or case.root / "site" / profile / "tree.json", profile)
        out["export"] = provenance
    if categories:
        labels = _categories(categories)
        for pair in pairs:
            key = pair["item_id"], pair["artifact_id"]
            if key in labels:
                pair["category"] = labels[key]
    out.update(examined_pairs=examined, count=len(pairs), pairs=sorted(pairs, key=lambda p: (p["item_id"], p["artifact_id"])))
    if compare:
        before, _ = _read_json(compare)
        if (not isinstance(before, dict) or any(before.get(k) != out[k] for k in ("schema", "case_id", "scope", "profile"))
                or not isinstance(before.get("pairs"), list)):
            raise KinError("Сравнение требует отчёта того же дела, области, профиля и версии формата")
        old = set()
        for pair in before["pairs"]:
            if (not isinstance(pair, dict) or not isinstance(pair.get("item_id"), str) or
                    not ITEM.fullmatch(pair["item_id"]) or not isinstance(pair.get("artifact_id"), str) or
                    not ARTIFACT.fullmatch(pair["artifact_id"]) or not isinstance(pair.get("reasons"), list) or
                    not pair["reasons"] or any(not isinstance(r, str) for r in pair["reasons"])):
                raise KinError("Некорректные пары в предыдущем отчёте")
            key = pair["item_id"], pair["artifact_id"]
            if key in old:
                raise KinError("Повторная пара в предыдущем отчёте")
            old.add(key)
        current = {(p["item_id"], p["artifact_id"]) for p in pairs}
        out["comparison"] = {name: [{"item_id": i, "artifact_id": a} for i, a in sorted(keys)]
                             for name, keys in (("added", current - old), ("removed", old - current))}
    return out
