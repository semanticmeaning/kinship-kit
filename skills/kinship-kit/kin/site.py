"""Сайт-схема: статическая страница + tree.json, собранные ТОЛЬКО из публикационного набора.

kin site build [--profile private|public] → <дело>/site/<profile>/ (index.html, tree.json)
kin site serve → http://127.0.0.1:8080 (только локальный адрес)
"""
from __future__ import annotations

import contextlib
import functools
import http.server
import json
import os
import re
import shutil
import sys
import tempfile
from collections import deque
from pathlib import Path

from . import edtf, publish
from .store import Case, KinError

WEB = Path(__file__).resolve().parent / "web"
THEME_DIR = "theme"
CSS_STUB = """/* Личное оформление сайта этого дела. Подключается поверх общего шаблона kinship-kit.
   Пример: другие цвета (переменные — в начале skills/kinship-kit/kin/web/index.html).
:root { --accent: #2f6b8a; --bg: #f3f6f8; }
*/
"""


def translate(html: str, lang: str) -> str:
    """Подписи интерфейса страницы → другой язык (точные замены из web/i18n-<lang>.json; данные не затрагиваются)."""
    path = WEB / f"i18n-{lang}.json"
    if not path.is_file():
        return html
    for src, dst in json.loads(path.read_text(encoding="utf-8")):
        html = html.replace(src, dst)
    return html


def theme_init(case: Case, full: bool) -> list[Path]:
    """Создать theme/custom.css (и с full — копию страницы theme/index.html) в папке дела."""
    theme = case.root / THEME_DIR
    theme.mkdir(exist_ok=True)
    made = []
    css = theme / "custom.css"
    if not css.exists():
        css.write_text(CSS_STUB, encoding="utf-8")
        made.append(css)
    if full:
        page = theme / "index.html"
        if page.exists():
            raise KinError(f"{page} уже есть — правьте его (kin site theme diff — отличия от общего шаблона)")
        shutil.copy(WEB / "index.html", page)
        made.append(page)
    return made


def theme_diff(case: Case) -> str:
    """Отличия страницы дела от общего шаблона — чтобы перенести удачные правки в набор."""
    import difflib
    page = case.root / THEME_DIR / "index.html"
    if not page.is_file():
        return "Своей страницы нет (только custom.css или общий шаблон)."
    a = (WEB / "index.html").read_text(encoding="utf-8").splitlines(keepends=True)
    b = page.read_text(encoding="utf-8").splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, "kinship-kit/kin/web/index.html", f"{THEME_DIR}/index.html")) or "Отличий нет."
GEN_STEP = 27  # средний шаг поколения, лет — только для людей без связей с корнем


def generations(data: dict) -> dict[str, int | None]:
    """Колено относительно корня: родители −1, дети +1, супруги и братья/сёстры — то же колено.
    Не связанные с корнем — как у ближайшего по году рождения размещённого человека, иначе None («вне схемы»)."""
    ids = [p["id"] for p in data["persons"]]
    adj: dict[str, list[tuple[str, int]]] = {i: [] for i in ids}
    for r in data["relationships"]:
        if r["status"] in ("rejected", "superseded"):
            continue
        a, b = r["a"], r["b"]
        if r["type"] == "parent-of":
            adj[a].append((b, +1))
            adj[b].append((a, -1))
        elif r["type"] in ("spouse-of", "sibling-of"):
            adj[a].append((b, 0))
            adj[b].append((a, 0))
    # гипотезы родства (claim parentage/sibling с двумя людьми) тоже размещают человека по коленам;
    # соглашение: в parentage первый subject — родитель, второй — ребёнок
    for c in data["claims"]:
        if c["status"] != "hypothesis" or len(c["subjects"]) < 2 or c["type"] not in ("parentage", "sibling"):
            continue
        a, b = c["subjects"][:2]
        if a in adj and b in adj:
            d = 1 if c["type"] == "parentage" else 0
            adj[a].append((b, d))
            adj[b].append((a, -d))
    gen: dict[str, int | None] = {i: None for i in ids}
    roots = [data["meta"]["root"]] if data["meta"]["root"] else []
    offset = int(data["meta"].get("root_gen_offset") or 0)
    order = roots + sorted(ids, key=lambda i: (edtf.sort_year(_p(data, i)["birth"]) or 9999, i))
    for start in order:
        if gen[start] is not None:
            continue
        comp = {start: 0}
        q = deque([start])
        while q:
            cur = q.popleft()
            for nxt, d in adj[cur]:
                if nxt not in comp:
                    comp[nxt] = comp[cur] + d
                    q.append(nxt)
        if start in roots:
            shift = offset
        else:
            # колено несвязанной группы — как у ближайшего по году рождения уже размещённого человека
            y = edtf.sort_year(_p(data, start)["birth"])
            placed = [(abs(edtf.sort_year(_p(data, pid)["birth"]) - y), pid) for pid, g in gen.items()
                      if g is not None and y is not None and edtf.sort_year(_p(data, pid)["birth"]) is not None]
            if placed:
                shift = gen[min(placed)[1]]
            elif not roots and all(g is None for g in gen.values()):
                shift = 0  # корень не задан: первая (самая ранняя) группа — точка отсчёта
            else:
                continue  # опереться не на что — вся группа «вне схемы»
        for pid, g in comp.items():
            gen[pid] = g + shift
    return gen


