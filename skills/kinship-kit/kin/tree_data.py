"""Данные сайта-схемы (tree.json) в формате страницы kin/web/index.html.

Строятся ТОЛЬКО из публикационного набора (publish.build: фильтр приватности уже применён) и сведений о тех же
видимых записях. Уровни доказанности (lv), прямая линия, колена, линии поиска, семьи по фамилии при рождении,
документы к фактам (файлы источников: в private — все, в public — только scan_publication=allow), внешние ссылки.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from . import __version__, birth_context, document_links, edtf, feedback, identity_versions, marriages, relation_roles, site
from .store import Case, split_ids

FAMILY_KINDS = {"family-oral", "family-tree", "letter", "photo"}
DOC_KINDS = {".jpg": "img", ".jpeg": "img", ".png": "img", ".webp": "img", ".gif": "img", ".pdf": "pdf",
             ".txt": "txt", ".json": "txt", ".md": "txt"}
# активное содержимое (сохранённые веб-страницы, SVG, XML) не публикуется как есть: на сайте оно выполнилось бы от имени сайта —
# выкладывается текстом (.txt), просмотрщик показывает исходный код
ACTIVE = {".html", ".htm", ".xhtml", ".shtml", ".svg", ".svgz", ".xml", ".xsl", ".xslt", ".js", ".mjs", ".css"}
REL_T = {"parent-of": "parent", "spouse-of": "spouse", "sibling-of": "sibling", "other": "kinship"}
CLAIM_T = {"parentage": "parent", "sibling": "sibling", "kinship": "kinship", "identity": "identity"}
CAND = {"candidate", "hypothesis", "unlikely"}
GEN_NAME_EN = {-1: "Parents", -2: "Grandparents", -3: "Great-grandparents", -4: "2× great-grandparents",
               1: "Children", 2: "Grandchildren", 3: "Great-grandchildren"}
GEN_NAME = {-1: "Родители", -2: "Деды и бабушки", -3: "Прадеды", -4: "Прапрадеды", 1: "Дети", 2: "Внуки", 3: "Правнуки"}
PALETTE = ["#c2410c", "#1d4ed8", "#7c3aed", "#0f766e", "#b91c1c", "#15803d", "#a16207", "#be185d", "#0369a1",
           "#4d7c0f", "#92400e", "#0e7490"]
PATR = re.compile(r"(ович|евич|ьич|овна|евна|ична|инична)$")
SURN = re.compile(r"(ов|ев|ёв|ин|ын|ский|цкий|ова|ева|ёва|ина|ына|ская|цкая|енко|ко|ук|юк|их|ых|ич|ный|ная)$")


def clean_name(label: str) -> str:
    """Имя для схемы: без пометок в скобках (девичью «(Сомова)» оставить) и без пояснения после « — » или запятой."""
    s = re.split(r"\s+—\s+", label)[0].split(",")[0]
    s = re.sub(r"\s*\((?=[а-яёa-z\d])[^)]*\)", "", s)
    return re.sub(r"\s+", " ", s).strip()


def norm(s: str, aliases: dict) -> str:
    s = (s or "").lower().replace("ё", "е")
    for a, b in aliases.items():
        s = s.replace(a, b)
    return re.sub(r"[^\w\s-]", " ", s)


def _date(value: str, ok: bool, conflict: bool, lang: str) -> dict | None:
    if not value:
        return None
    a, b = edtf.years(value)
    d = edtf.parse(value) or {}
    approx = bool(d.get("interval")) or bool((d.get("start") or {}).get("approx")) or bool((d.get("start") or {}).get("uncertain"))
    t = edtf.human(value, lang)
    return {"t": t, "y": a or b, "approx": approx, "conflict": conflict, "raw": t, "ok": ok}


_birth_subjects = birth_context.subjects


def _birth_field_claim(person: str, field: str, value: str, claims: list, raw: dict, subjects: dict) -> str | None:
    """Основание подтверждает именно показанное значение, включая точность и неопределённость даты."""
    if not value:
        return None
    normalize = edtf.parse if field == "date" else lambda text: " ".join(text.split()).casefold()
    wanted = normalize(value)
    for c in claims:
        if c["type"] != "birth" or c["lv"] not in ("doc1", "doc2") or person not in subjects.get(c["id"], set()):
            continue
        expected = raw[c["id"]].get(field, "")
        if expected and wanted and wanted == normalize(expected):
            return c["id"]
    return None


def _marriage_endings(edges: list, claims: dict) -> None:
    """Отвергнутое не меняет брак; уровень окончания не выше связи или своего основания."""
    by_pair = defaultdict(list)
    for c in claims.values():
        if c["type"] in ("divorce", "widowhood") and c["lv"] != "rejected" and len(set(c["subj"])) == 2:
            by_pair[frozenset(c["subj"])].append(c)
    for edge in edges:
        if edge["t"] != "spouse" or edge["lv"] == "rejected":
            continue
        available = by_pair.get(frozenset((edge["a"], edge["b"])), [])
        known = [c for c in available if c["lv"] in ("doc1", "doc2", "family")]
        choices = known or available
        if not choices or (not known and len({c["type"] for c in choices}) > 1):
            continue  # конкурирующие предположения не разрешаются порядком строк
        # После установленного развода смерть бывшего супруга не превращает развод во вдовство.
        divorces = [c for c in known if c["type"] == "divorce"]
        claim = min(divorces or choices, key=lambda c: (-STRENGTH.get(c["lv"], 0), c["id"]))
        level = claim["lv"] if claim["lv"] in ("doc1", "doc2", "family") else "research"
        level = min((edge["lv"], level), key=lambda lv: STRENGTH.get(lv, 0))
        edge["end"] = {"kind": "divorce" if claim["type"] == "divorce" else "widow",
                       "claim": claim["id"], "text": claim["text"], "lv": level}


def _git_change(case: Case, public: bool) -> tuple[str, dict | None]:
    def git(*args):
        r = subprocess.run(["git", "-C", str(case.root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
        return r.stdout.strip() if r.returncode == 0 else ""
    log = git("log", "-1", "--format=%h%x1f%cI%x1f%s%x1f%B", "--", "registry", "case.json")
    if not log:
        return f"kinship-kit {__version__}", None
    commit, date, subject, body = (log.split("\x1f") + ["", "", "", ""])[:4]
    chats = re.findall(r"^Чат:\s*(.+?)\s*$", body, re.M)
    change = {"commit": commit, "date": date, "subject": "" if public else subject, "chat": chats[-1] if chats else ""}
    return f"kinship-kit {__version__}", change


DEFAULT_LINE_COLOR = "#8a7f6d"


def _color(value) -> str:
    """Цвет линии — только #hex: case.json можно править вручную, а значение попадает в атрибут style страницы."""
    return value if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{3,8}", value) else DEFAULT_LINE_COLOR


