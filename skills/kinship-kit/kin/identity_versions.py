"""Явный выбор существующего утверждения и адресных документов для пары версий личности."""
from __future__ import annotations

from . import document_links
from .store import Case, KinError, split_ids


def load(case: Case, *, check_pages: bool = True) -> dict[tuple[str, str], dict]:
    site = case.config.get("site", {})
    if not isinstance(site, dict):
        raise KinError("case.json: site должен быть объектом")
    entries = site.get("identity_versions", [])
    if not isinstance(entries, list):
        raise KinError("site.identity_versions: требуется список пар")
    persons, claims = case.index("persons"), case.index("claims")
    result = {}
    for entry in entries:
        prefix = "site.identity_versions"
        if not isinstance(entry, dict) or set(entry) != {"pair", "claim", "documents"}:
            raise KinError(f"{prefix}: нужны только pair, claim, documents")
        pair, cid = entry["pair"], entry["claim"]
        if (not isinstance(pair, list) or len(pair) != 2 or
                any(not isinstance(p, str) or p not in persons or case.resolve_person(p) != p for p in pair) or
                pair[0] == pair[1]):
            raise KinError(f"{prefix}: pair — два разных действующих P-ID")
        key = tuple(sorted(pair))
        if key in result:
            raise KinError(f"{prefix}: повторная пара {key}")
        claim = claims.get(cid) if isinstance(cid, str) else None
        if (not claim or claim["claim_type"] != "identity" or
                not set(pair) <= {case.resolve_person(p) for p in split_ids(claim["subject_person_ids"])} or
                claim["status"] not in {"hypothesis", "unresolved", "contradicted"}):
            raise KinError(f"{prefix}: claim — открытое identity-утверждение об обоих участниках пары")
        documents = entry["documents"]
        if not isinstance(documents, list):
            raise KinError(f"{prefix}: documents — список адресных привязок")
        docs = document_links.parse_entries(case, documents, set(split_ids(claim.get("artifact_ids"))), prefix,
                                           check_pages=check_pages)
        for aid, specs in docs.items():
            path = (case.root / case.index("artifacts")[aid]["file"]).resolve()
            if path.suffix.lower() == ".pdf" and any("pdf_page" not in s for s in specs):
                raise KinError(f"{prefix}: для PDF нужна точная pdf_page")
        result[key] = {"claim": cid, "documents": docs}
    return result