def _p(data: dict, pid: str) -> dict:
    index = data.get("_by_id")
    if index is None:
        index = data["_by_id"] = {p["id"]: p for p in data["persons"]}
    if pid not in index:
        raise KinError(f"{pid} нет в публикационном наборе")
    return index[pid]


def build(case: Case, profile: str = "private") -> Path:
    if profile not in publish.PROFILES:
        raise KinError(f"Неизвестный профиль {profile!r}")
    out = case.root / "site" / profile
    if out.exists():  # удалить до сборки: при ошибке не должна остаться прежняя (возможно, устаревшая) версия
        shutil.rmtree(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{profile}-", dir=out.parent) as tmp:
        stage = Path(tmp) / "site"
        stage.mkdir()
        build_into(case, profile, stage)
        os.replace(stage, out)
    return out


def build_into(case: Case, profile: str, out: Path, *, strict_layout: bool = False) -> Path:
    """Сборка в уже созданную отдельную папку; рабочий сайт здесь не меняется."""
    from . import tree_data  # локальный импорт: tree_data использует generations из этого модуля
    _, pub, _ = publish.write(case, profile)
    data, manifest = tree_data.build(case, profile, pub)
    (out / "tree.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    for src, rel in manifest:  # файлы источников к фактам (в public — только scan_publication=allow)
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    theme = case.root / THEME_DIR
    page = theme / "index.html" if (theme / "index.html").is_file() else WEB / "index.html"
    html = page.read_text(encoding="utf-8")
    if (theme / "custom.css").is_file():  # личное оформление дела поверх общего шаблона
        shutil.copy(theme / "custom.css", out / "custom.css")
        html = html.replace("</head>", '<link rel="stylesheet" href="custom.css">\n</head>', 1)
    # две версии интерфейса на одних данных: русская — исходная, английская — замена подписей по словарю
    versions = {"ru": html, "en": translate(html, "en")}
    for lang, text in versions.items():
        (out / f"index.{lang}.html").write_text(text, encoding="utf-8")
    default = case.config.get("language", "ru")
    (out / "index.html").write_text(versions.get(default, html), encoding="utf-8")
    import html as html_module
    words = json.loads((WEB / "explore-text.json").read_text(encoding="utf-8"))
    template = (WEB / "explore.html").read_text(encoding="utf-8")
    extra_pages = {}
    for language in ("ru", "en"):
        labels = {**words[language], "lang": language}
        labels["words"] = json.dumps(words[language], ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        extra_pages[language] = re.sub(
            r"\{\{(\w+)\}\}", lambda match, labels=labels: labels["words"] if match[1] == "words" else html_module.escape(labels[match[1]]),
            template)
        (out / f"explore.{language}.html").write_text(extra_pages[language], encoding="utf-8")
    (out / "explore.html").write_text(extra_pages.get(default, extra_pages["ru"]), encoding="utf-8")
    for name in ("explore.css", "explore.js", "land.json"):
        shutil.copyfile(WEB / name, out / name)
    if (WEB / "fonts").is_dir():  # шрифт страницы (Inter, SIL OFL 1.1) — свой, без обращения к внешним сайтам
        (out / "fonts").mkdir(exist_ok=True)
        for f in (WEB / "fonts").iterdir():
            if f.is_file() and f.suffix.lower() in (".woff2", ".css", ".txt"):
                shutil.copyfile(f, out / "fonts" / f.name)
    for icons in (WEB / "icons", theme / "icons"):  # иконки страницы (пол на карточках); своя тема может их заменить
        if icons.is_dir():
            (out / "icons").mkdir(exist_ok=True)
            for f in icons.iterdir():
                if f.is_file() and f.suffix.lower() in (".png", ".webp", ".jpg", ".gif"):
                    shutil.copyfile(f, out / "icons" / f.name)
    if profile == "public":
        (out / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    else:
        (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    validate(case, profile, out, strict_layout=strict_layout, approved_docs={rel for _, rel in manifest})
    if (theme / "index.html").is_file():
        print("примечание: своя страница дела (theme/index.html) не проверяется автоматически — раскладка проверена "
              "по общему шаблону; смотрите сайт глазами", file=sys.stderr)
    return out


def validate(case: Case, profile: str, out: Path, *, layout: bool = True, strict_layout: bool = False,
             approved_docs: set[str] | None = None) -> None:
    """Повторная проверка всех файлов сборки, включая сохранённые чужие файлы выкладки."""
    _, hidden = publish.build(case, profile)
    terms = publish.forbidden_terms(case, hidden)
    files = sorted(p for p in out.rglob("*") if p.is_file())
    docs = [p for p in files if p.relative_to(out).as_posix() in (approved_docs or set())]
    # данные и страница — полная проверка; файлы документов выкладываются только по явному решению автора
    # (в public — scan_publication=allow), а в старых документах совпадения имён с живыми родственниками неизбежны:
    # в них проверяются только e-mail, телефоны и локальные пути. Это исключение — только для текущего
    # манифеста разрешённых документов, а не для произвольных сохранённых файлов под docs/.
    problems = publish.check_leaks([p for p in files if p not in docs], terms) + publish.check_leaks(docs, [])
    if problems:
        raise KinError("Сайт не собран — утечки в сборке:\n- " + "\n- ".join(problems))
    # раскладка на этих данных: линии под карточками, наложения, ошибки панели (KIN_SKIP_LAYOUT_CHECK=1 — без неё)
    warnings = [] if not layout or os.environ.get("KIN_SKIP_LAYOUT_CHECK") == "1" else check_layout(out)
    if strict_layout and any(line.startswith("предупреждение:") for line in warnings):
        raise KinError("Публикация остановлена: проверка раскладки:\n" + "\n".join(warnings))
    for line in warnings:
        print(line, file=sys.stderr)


CHROME_PATHS = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                "/opt/google/chrome/chrome")


def find_chrome() -> str | None:
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"):
        if shutil.which(name):
            return shutil.which(name)
    return next((p for p in CHROME_PATHS if Path(p).is_file()), None)


def layout_probe(out: Path, query: str, page: Path | None = None) -> dict | None:
    """Открыть страницу в headless Chrome на собранных данных и вернуть итог её самопроверки (?check=1 → <pre id="chk">,
    ?pcheck=1 → <pre id="pchk">). Выполняется ТОЛЬКО страница из набора (page — для тестов набора): theme/index.html
    приходит вместе с делом и может быть чужим; из дела берётся только tree.json. None — Chrome нет или страница не собралась."""
    import html as htmllib
    import subprocess
    import tempfile
    import threading
    chrome = find_chrome()
    if not chrome:
        return None
    with tempfile.TemporaryDirectory(prefix="kin-layout.") as tmp:
        root = Path(tmp) / "site"
        root.mkdir()
        shutil.copyfile(page or WEB / "index.html", root / "index.html")
        shutil.copyfile(out / "tree.json", root / "tree.json")
        # временный сервер отдаёт tree.json (в приватной сборке — и живые люди): только запросы с Host этого адреса,
        # как у kin site serve — защита от DNS rebinding чужой страницей в браузере пользователя
        handler_cls = type("_ProbeHandler", (_Quiet,), {"allowed_hosts": frozenset({"__unset__"})})
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler_cls, directory=str(root)))
        port = srv.server_address[1]
        handler_cls.allowed_hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            cmd = [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars", f"--user-data-dir={tmp}/profile",
                   "--window-size=1440,1000", "--virtual-time-budget=12000", "--dump-dom",
                   f"http://127.0.0.1:{port}/index.html?{query}"]
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                cmd.insert(1, "--no-sandbox")  # под root Chrome без этого не запускается; выполняется только страница набора
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                                     stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                return None
        finally:
            srv.shutdown()
            srv.server_close()
    pre = "pchk" if "pcheck" in query else "chk"
    m = re.search(rf'<pre id="{pre}"[^>]*>(.*?)</pre>', res.stdout, re.S)
    try:
        return json.loads(htmllib.unescape(m.group(1))) if m else None
    except ValueError:
        return None


def _data_checks(tree_json: Path) -> list[str]:
    """До Chrome, по tree.json: родитель не старше ребёнка на 12 лет и круг в связях «родитель»
    (экспорт рвёт круги, так что здесь круг — признак ошибки в самом экспорте)."""
    try:
        d = json.loads(tree_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    year = {p["id"]: (p.get("b") or {}).get("y") for p in d.get("persons", [])}
    par = [e for e in d.get("edges", []) if e.get("t") == "parent" and e.get("lv") != "rejected"]
    out = [f"родитель {e['a']} ({year[e['a']]}) не старше ребёнка {e['b']} ({year[e['b']]}) на 12 лет — {e['id']}"
           for e in par if year.get(e["a"]) and year.get(e["b"]) and year[e["b"]] - year[e["a"]] < 12]
    kids = {}
    for e in par:
        kids.setdefault(e["a"], []).append(e["b"])
    color = {}
    for start in sorted(kids):
        if start in color:
            continue
        stack, color[start] = [(start, iter(kids.get(start, [])))], 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = 2
                stack.pop()
            elif color.get(nxt) == 1:
                out.append(f"круг в связях «родитель» через {nxt}")
            elif nxt not in color:
                color[nxt] = 1
                stack.append((nxt, iter(kids.get(nxt, []))))
    return out


def check_layout(out: Path, page: Path | None = None) -> list[str]:
    """Раскладка сайта на собранных данных в headless Chrome: линии под карточками, наложения, ошибки панели у каждого
    человека, люди вне разрешённого режимом. Строки «предупреждение: …»; пустой список — всё в порядке."""
    warn = _data_checks(out / "tree.json")
    if not find_chrome():
        return [f"предупреждение: {w}" for w in warn] + \
            ["примечание: Chrome/Chromium не найден — раскладка сайта не проверена (kin работает и без него)"]
    for query in ("check=1", "check=1&all=1", "check=1&mode=conf"):
        c = layout_probe(out, query, page)
        if c is None:
            warn.append(f"проверка раскладки «{query}» не выполнилась — страница не собралась")
            continue
        for key, name in (("under", "линии под карточками"), ("overlap", "наложения линий")):
            if c.get(key):
                warn.append(f"{name}: {c[key]} ({query}), например {json.dumps(c.get(key + 'Ex', [])[:3], ensure_ascii=False)}")
        if c.get("notAllowed"):
            warn.append(f"показаны люди, не разрешённые режимом ({query}): {', '.join(c['notAllowed'][:5])}")
    c = layout_probe(out, "pcheck=1", page)
    if c is None:
        warn.append("проверка панели не выполнилась — страница не собралась")
    elif c.get("err"):
        warn.append(f"ошибки панели: {len(c['err'])}, например {c['err'][:2]}")
    return [f"предупреждение: {w}" for w in warn]


class _Quiet(http.server.SimpleHTTPRequestHandler):
    allowed_hosts: frozenset = frozenset()

    def log_message(self, fmt, *args):  # без журнала запросов в консоли
        pass

    def _host_ok(self) -> bool:
        """Защита от DNS rebinding: чужой сайт не может читать localhost-сборку через свой домен."""
        return not self.allowed_hosts or (self.headers.get("Host") or "").lower() in self.allowed_hosts

    def do_GET(self):
        if not self._host_ok():
            self.send_error(421, "Misdirected Request")
            return
        super().do_GET()

    def do_HEAD(self):
        if not self._host_ok():
            self.send_error(421, "Misdirected Request")
            return
        super().do_HEAD()

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        super().end_headers()


def serve(case: Case, profile: str = "private", port: int = 8080, host: str = "127.0.0.1") -> None:
    out = case.root / "site" / profile
    if not (out / "index.html").is_file():
        out = build(case, profile)
    loopback = host in ("127.0.0.1", "localhost", "::1")
    hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}) if loopback else frozenset()
    handler_cls = type("_Handler", (_Quiet,), {"allowed_hosts": hosts})
    handler = functools.partial(handler_cls, directory=str(out))
    with http.server.ThreadingHTTPServer((host, port), handler) as httpd:
        print(f"Схема ({profile}): http://{host}:{port}/   (Ctrl+C — остановить)")
        with contextlib.suppress(KeyboardInterrupt):
            httpd.serve_forever()