STRENGTH = {"research": 0, "open": 0, "hyp": 0, "family": 1, "doc1": 2, "doc2": 3}


def _break_parent_cycles(edges: list) -> None:
    """Круг в связях «родитель» (человек — свой предок) вешал раскладку страницы: самое слабое звено круга
    не рисуется, с предупреждением при сборке. Обычно круг — ошибка данных или гипотеза, противоречащая документу."""
    while True:
        kids_of = defaultdict(list)
        for e in edges:
            if e["t"] == "parent" and e["lv"] != "rejected":
                kids_of[e["a"]].append(e)
        color, cyc = {}, None
        for start in sorted(kids_of):
            if start in color:
                continue
            stack, path = [(start, iter(kids_of[start]))], []
            color[start] = 1
            while stack and not cyc:
                node, it = stack[-1]
                e = next(it, None)
                if e is None:
                    color[node] = 2
                    stack.pop()
                    if path:
                        path.pop()
                    continue
                if color.get(e["b"]) == 1:
                    i = next(k for k, x in enumerate(path) if x["a"] == e["b"]) if any(x["a"] == e["b"] for x in path) else len(path)
                    cyc = path[i:] + [e]
                elif e["b"] not in color:
                    color[e["b"]] = 1
                    stack.append((e["b"], iter(kids_of[e["b"]])))
                    path.append(e)
            if cyc:
                break
        if not cyc:
            return
        weak = min(cyc, key=lambda e: (STRENGTH.get(e["lv"], 0), e["id"]))
        _warn(f"круг в связях «родитель» {' → '.join([cyc[0]['a']] + [e['b'] for e in cyc])}; "
              f"не рисуется {weak['id']} ({weak['a']} → {weak['b']})")
        edges.remove(weak)


def _settle_generations(gen: dict, edges: list, root: str | None) -> None:
    """Ребёнок строго ниже родителя, супруги в одном колене. Конфликт путей решается сдвигом вниз;
    корень и его предки неподвижны."""
    rel = [e for e in edges if e["lv"] != "rejected" and e["t"] in ("parent", "spouse") and e["a"] in gen and e["b"] in gen]
    fixed, stack = set(), [root] if root in gen else []
    while stack:
        x = stack.pop()
        if x not in fixed:
            fixed.add(x)
            stack += [e["a"] for e in rel if e["t"] == "parent" and e["b"] == x]
    for _ in range(len(gen) + 10):
        moved = 0
        for e in rel:
            a, b = e["a"], e["b"]
            if e["t"] == "parent":
                if gen[b] < gen[a] + 1:
                    if b not in fixed:
                        gen[b] = gen[a] + 1
                        moved += 1
                    elif a not in fixed:
                        gen[a] = gen[b] - 1
                        moved += 1
            elif gen[a] != gen[b]:
                lo = max(gen[a], gen[b])
                for x in (a, b):
                    if gen[x] != lo and x not in fixed:
                        gen[x] = lo
                        moved += 1
        if not moved:
            return
    _warn("колена не согласованы (родитель, ребёнок, супруги) — проверьте круг в связях")


