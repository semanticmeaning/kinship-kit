"""Явные локаторы документов для C/R. Не меняют доказательность и разрешения источника."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .store import Case, KinError, split_ids


def pdf_pages(path: Path) -> int | None:
    """Необязательный pdfinfo: неизвестное число страниц не считается проверенным."""
    executable = shutil.which("pdfinfo")
    if not executable:
        return None
    try:
        result = subprocess.run([executable, str(path.resolve())], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=5, check=True,
                                env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"^Pages:[ \t]+([0-9]{1,10})[ \t]*$", result.stdout, re.M)
    return int(match[1]) if match and 0 < int(match[1]) <= 2147483647 else None


def load(case: Case) -> dict[str, dict[str, list[dict]]]:
    site = case.config.get("site", {})
    if not isinstance(site, dict):
        raise KinError("case.json: site должен быть объектом")
    links = site.get("document_links", {})
    if not isinstance(links, dict):
        raise KinError("case.json: site.document_links должен быть объектом C/R → список привязок")
    claims, rels = case.index("claims"), case.index("relationships")
    result = {}
    for item, entries in links.items():
        prefix = f"site.document_links.{item}"
        if item in claims:
            allowed = set(split_ids(claims[item].get("artifact_ids")) + split_ids(claims[item].get("contradicting_artifact_ids")))
        elif item in rels:
            rel = rels[item]
            allowed = set(split_ids(rel.get("supporting_artifact_ids")) + split_ids(rel.get("contradicting_artifact_ids")))
            for cid in split_ids(rel.get("claim_ids")):
                allowed.update(split_ids(claims.get(cid, {}).get("artifact_ids")))
                allowed.update(split_ids(claims.get(cid, {}).get("contradicting_artifact_ids")))
        else:
            raise KinError(f"{prefix}: нет такого утверждения C или связи R")
        if not isinstance(entries, list):
            raise KinError(f"{prefix}: требуется список привязок")
        result[item] = parse_entries(case, entries, allowed, prefix)
    return result


def parse_entries(case: Case, entries: list, allowed: set, prefix: str, *, check_pages: bool = True) -> dict:
    """Общая проверка адресных документов C/R и явно выбранной пары версий."""
    artifacts = case.index("artifacts")
    grouped, seen = {}, set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - {"artifact", "pdf_page", "locator", "note"}:
            raise KinError(f"{prefix}: допустимы только artifact, pdf_page, locator, note")
        aid = entry.get("artifact")
        if not isinstance(aid, str) or aid not in allowed or aid not in artifacts:
            raise KinError(f"{prefix}: artifact должен быть источником этой записи (за или против)")
        file = artifacts[aid].get("file", "")
        path = (case.root / file).resolve()
        if not file or case.root / "sources" not in path.parents or not path.is_file():
            raise KinError(f"{prefix}: у {aid} нет доступного файла внутри sources/")
        spec = {}
        if "pdf_page" in entry:
            page = entry["pdf_page"]
            if type(page) is not int or not 1 <= page <= 2147483647:
                raise KinError(f"{prefix}: pdf_page — положительное целое число, не больше 2147483647")
            if path.suffix.lower() != ".pdf":
                raise KinError(f"{prefix}: pdf_page допустима только для файла PDF")
            count = pdf_pages(path) if check_pages else None
            if count is not None and page > count:
                raise KinError(f"{prefix}: pdf_page {page} превышает число страниц PDF ({count})")
            spec["pdf_page"] = page
        for field in ("locator", "note"):
            if field in entry:
                if not isinstance(entry[field], str):
                    raise KinError(f"{prefix}: {field} должен быть строкой")
                value = " ".join(entry[field].split())  # подпись однострочная, без JSON-escape для переноса телефона/имени
                if any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
                    raise KinError(f"{prefix}: управляющие символы в {field} не допускаются")
                if value:
                    spec[field] = value
        key = (aid, spec.get("pdf_page"))
        if key in seen:
            raise KinError(f"{prefix}: повторная привязка одного источника к той же странице")
        seen.add(key)
        grouped.setdefault(aid, []).append(spec)
    return grouped


def for_artifacts(files: dict, links: dict, arts: list[str], item: str, inherited=()) -> list[dict]:
    """Только уже разрешённые файлы. Явная R-привязка приоритетна, иначе наследуем страницы её C."""
    out, seen = [], set()
    for aid in arts:
        if aid not in files:
            continue
        specs = links.get(item, {}).get(aid)
        if specs is None:
            specs = [spec for cid in inherited for spec in links.get(cid, {}).get(aid, [])]
        for spec in specs or [{}]:
            key = (aid, spec.get("pdf_page"), spec.get("locator"), spec.get("note"))
            if key in seen:
                continue
            seen.add(key)
            out.append({"a": aid, "f": files[aid], **spec})
    return out