PHOTO_KINDS = {".jpg", ".jpeg", ".png", ".webp"}
POT_ID = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,40}$")


def _warn(text: str) -> None:
    print(f"предупреждение: {text}", file=sys.stderr)


def _stories(case: Case, visible: set, public: bool, h) -> dict:
    """Рассказы: stories/P-….md в папке дела (абзацы через пустую строку; необязательная шапка --- … ---).
    В публичную версию — только по решению автора (privacy.public_stories=allow); утечки ловит проверка сборки."""
    out = {}
    if public and case.config.get("privacy", {}).get("public_stories") != "allow":
        return out
    for f in sorted((case.root / "stories").glob("P-*.md")):
        raw = f.read_text(encoding="utf-8")
        h.update(raw.encode())
        m = re.match(r"^---\n(.*?)\n---\n", raw, re.S)
        head, body = (m.group(1), raw[m.end():]) if m else ("", raw)
        m = re.search(r"person_id:\s*(P-\d+)", head)
        pid = case.resolve_person(m.group(1) if m else f.stem)
        paras = [re.sub(r"\s*\n\s*", " ", t).strip() for t in re.split(r"\n\s*\n", body) if t.strip()]
        if pid in visible and paras:
            out[pid] = paras
    return out


def _portraits(case: Case, visible: set, public: bool, reg_arts: dict, manifest: list) -> dict:
    """Портреты: case.json → site.portraits {"P-…": {"artifact": "A-…", "crop": "x0,y0,x1,y1"}} (доли кадра, лицо).
    Файл — источник дела (фото); в публичной версии — только при scan_publication=allow, как и документы."""
    out = {}
    for pid0, spec in sorted((case.config.get("site", {}).get("portraits") or {}).items()):
        pid = case.resolve_person(pid0)
        spec = spec if isinstance(spec, dict) else {}
        aid, a = spec.get("artifact", ""), reg_arts.get(spec.get("artifact", ""), {})
        f = (case.root / a["file"]).resolve() if a.get("file") else None
        if pid not in visible:
            continue
        if not f or case.root / "sources" not in f.parents or not f.is_file() or f.suffix.lower() not in PHOTO_KINDS:
            _warn(f"site.portraits {pid0}: {aid or '—'} — нужен источник-изображение (jpg, png, webp) из sources/")
            continue
        if public and a.get("scan_publication") != "allow":
            continue
        crop = None
        if spec.get("crop"):
            try:
                crop = [float(x) for x in str(spec["crop"]).split(",")]
                assert len(crop) == 4 and 0 <= crop[0] < crop[2] <= 1 and 0 <= crop[1] < crop[3] <= 1
            except (ValueError, AssertionError):
                _warn(f"site.portraits {pid0}: crop — «x0,y0,x1,y1» в долях кадра (0…1)")
                crop = None
        name = f"photos/{aid}{f.suffix.lower()}"
        if (f, name) not in manifest:
            manifest.append((f, name))
        out[pid] = {"f": name, "crop": crop}
    return out


def _versions(case: Case, visible: set) -> dict:
    """Рамки версий: case.json → site.versions {version_groups, marriage_order, rank} (решение автора).
    Группа, где есть невидимый в этой версии человек, не выводится целиком — скрытые не раскрываются через рамки."""
    cfg = case.config.get("site", {}).get("versions") or {}
    seen = lambda ids: all(case.resolve_person(i) in visible for i in ids)  # noqa: E731
    groups = []
    for g in cfg.get("version_groups") or []:
        try:
            members = [i for v in g["versions"] for i in v]
            pot = g.get("pot")
            if pot:
                assert POT_ID.match(pot["id"]) and pot["of"] in members and pot.get("sex", "U") in ("M", "F", "U")
                pot = {"id": pot["id"], "of": pot["of"], "sex": pot.get("sex", "U"), "role": str(pot.get("role", ""))[:20]}
            real = [i for i in members if not (pot and i == pot["id"])]
            ids = list(g["slot"]) + real + list(g.get("after") or [])
        except (KeyError, TypeError, AssertionError):
            _warn("site.versions: группа версий не разобрана — нужны slot, versions, необязательно pot {id, of, sex, role} и after")
            continue
        missing = [i for i in ids if i not in case.index("persons")]
        if missing:
            _warn(f"site.versions: нет людей {', '.join(missing)}")
            continue
        if seen(ids):
            groups.append({"slot": list(g["slot"]), "versions": [list(v) for v in g["versions"]],
                           **({"pot": pot} if pot else {}), "after": list(g.get("after") or [])})
    order = {case.resolve_person(k): [case.resolve_person(x) for x in v if case.resolve_person(x) in visible]
             for k, v in (cfg.get("marriage_order") or {}).items() if case.resolve_person(k) in visible and isinstance(v, list)}
    rank = {k: int(v) for k, v in (cfg.get("rank") or {}).items()
            if case.resolve_person(k) in visible and isinstance(v, int) and 0 <= v <= 3}
    return {"groups": groups, "marriage_order": order, "rank": rank}


def build(case: Case, profile: str, pub: dict) -> tuple[dict, list[tuple[Path, str]]]:
    """(tree.json, [(файл источника, путь в сайте)]). pub — результат publish.build (уже отфильтрован)."""
    links = document_links.load(case)
    pair_links = identity_versions.load(case)
    roles = relation_roles.load(case)
    birth_contexts = birth_context.load(case)
    public = profile == "public"
    lang = case.config.get("language", "ru")
    reg_persons = case.index("persons")
    reg_claims = case.index("claims")
    reg_arts = case.index("artifacts")
    aliases = {k.lower(): v.lower() for k, v in (case.config.get("site", {}).get("search_aliases") or {}).items()}
    visible = {p["id"] for p in pub["persons"]}
    pmap = {p["id"]: p for p in pub["persons"]}
    sources = {s["id"]: s for s in pub["sources"]}

    # --- файлы источников, доступные в этом профиле
    files_of, manifest = {}, []
    for aid in sources:
        a = reg_arts.get(aid, {})
        f = a.get("file", "")
        if not f or (public and a.get("scan_publication") != "allow") or a.get("kind") == "family-tree":
            continue
        p = (case.root / f).resolve()
        if case.root / "sources" not in p.parents or not p.is_file():
            continue
        name = re.sub(r"^A-\d+__", "", p.name)
        if p.suffix.lower() in ACTIVE or p.suffix.lower() not in DOC_KINDS:
            name += ".txt"  # только как текст
        files_of[aid] = [name]
        manifest.append((p, f"docs/{aid}/{name}"))

    def fam_src(aid):
        return sources.get(aid, {}).get("kind") in FAMILY_KINDS

    def has_doc(arts):
        return any(a in sources and not fam_src(a) for a in arts)

    opposing = {c['id']: set(c.get('against', [])) for c in pub['claims']}
    for r in pub['relationships']:
        opposing[r['id']] = set(split_ids(case.index('relationships')[r['id']].get('contradicting_artifact_ids')))
        for cid in r['claims']:
            opposing[r['id']].update(opposing.get(cid, set()))

    def docs_for(arts, item, inherited=()):
        against = opposing.get(item, set())
        result = document_links.for_artifacts(files_of, links, list(dict.fromkeys([*arts, *sorted(against)])), item, inherited)
        return [{**d, 'role': 'supporting+contradicting' if d['a'] in against and d['a'] in arts else
                 'contradicting' if d['a'] in against else 'supporting'} for d in result]

    # --- утверждения
    claims, by_person = {}, defaultdict(list)
    for c in pub["claims"]:
        st, arts = c["status"], c["sources"]
        lv = ("rejected" if st in ("rejected", "superseded") else "open" if st in ("contradicted", "unresolved")
              else "hyp" if st == "hypothesis" else "family" if not has_doc(arts)
              else "doc2" if st in ("corroborated", "strongly-corroborated") else "doc1")
        claims[c["id"]] = {"id": c["id"], "text": c["statement"], "type": c["type"], "st": st, "lv": lv, "subj": c["subjects"],
                           "next": "" if public else reg_claims.get(c["id"], {}).get("next_action", ""),  # планы — не для публики
                           "why": c.get("rationale", ""),
                           "arts": arts, "against": list(c.get("against", [])),
                           "externalArts": list(dict.fromkeys([*arts, *c.get("against", [])])), "docs": docs_for(arts, c["id"])}
        for s in c["subjects"]:
            by_person[s].append(c["id"])

    # --- связи
    edges, seen = [], set()

    def add_edge(e):
        key = (e["t"], *sorted((e["a"], e["b"])))
        if key in seen or e["a"] not in visible or e["b"] not in visible or e["a"] == e["b"]:
            return
        seen.add(key)
        edges.append(e)

    def need_for(cids, a, b):
        for cid in cids:
            if claims.get(cid, {}).get("next"):
                return claims[cid]["next"]
        for cid in by_person[a]:
            c = claims[cid]
            if c["lv"] in ("hyp", "open") and {a, b} <= set(c["subj"]) and c["next"]:
                return c["next"]
        return ""

    cand = lambda pid: reg_persons.get(pid, {}).get("status") in CAND  # noqa: E731
    for r in pub["relationships"]:
        t = REL_T.get(r["type"])
        arts = list(dict.fromkeys(r["sources"] + [a for cid in r["claims"] for a in claims.get(cid, {}).get("arts", [])]))
        st = r["status"]
        lv = ("rejected" if st in ("rejected", "superseded") else
              "research" if st in ("hypothesis", "contradicted", "unresolved") or cand(r["a"]) or cand(r["b"]) else
              "family" if not has_doc(arts) else "doc2" if st in ("corroborated", "strongly-corroborated") else "doc1")
        e = {"id": r["id"], "a": r["a"], "b": r["b"], "t": t, "lv": lv, "st": st, "claims": r["claims"], "arts": arts,
             "why": r.get("rationale", ""), "against": sorted(opposing.get(r["id"], set())),
             "externalArts": list(dict.fromkeys([*arts, *sorted(opposing.get(r["id"], set()))])),
             "docs": docs_for(arts, r["id"], r["claims"])}
        if lv in ("research", "rejected"):
            e["need"] = need_for(r["claims"], r["a"], r["b"])
        if lv == "rejected":
            e["reason"] = r.get("rationale", "")
        add_edge(e)
    def year(pid):
        return edtf.sort_year(pmap[pid]["birth"]) if pid in pmap else None

    def given(pid):
        """Имя и отчество из «Фамилия Имя Отчество» — для пар «одно лицо»."""
        words = re.findall(r"[А-Яа-яЁёA-Za-z]{2,}", clean_name(pmap[pid]["label"]))
        return {w.lower().replace("ё", "е") for w in words[1:]}

    def sex(pid):
        return reg_persons.get(pid, {}).get("sex", "u") or "u"

    def claim_pairs(t, s):
        """Пары для линий из утверждения. В parentage первый — родитель; пара рисуется, только если родитель старше
        на 12+ лет (когда оба года известны). «Одно лицо» с 3+ людьми — пары одного пола с общим именем или отчеством,
        а не «первый с каждым» (иначе тождество мужчины с женщиной)."""
        if t == "parent":
            ya, yb = year(s[0]), year(s[1])
            return [] if ya and yb and yb - ya < 12 else [(s[0], s[1])]
        if t == "identity" and len(s) > 2:
            return [(x, y) for i, x in enumerate(s) for y in s[i + 1:]
                    if ("u" in (sex(x), sex(y)) or sex(x) == sex(y)) and given(x) & given(y)]
        return [(s[0], s[1])]

    def blocks(e, t):
        """Что мешает нарисовать линию из утверждения: связь того же типа или любая не отброшенная (кроме «родства»)."""
        return e["t"] == t or (e["lv"] != "rejected" and e["t"] != "kinship")

    # Явная пара использует только выбранный C и его адресные документы, после фильтра профиля.
    for (a, b), binding in pair_links.items():
        c = claims.get(binding["claim"])
        if not c or a not in visible or b not in visible:
            continue
        if any({a, b} == {e["a"], e["b"]} and blocks(e, "identity") for e in edges):
            continue
        docs = document_links.for_artifacts(files_of, {c["id"]: binding["documents"]},
                                            list(binding["documents"]), c["id"])
        add_edge({"id": c["id"], "a": a, "b": b, "t": "identity", "lv": "research", "st": c["st"],
                  "claims": [c["id"]], "arts": [aid for aid in binding["documents"] if aid in sources],
                  "why": c["why"] or c["text"], "need": c["next"], "docs": docs, "pair_binding": "explicit"})

    for c in claims.values():  # гипотезы родства и «возможно, одно лицо» — из утверждений
        if c["id"] in roles:
            continue  # Явные участники и степень обрабатываются после проверки родительских оснований.
        t = CLAIM_T.get(c["type"])
        s = [x for x in c["subj"] if x in visible]
        if not t or len(s) < 2 or (t != "identity" and c["lv"] not in ("hyp", "open", "rejected")):
            continue
        rej = c["lv"] == "rejected"
        for a, b in claim_pairs(t, s):
            same = [e for e in edges if {a, b} == {e["a"], e["b"]}]
            if rej and same:  # отброшенное — только если между парой ничего нет
                continue
            # гипотеза главнее отброшенного утверждения того же типа: оно уступает ей место
            beaten = [e for e in same if e["t"] == t and e["lv"] == "rejected" and e["id"].startswith("C-") and not rej]
            if any(blocks(e, t) for e in same if e not in beaten):
                continue
            for e in beaten:
                edges.remove(e)
                seen.discard((t, *sorted((a, b))))
            e = {"id": c["id"], "a": a, "b": b, "t": t, "lv": "rejected" if rej else "research",
                      "st": c["st"], "claims": [c["id"]], "arts": c["arts"], "externalArts": c["externalArts"],
                      "against": c["against"], "why": c["text"], "need": c["next"],
                      "docs": c["docs"], **({"reason": c["why"] or c["text"]} if rej else {})}
            if t == "identity":
                if len(set(c["subj"])) == 2 and tuple(sorted((a, b))) not in pair_links:
                    e["pair_binding"] = "claim"  # C уже относится ровно к этой паре
                else:
                    e.update(pair_binding="missing", docs=[], arts=[], why="", need="")
            add_edge(e)
    _marriage_endings(edges, claims)
    marriage_conflicts, marriage_reviews = marriages.build(case, edges, claims, sources, visible)
    edges.sort(key=lambda e: (e["t"], e["a"], e["b"], e["id"]))
    _break_parent_cycles(edges)
    for e in relation_roles.edges(roles, claims, edges, lang):
        same = [f for f in edges if {e["a"], e["b"]} == {f["a"], f["b"]}]
        beaten = [f for f in same if f["t"] == e["t"] and f["lv"] == "rejected" and
                  f["id"].startswith("C-") and e["lv"] != "rejected"]
        if any(f["t"] == e["t"] or (f["lv"] != "rejected" and f["t"] not in {"kinship", "cousin"})
               for f in same if f not in beaten):
            continue
        for f in beaten:
            edges.remove(f)
            seen.discard((f["t"], *sorted((f["a"], f["b"]))))
        add_edge(e)
    edges.sort(key=lambda e: (e["t"], e["a"], e["b"], e["id"]))

    # --- колена (как в site.generations) и прямая линия
    gen = site.generations({**pub, "claims": [c for c in pub["claims"] if c["id"] not in roles]})
    root = pub["meta"]["root"]
    known = [g for g in gen.values() if g is not None]
    floor = (min(known) - 1) if known else -2
    for pid in gen:
        if gen[pid] is None:
            gen[pid] = floor  # без опоры — над всеми, чтобы не смешивать с прямой линией
    _settle_generations(gen, edges, root)
    relation_roles.align_generations(gen, edges, root)
    par, kids = defaultdict(list), defaultdict(list)
    for e in edges:
        if e["t"] == "parent" and e["lv"] != "rejected":
            par[e["b"]].append(e["a"])
            kids[e["a"]].append(e["b"])
    direct = {root} if root else set()
    for graph in (par, kids):
        stack = [root] if root else []
        while stack:
            x = stack.pop()
            for y in graph[x]:
                if y not in direct:
                    direct.add(y)
                    stack.append(y)
    for e in edges:
        if e["t"] == "spouse" and root in (e["a"], e["b"]):
            direct.add(e["b"] if e["a"] == root else e["a"])

    # --- линии поиска (case.json → lines; focus — ID людей через «;»)
    lines = []
    for ln in case.config.get("lines", []):
        focus = [x for x in split_ids(ln.get("focus", "")) if x in visible] if isinstance(ln.get("focus", ""), str) else \
            [x for x in ln.get("focus", []) if x in visible]
        lines.append({"id": ln["id"], "title": ln.get("title", ln["id"]), "state": ln.get("state", ""),
                      "where": "" if public else ln.get("where", ""), "color": _color(ln.get("color")),
                      "surname": ln.get("surname", ""), "focus": focus})

    def own_line(pid):
        label = re.sub(r"\([^)]*\)", "", pmap[pid]["label"]).split(",")[0]
        for ln in lines:
            if ln["surname"] and re.search(re.escape(ln["surname"]), label, re.I):
                return ln["id"]
        return reg_persons.get(pid, {}).get("line") or None
    line_of = {pid: own_line(pid) for pid in visible}
    for pid in sorted(visible):
        if not line_of[pid]:
            for e in edges:
                if e["t"] in ("spouse", "parent") and pid in (e["a"], e["b"]):
                    o = e["b"] if e["a"] == pid else e["a"]
                    if line_of.get(o):
                        line_of[pid] = line_of[o]
                        break

    # --- семьи по фамилии при рождении
    variants = {}
    for base, alts in (case.config.get("family_variants") or {}).items():
        for v in [base] + list(alts):
            variants[v.lower().replace("ё", "е")] = base

    def base_form(w):
        w = w.replace("ё", "е")
        w = re.sub(r"(ов|ев|ин|ын)а$", r"\1", w)
        w = re.sub(r"(с|ц)кая$", r"\1кий", w)
        w = re.sub(r"(н|т|л)ая$", r"\1ый", w)
        return variants.get(w.lower(), w)

    def surname_of(pid):
        label = pmap[pid]["label"]
        m = re.search(r"урожд\.?\s*([А-ЯЁ][а-яё]+)", label) or re.search(r"\(([А-ЯЁ][а-яё]+)\)", label)
        if m and SURN.search(m.group(1)) and reg_persons.get(pid, {}).get("sex") == "f":
            return base_form(m.group(1))  # девичья фамилия в скобках у женщины
        words = re.findall(r"[А-ЯЁA-Z][а-яёa-z]+", re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", label).split(",")[0])
        pi = next((i for i, w in enumerate(words) if PATR.search(w)), None)
        if pi == 2:
            w = words[0]
        elif pi == 1 and len(words) > 2:
            w = words[2]
        else:
            cands = [x for x in words if SURN.search(x) and not PATR.search(x)]
            if not cands:
                return None
            w = cands[0]
        return base_form(w) if SURN.search(w) and not PATR.search(w) else None
    fam_of = {pid: surname_of(pid) for pid in visible}
    sex_of = {pid: {"m": "M", "f": "F"}.get(reg_persons.get(pid, {}).get("sex", ""), "U") for pid in visible}
    for _ in range(2):
        for pid in sorted(fam_of):
            if fam_of[pid]:
                continue
            sp = [e["b"] if e["a"] == pid else e["a"] for e in edges if e["t"] == "spouse" and pid in (e["a"], e["b"])]
            pa = sorted((e["a"] for e in edges if e["t"] == "parent" and e["b"] == pid), key=lambda x: sex_of.get(x) != "M")
            fam_of[pid] = next((fam_of[x] for x in sp + pa if fam_of.get(x)), None)
    counts = defaultdict(int)
    for f in fam_of.values():
        if f:
            counts[f] += 1

    def plural(f):
        return re.sub(r"ий$", "ие", f) if re.search(r"(ский|цкий)$", f) else (f + "ы" if re.search(r"(ов|ев|ин|ын)$", f) else f)
    families = [{"key": f, "name": plural(f), "count": n, "color": PALETTE[i]}
                for i, (f, n) in enumerate(sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:len(PALETTE)])]

    # --- люди
    written = defaultdict(list)
    mentions = case.index("mentions")
    for m in mentions.values():
        pid = case.resolve_person(m.get("person_id", "")) if m.get("person_id") else ""
        if pid in visible and m.get("artifact_id") in sources and m.get("link_status") in ("probable", "confirmed"):
            written[pid].append(m["name_as_written"])
    birth_subjects = {cid: _birth_subjects(case, reg_claims[cid], mentions)
                      for cid, c in claims.items() if c["type"] in {"birth", "baptism"}}
    death_subjects = {cid: birth_context.subjects(case, reg_claims[cid], mentions, allowed_roles={"deceased", "subject"})
                      for cid, c in claims.items() if c['type'] == 'death'}
    published_claims = {c["id"]: c for c in pub["claims"]}
    persons = []
    for pid in sorted(visible):
        p, r = pmap[pid], reg_persons.get(pid, {})
        pc = [claims[c] for c in by_person[pid] if c in claims]
        arts = list(dict.fromkeys(a for c in pc for a in c["arts"]))
        for e in edges:
            if pid in (e["a"], e["b"]):
                arts += [a for a in e["arts"] if a not in arts]
        conflict = lambda types, pc=pc: len({reg_claims.get(c["id"], {}).get("date") for c in pc  # noqa: E731
                                      if c["type"] in types and c["lv"] != "rejected" and reg_claims.get(c["id"], {}).get("date")}) > 1
        own_birth = [c for c in pc if pid in birth_subjects.get(c["id"], set())]
        b = _date(p["birth"], bool(_birth_field_claim(pid, "date", p["birth"], pc, reg_claims, birth_subjects)),
                  conflict({"birth"}, pc=own_birth), lang)
        death_claim = next((c['id'] for c in pc if c['type'] == 'death' and c['lv'] in {'doc1', 'doc2'}
                            and pid in death_subjects.get(c['id'], set()) and edtf.parse(p['death'])
                            and edtf.parse(p['death']) == edtf.parse(reg_claims[c['id']].get('date', ''))), None)
        own_death = [c for c in pc if pid in death_subjects.get(c['id'], set())]
        d = _date(p["death"], bool(death_claim), conflict({"death"}, pc=own_death), lang)
        if d and death_claim:
            d['claim'] = death_claim
        birth_claim = _birth_field_claim(pid, 'date', p['birth'], pc, reg_claims, birth_subjects)
        if b and birth_claim:
            b['claim'] = birth_claim
        places = p.get("places") or []
        place = next((value for value in places if _birth_field_claim(pid, "place", value, pc, reg_claims, birth_subjects)),
                     places[0] if places else "")
        place_field = {"t": place, "ok": bool(_birth_field_claim(pid, "place", place, pc, reg_claims, birth_subjects))}
        context = birth_context.build(pid, b, p["birth"], place_field, birth_contexts.get(pid, {}),
                                      pc, published_claims, birth_subjects, lang)
        living = r.get("living_status", "unknown")
        persons.append({
            "id": pid, "gen": gen.get(pid, 0), "sex": sex_of[pid],
            "living": {"living": "living", "deceased": "deceased"}.get(living, "unknown"),
            "cand": r.get("status", "candidate"), "direct": pid in direct, "line": line_of.get(pid), "comp": None,
            "name": clean_name(p["label"]), "full": p["label"], "written": "; ".join(dict.fromkeys(written[pid])),
            "variants": "; ".join(p.get("variants") or []), "nameOk": has_doc(arts), "b": b, "d": d,
            "place": place_field,
            "places": "; ".join(places),
            "juris": "", "occ": "; ".join(c["text"] for c in pc if c["type"] == "occupation"), "conf": "", "reported": "",
            "merge": "", "notes": "", "arts": arts, "docs": sum(1 for a in arts if a in sources and not fam_src(a)),
            "claims": [c["id"] for c in pc],
            "q": norm(" ".join([p["label"], "; ".join(p.get("variants") or []), " ".join(written[pid])]), aliases),
            "fam": fam_of.get(pid),
            **context,
            **({"search": p["search"]} if p.get("search") else {}),
        })

    out_claims = []
    for cid in sorted(claims):
        c = claims[cid]
        out_claims.append({**c, "line": next((line_of.get(s) for s in c["subj"] if line_of.get(s)), None)})

    arts_out = {}
    for aid, s in sources.items():
        arts_out[aid] = {"title": s["title"], "repo": s.get("repository", ""), "ref": s.get("reference", ""),
                         "date": s.get("date", ""), "type": s.get("kind", ""), "fam": fam_src(aid), "where": "",
                         "urls": [s["url"]] if str(s.get("url", "")).startswith(("http://", "https://")) else [],
                         "files": [{"n": n, "k": DOC_KINDS.get(Path(n).suffix.lower(), "file")} for n in files_of.get(aid, [])]}

    # --- колена: подписи и годы
    years = defaultdict(list)
    for p in persons:
        if p["b"] and p["b"]["y"]:
            years[p["gen"]].append(p["b"]["y"])
    root_given = ""
    if root in pmap:
        words = clean_name(pmap[root]["label"]).split()
        root_given = words[1] if len(words) > 1 else (words[0] if words else "")
    gens = {}
    for g in sorted({p["gen"] for p in persons}):
        ys = sorted(years.get(g, []))
        if len(ys) >= 3:
            lo, hi = ys[len(ys) // 10], ys[-1 - len(ys) // 10]
        elif ys:
            lo, hi = ys[0] - 10, ys[-1] + 10
        else:
            lo = hi = 0
        name = (("Поколение: " + root_given) if root_given else "Поколение корня") if g == 0 else \
            GEN_NAME.get(g) or (f"{-g - 2}× прадеды" if g < 0 else f"{g - 1}× правнуки")
        name_en = (("Generation: " + root_given) if root_given else "Root generation") if g == 0 else \
            GEN_NAME_EN.get(g) or (f"{-g - 2}× great-grandparents" if g < 0 else f"{g - 1}× great-grandchildren")
        gens[str(g)] = {"name": name, "name_en": name_en, "from": lo // 5 * 5, "to": -(-hi // 5) * 5}

    # --- сведения семьи (принятые исследователем; только приватная версия; e-mail не выводится)
    fb_items = []
    if not public:
        for rp in sorted((case.root / feedback.DRAFTS / "_accepted").glob("FR-*/report.json")):
            try:
                rr = json.loads(rp.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if rr.get("person_id") in visible:
                fb_items.append({"id": rr["id"], "person": rr["person_id"], "other": "", "relation": "", "kind": "person",
                                 "author": feedback._mask(rr.get("author_name", "")), "date": rr.get("received", "")[:10],
                                 "text": feedback._mask(rr.get("text", "")), "status": "принято (со слов)", "claims": []})

    h = hashlib.sha256()
    for name in ("persons", "claims", "relationships", "artifacts"):
        h.update(case.path(name).read_bytes())
    if not public:
        for name in ("tasks", "hypotheses", "searches", "requests", "reviews"):
            h.update(case.path(name).read_bytes())
        # review_ok зависит и от журнала: одинаковые CSV могут дать разную действительность ревью.
        h.update(json.dumps({p["id"]: p.get("search") for p in pub["persons"]}, sort_keys=True, ensure_ascii=False).encode())
    h.update(json.dumps(case.config.get("lines", []), sort_keys=True, ensure_ascii=False).encode())
    h.update(json.dumps(case.config.get("site", {}), sort_keys=True, ensure_ascii=False).encode())

    # --- рассказы, портреты, рамки версий (решения автора дела)
    stories = _stories(case, visible, public, h)
    portraits = _portraits(case, visible, public, reg_arts, manifest)
    versions = _versions(case, visible)
    for x in persons:
        if x["id"] in stories:
            x["story"] = stories[x["id"]]
        if x["id"] in portraits:
            x["photo"] = portraits[x["id"]]
        if x["id"] in versions["rank"]:
            x["rank"] = versions["rank"][x["id"]]
    from . import document_index, place_map
    index_data = document_index.build(case, profile, visible, sources, files_of)
    map_data = place_map.build(case, profile, visible, claims)
    h.update(json.dumps([index_data, map_data], sort_keys=True, ensure_ascii=False).encode())
    schema, change = _git_change(case, public)
    asof = max((a.get("captured_at", "")[:10] for a in reg_arts.values() if a.get("captured_at")), default="")
    living_shown = not public or case.config.get("privacy", {}).get("public_living") == "allow"
    data = {"meta": {"title": case.config.get("title", ""), "version": h.hexdigest()[:12], "asof": asof or dt.date.today().isoformat(), "root": root,
                     "show_living": living_shown, "schema": schema, "change": change, "profile": profile,
                     "language": lang, "feedback": bool(pub["meta"].get("feedback")),
                     "hidden_persons": pub["meta"].get("hidden_persons"), "aliases": sorted(aliases.items())},
            "lines": lines, "gens": gens, "persons": persons, "edges": edges, "claims": out_claims,
            "arts": arts_out, "feedback": fb_items, "families": families,
            "document_index": index_data, "place_map": map_data,
            "marriage_conflicts": marriage_conflicts, "marriage_reviews": marriage_reviews,
            "versions": {"groups": versions["groups"], "marriage_order": versions["marriage_order"]}}
    return data, manifest
