"""Команды процесса исследования: setup, migrate, next, history, task, hypothesis, search, review, request, agents, site publish, hooks."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from . import document_diagnostics, i18n, migrations, site, site_publish, workflow
from .i18n import t
from .store import REGISTERS, Case, KinError, find_case_dir, split_ids

SKILL_DIR = Path(__file__).resolve().parent.parent
ROLES_DIR = SKILL_DIR / "roles"
TEMPLATES_DIR = SKILL_DIR / "templates" / "tasks"
DENYLIST = Path(os.environ.get("KIN_DENYLIST", Path.home() / ".config" / "kinship-kit" / "denylist.txt"))

TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюяіїєґ",
                    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                     "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya", "i", "yi", "ye", "g"]))


def slug(text: str) -> str:
    out = "".join(TRANSLIT.get(ch, ch) for ch in text.casefold())
    return re.sub(r"[^a-z0-9]+", "-", out).strip("-") or "case"


def frontmatter(path: Path) -> tuple[dict, str]:
    """Простой разбор заголовка «ключ: значение» между --- (без YAML-библиотеки)."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return {}, text
    head, _, body = text[4:].partition("\n---\n")
    meta = {}
    for line in head.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, body.lstrip("\n")


def _case(args) -> Case:
    return Case(find_case_dir(getattr(args, "case", None) or getattr(args, "case_global", None)))


def _actor(args) -> str:
    return " ".join((getattr(args, "actor", None) or os.environ.get("KIN_ACTOR") or "user").split())


def _out(args, data, text: str) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2) if getattr(args, "json", False) else text)


# ------------------------------------------------------------------ setup: первый шаг нового пользователя

SETUP_QUESTIONS = """Первый запуск kinship-kit. Ответьте на вопросы (Enter — значение в скобках).
Сведения сохраняются только у вас: в папке дела и в личном стоп-листе вне репозитория."""


def _ask(prompt: str, default: str = "", required: bool = True) -> str:
    while True:
        try:
            value = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip() or default
        except EOFError:
            value = default
        if value or not required:
            return value
        print(i18n.setup_text("need"))


def _git_global(key: str) -> str:
    try:
        return subprocess.run(["git", "config", "--global", key], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    except OSError:
        return ""


def cmd_setup(args) -> int:
    """Первый шаг: фамилия (линия поиска), название и папка дела, автор коммитов — указывает сам пользователь."""
    interactive = sys.stdin.isatty() and not args.yes
    if args.lang:
        i18n.set_lang(args.lang)
    q = i18n.setup_text
    if interactive:
        print(q("intro"))
    surname = args.surname or (interactive and _ask(q("surname"))) or ""
    if not surname:
        raise KinError("Укажите --surname (основная фамилия исследования)")
    default_title = q("title_default", surname=surname)
    title = args.title or (interactive and _ask(q("title"), default_title)) or default_title
    default_dir = str(Path.home() / "kinship-cases" / slug(surname))
    case_dir = args.dir or (interactive and _ask(q("dir"), default_dir)) or default_dir
    name, email = args.author_name, args.author_email
    if args.anonymous_author:
        name, email = q("pseudonym"), "researcher@example.invalid"
    if not (name and email) and interactive:
        g_name, g_email = _git_global("user.name"), _git_global("user.email")
        print(q("author") + (q("author_global", name=g_name, email=g_email) if g_name else ""))
        name = _ask(q("author_name"), q("pseudonym"))
        email = _ask(q("author_email"), "researcher@example.invalid")
    if not (name and email):
        raise KinError("Укажите автора коммитов: --author-name и --author-email, либо --anonymous-author. "
                       "Автор не берётся из глобальных настроек git без вашего явного выбора.")
    lang = args.lang or (interactive and _ask(q("lang"), i18n.LANG)) or "ru"
    clients = args.agents or (interactive and _ask(q("agents"), "both")) or "both"
    deny = not args.no_denylist
    if interactive and not args.no_denylist:
        deny = _ask(q("deny", surname=surname, path=DENYLIST), q("yes")).casefold().startswith(("д", "y"))

    from .cli import CASE_AGENTS_MD
    from .store import SCHEMA, init_case
    root = init_case(Path(case_dir), title, lang, git=True)
    (root / "AGENTS.md").write_text(CASE_AGENTS_MD.format(title=title, version=SCHEMA["schema_version"]), encoding="utf-8")
    (root / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    if (root / ".git").exists():
        for key, value in (("user.name", name), ("user.email", email)):
            subprocess.run(["git", "-C", str(root), "config", key, value], check=True)
    case = Case(root)
    line_id = slug(surname)
    with case.lock():
        case.config["lines"] = [{"id": line_id, "title": surname, "surname": surname, "state": "начинаем", "color": "#b5651d"}]
        case.config["owner"] = {"author_name": name, "author_email": email, "set_up": dt.date.today().isoformat()}
        case.save_config(_actor(args), "setup", {"surname": surname, "title": title})
    installed = []
    if clients != "none":
        which = {"claude": ["claude"], "codex": ["codex"], "both": ["claude", "codex"]}.get(clients, ["claude", "codex"])
        installed = install_agents(root, "research", which)
    if deny:
        DENYLIST.parent.mkdir(parents=True, exist_ok=True)
        existing = DENYLIST.read_text(encoding="utf-8").splitlines() if DENYLIST.exists() else []
        if surname not in existing:
            with open(DENYLIST, "a", encoding="utf-8") as fh:
                fh.write(f"{surname}\n")
    kit = SKILL_DIR.parent.parent
    if args.kit_author and (kit / ".git").exists():
        for key, value in (("user.name", name), ("user.email", email)):
            subprocess.run(["git", "-C", str(kit), "config", key, value], check=True)
    if (root / ".git").exists():
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", f"Дело создано: {title}"], check=False)
    print(f"✓ Дело: {root}\n✓ Линия поиска: {surname} ({line_id})\n✓ Автор коммитов дела: {name} <{email}>"
          + (f"\n✓ Роли агентов: {len(installed)} файлов" if installed else "")
          + (f"\n✓ Стоп-лист: {DENYLIST}" if deny else "")
          + (f"\n✓ Автор коммитов набора: {name} <{email}>" if args.kit_author else "")
          + f"\nДальше: cd {root} && kin status")
    return 0


# ------------------------------------------------------------------ миграции, next, history


def cmd_migrate(args) -> int:
    root = find_case_dir(getattr(args, "case", None) or getattr(args, "case_global", None))
    steps = migrations.migrate(root, _actor(args), dry_run=args.dry_run)
    if not steps:
        print("Схема дела актуальна.")
    else:
        print(("План миграции:\n- " if args.dry_run else "Миграция выполнена (резервная копия — .kin/backup-…):\n- ") + "\n- ".join(steps))
    return 0


def cmd_next(args) -> int:
    case = _case(args)
    ranked, excluded = workflow.rank_tasks(case)
    nxt = workflow.next_summary(case)
    lines = [f"▶ {nxt['text']}" if nxt else t("Нет доступных задач: поставьте новую (kin task new …) или разберите гипотезы.")]
    if ranked:
        lines.append(f"\n{t('Очередь (оценка — ценность, приоритет, гипотеза, стоимость, доступ, попытки)')}:")
        lines += [f"- {x['id']} [{x['score']}] {x['goal']} — {', '.join(x['reasons'])}" for x in ranked[: args.limit]]
    if excluded:
        lines.append(f"\n{t('Недоступно сейчас')}:")
        lines += [f"- {x['id']} {x['goal']} — {x['reason']}" for x in excluded]
    _out(args, {"next": nxt, "ranked": ranked, "excluded": excluded}, "\n".join(lines))
    return 0


def cmd_history(args) -> int:
    case = _case(args)
    items = workflow.history(case, args.id)
    text = "\n".join(f"{j.get('ts')} {j.get('actor')}: {j.get('op')} {j.get('id')} {json.dumps(j.get('data', {}), ensure_ascii=False)}"
                     for j in items) or "(нет записей)"
    _out(args, items, text)
    return 0


# ------------------------------------------------------------------ задачи


def cmd_task_new(args) -> int:
    case = _case(args)
    tpl = TEMPLATES_DIR / f"{args.type}.md"
    if not tpl.is_file():
        raise KinError(f"Нет шаблона {args.type!r}: {', '.join(sorted(p.stem for p in TEMPLATES_DIR.glob('*.md')))}")
    meta, body = frontmatter(tpl)
    values = {"task_type": args.type, "goal": args.goal, "hypothesis_id": args.hypothesis or "",
              "expected_result": args.expected or "", "sources_to_check": args.sources or "",
              "assignee": args.assignee or meta.get("assignee", ""), "priority": args.priority or "3",
              "evidential_value": args.value or meta.get("evidential_value", ""), "cost": args.cost or meta.get("cost", ""),
              "access": args.access or meta.get("access", ""), "external_service": meta.get("external_service", ""),
              "status": "ready" if not args.planned else "planned"}
    with case.lock():
        row = case.add("tasks", values, _actor(args))
        tid = row["task_id"]
        hyp = case.index("hypotheses").get(args.hypothesis or "", {})
        persons = case.index("persons")
        names = ", ".join(f"{p} {persons[p]['preferred_label']}" for p in split_ids(hyp.get("person_ids")) if p in persons)
        text = body.format_map(_Safe(task_id=tid, goal=args.goal, hypothesis=args.hypothesis or "—",
                                     hypothesis_statement=hyp.get("statement", "—"), persons=names or "—",
                                     sources_to_check=args.sources or "—", expected_result=args.expected or "—"))
        brief = case.root / "tasks" / f"{tid}.md"
        brief.parent.mkdir(exist_ok=True)
        brief.write_text(text, encoding="utf-8")
        case.update(tid, {"brief": f"tasks/{tid}.md"}, _actor(args))
    _out(args, row, f"{tid} создана ({meta.get('title', args.type)}); задание: tasks/{tid}.md")
    return 0


class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def cmd_task_action(args) -> int:
    case = _case(args)
    if args.action == "consent":
        if args.granted == args.denied:
            raise KinError("Укажите --granted или --denied")
        row = workflow.consent(case, args.id, args.granted, args.by or "", args.reason or "")
    else:
        row = workflow.task_transition(case, args.id, args.action, _actor(args), args.reason or "",
                                       split_ids(args.evidence or ""), args.next or "")
    _out(args, row, f"{args.id}: {row['status']}" + (f" (согласие: {row['user_consent']})" if args.action == "consent" else ""))
    return 0


def cmd_hypothesis_status(args) -> int:
    case = _case(args)
    row = workflow.hypothesis_status(case, args.id, args.status, args.reason or "", _actor(args), args.reopen or "")
    _out(args, row, f"{args.id}: {row['status']}")
    return 0


# ------------------------------------------------------------------ поиск

SEARCH_MAP = {"date": "date", "task": "task_id", "persons": "target_person_ids", "source": "source", "query": "query",
              "variants": "variants", "period": "period", "limits": "source_limits", "result": "result",
              "artifacts": "artifact_ids", "allowed": "allowed_conclusions", "disallowed": "disallowed_conclusions",
              "repeat_when": "repeat_when", "new_basis": "new_basis", "next": "next_step"}


def cmd_search_add(args) -> int:
    case = _case(args)
    values = {f: getattr(args, o) for o, f in SEARCH_MAP.items() if getattr(args, o, None)}
    values.setdefault("date", dt.date.today().isoformat())
    with case.lock():
        workflow.guard_search(case, values)
        if values.get("task_id") and not values.get("new_basis"):
            _, task = case.get(values["task_id"])
            limit = int(workflow.limits(case)["max_attempts_per_task"])
            if len(split_ids(task.get("search_ids"))) >= limit:
                raise KinError(f"{values['task_id']}: исчерпан лимит попыток ({limit}). Новая попытка — только с "
                               "--new-basis «…» или пересмотр задачи (kin task new …)")
        row = case.add("searches", values, _actor(args))
        if values.get("task_id"):
            case.update(values["task_id"], {}, _actor(args), append={"search_ids": row["search_id"]})
    _out(args, row, f"{row['search_id']} записан" + (f" (задача {values['task_id']})" if values.get("task_id") else ""))
    return 0


def cmd_search_import(args) -> int:
    from .search_leads import import_leads
    rep = import_leads(_case(args), Path(args.file), args.goal, _actor(args), args.task or "",
                       args.new_basis or "", args.dry_run)
    _out(args, rep, ("Проверка (без записи): " if args.dry_run else "Импорт: ")
         + f"{rep['search_id']} [{rep['result']}], новых источников {rep['new_artifacts']}; "
         + f"карточек {len(rep['lead_artifacts'])}. Личности и родство не назначены.")
    return 0


def cmd_search_familysearch(args) -> int:
    from . import familysearch_fragments
    files = [Path(p) for p in args.files]
    config = Path(args.config) if args.config else None
    result = familysearch_fragments.analyze(files, args.surnames, args.beacons, config)
    if args.out:
        familysearch_fragments.write_result(Path(args.out), result, files + ([config] if config else []))
        _out(args, {"out": args.out, "coverage": result["coverage"]},
             f"Сохранено: {args.out}; наблюдений {result['coverage']['observed_rows']}, "
             f"кандидатов {len(result['candidates'])}. Полнота коллекции не установлена.")
    else:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


def cmd_search_gwar(args) -> int:
    from . import gwar
    action = args.gwar_action
    if action == 'access':
        result = gwar.access()
        _out(args, result, 'GWAR: доступ к API подтверждён.' if result['available'] else
             'GWAR: доступ не подтверждён. '+result['blocked']['message'])
        return 0 if result['available'] else 1
    if action in ('places', 'surnames'):
        result = gwar.analyze(args.inputs, action, args.gwar_target)
        if args.out:
            gwar.write_new(args.out, result, args.inputs)
    elif action == 'page':
        if gwar.output_path(args.out).exists():
            raise KinError('Для page нужен новый выходной файл.')
        result = gwar.pages(gwar.SourceClient(), args.pages)
        gwar.write_new(args.out, result)
    else:
        if action == 'volost':
            fields = {'birth_place_volost': args.volost, 'birth_place_gubernia': args.gubernia}
        else:
            mapping = {'surname': 'last_name', 'given': 'first_name', 'patronymic': 'middle_name',
                       'event_place': 'event_place', 'regiment': 'military_unit_name', 'birth_place': 'birth_place',
                       'gubernia': 'birth_place_gubernia'}
            fields = {field: getattr(args, flag) for flag, field in mapping.items() if getattr(args, flag)}
        kinds = list(gwar.KINDS) if 'all' in args.kind else list(dict.fromkeys(args.kind))
        result = gwar.search(fields, kinds, args.max_records, args.out)
    if args.out:
        report = {'out': args.out, 'source': result['source'], 'coverage': result['coverage'],
                  'blocked': result.get('blocked'), 'error': result.get('error')}
        _out(args, report, f"Сохранено: {args.out}; покрытие {'complete' if result['coverage']['complete'] else 'partial/blocked'}. "
             'Личность и родство не установлены.')
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['coverage']['complete'] else 1


def cmd_search_check(args) -> int:
    case = _case(args)
    prev = workflow.similar_searches(case, args.source, args.query or "", args.period or "")
    _out(args, prev, "\n".join(f"- {s['search_id']} {s['date']} {s['source']}: {s.get('query', '')} → {s['result']}"
                               for s in prev) or "Похожих безрезультатных поисков нет.")
    return 0


# ------------------------------------------------------------------ ревью


def cmd_review(args) -> int:
    case = _case(args)
    if args.action == "checklist":
        items = workflow.checklist(case, args.id)
        _out(args, items, "\n".join(f"[{i['level']}] {i['text']}" for i in items) or "Автоматических замечаний нет.")
        return 0
    if args.action == "request":
        row = workflow.request_review(case, args.id, args.reviewer or "Evidence Reviewer", _actor(args),
                                      workflow.decision_key(case, args.id, args.decision or ""))
        _out(args, row, f"{row['review_id']} запрошено для {args.id}. Исполнители: {row['authors'] or '—'}.\n"
                        f"Замечания чек-листа: {row['auto_findings'] or 'нет'}\n"
                        f"Проверяет другая роль: kin review submit {row['review_id']} --as \"Evidence Reviewer\" …")
        return 0
    if args.action == "submit":
        row = workflow.submit_review(case, args.id, args.verdict or "", args.findings or "",
                                     split_ids(args.checked or ""), _actor(args))
        need_human = row.get("human_required") == "yes" and row["status"] == "passed"
        _out(args, row, f"{args.id}: {row['status']}" + (" — нужно решение человека (kin review decide)" if need_human else ""))
        return 0
    if args.action == "decide":
        if not args.by:
            raise KinError("Решение принимает человек: --by «Имя»")
        row = workflow.human_decide(case, args.id, args.by, not args.reject, args.note or "")
        _out(args, row, f"{args.id}: {row['human_decision']}")
        return 0
    raise KinError(args.action)


# ------------------------------------------------------------------ запросы в архивы


def cmd_request(args) -> int:
    case = _case(args)
    if args.action == "add":
        values = {"task_id": args.task or "", "recipient": args.recipient, "subject": args.subject,
                  "channel": args.channel or "", "text_file": args.text or "", "status": "draft" if not args.ready else "ready",
                  "cost": args.cost or ""}
        if values["text_file"] and not (case.root / values["text_file"]).is_file():
            raise KinError(f"Нет файла {values['text_file']} в папке дела")
        row = case.add("requests", values, _actor(args))
    elif args.action == "sent":
        sent = args.date or dt.date.today().isoformat()
        try:
            due = args.due or (dt.date.fromisoformat(sent) + dt.timedelta(days=30)).isoformat()
        except ValueError:
            raise KinError("--date в формате ГГГГ-ММ-ДД") from None
        row = case.update(args.id, {"status": "sent", "sent_date": sent, "due_date": due,
                                    "reference_number": args.number or ""}, _actor(args))
    elif args.action == "answer":
        row = case.update(args.id, {"status": "refused" if args.refused else "answered"}, _actor(args),
                          append={"response_artifact_ids": args.artifacts or ""})
    else:
        raise KinError(args.action)
    _out(args, row, f"{row['request_id']}: {row['status']}" + (f", срок ответа {row['due_date']}" if row.get("due_date") else ""))
    return 0


# ------------------------------------------------------------------ роли агентов


def _toml_str(text: str) -> str:
    return '"""\n' + text.replace("\\", "\\\\").replace('"""', '\\"\\"\\"') + '"""'


def install_agents(target: Path, which_set: str, clients: list[str]) -> list[Path]:
    """roles/*.md → .claude/agents/<name>.md (Claude Code) и .codex/agents/<name>.toml (Codex)."""
    written = []
    for role in sorted(ROLES_DIR.glob("*.md")):
        meta, body = frontmatter(role)
        sets = {s.strip() for s in meta.get("set", "research").split(",")}
        if which_set != "all" and which_set not in sets:
            continue
        name, desc = meta["name"], meta["description"]
        header = f"<!-- Сгенерировано kin agents install из roles/{role.name}; правьте исходник роли. -->\n"
        if "claude" in clients:
            p = target / ".claude" / "agents" / f"{name}.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"---\nname: {name}\ndescription: {desc}\ntools: {meta.get('tools', 'Read, Grep, Glob, Bash')}\n---\n"
                         f"{header}\n{body}", encoding="utf-8")
            written.append(p)
        if "codex" in clients:
            p = target / ".codex" / "agents" / f"{name}.toml"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"# Сгенерировано kin agents install из roles/{role.name}\nname = {json.dumps(name)}\n"
                         f"description = {json.dumps(desc, ensure_ascii=False)}\n"
                         f"developer_instructions = {_toml_str(body)}\n", encoding="utf-8")
            written.append(p)
    return written


def cmd_agents_install(args) -> int:
    if args.target:
        target = Path(args.target).expanduser().resolve()
    else:
        target = find_case_dir(getattr(args, "case", None) or getattr(args, "case_global", None))
    clients = [c for c in ("claude", "codex") if getattr(args, c)] or ["claude", "codex"]
    written = install_agents(target, args.set, clients)
    print("\n".join(f"✓ {p.relative_to(target)}" for p in written) or "Нет ролей для набора " + args.set)
    return 0


# ------------------------------------------------------------------ публикация и хук


def cmd_site_check(args) -> int:
    from . import site_check
    case = _case(args)
    out = case.root / 'site' / args.profile
    if not out.resolve().is_relative_to(case.root):
        raise KinError('Сборка должна находиться внутри папки дела.')
    result = site_check.run(out, matrix=args.matrix)
    _out(args, result, f"Проверка сайта: {result['status']}; ошибок: {result['errors']}. "
         'Проверен шаблон набора; исторический аудит и визуальное чтение PDF выполняются отдельно.')
    return 0 if result['status'] == 'pass' else 1 if result['status'] == 'fail' else 2


def cmd_site_documents(args) -> int:
    result = document_diagnostics.report(_case(args), scope=args.scope, profile=args.profile,
                                         export=Path(args.export) if args.export else None,
                                         compare=Path(args.compare) if args.compare else None,
                                         categories=Path(args.categories) if args.categories else None)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"Проверено пар: {result['examined_pairs']}; с замечаниями: {result['count']}")
        for pair in result['pairs']:
            print(f"{pair['item_id']} / {pair['artifact_id']}: {', '.join(pair['reasons'])}")
        for issue in result.get('issues', []):
            print(f"{issue.get('item_id', 'site.identity_versions')}: {issue['reason']}")
        if 'comparison' in result:
            print(json.dumps(result['comparison'], ensure_ascii=False))
    return 0


def cmd_site_publish(args) -> int:
    """Проверить сборку и заменить папку выкладки целиком. Ничего не отправляет в сеть сам."""
    case = _case(args)
    target = Path(args.to or case.config.get("publish", {}).get(args.profile, "")).expanduser()
    if not str(target) or str(target) == ".":
        raise KinError("Укажите --to <папка выкладки> (или case.json → publish.<профиль>)")
    if target.exists() or target.is_symlink():
        site_publish._plain(target)
    target = target.resolve()
    if args.profile == "private" and not args.password_protected:
        raise KinError("Приватная сборка содержит живых: выкладывайте только за паролем и подтвердите --password-protected "
                       "(рецепт Caddy + basic_auth — docs/deploy.md).")
    kit = SKILL_DIR.parent.parent.resolve()
    forbidden = {Path(target.anchor), Path.home().resolve()}
    if (target in forbidden or target == case.root or case.root in target.parents or target in case.root.parents
            or target == kit or kit in target.parents or target in kit.parents):
        raise KinError(f"{target}: нельзя выкладывать в корень диска, домашнюю папку, папку дела или набора и их родителей — "
                       "укажите отдельную папку веб-сервера")
    files = site_publish.publish(case, args.profile, target, dry_run=args.dry_run)
    if args.dry_run:
        print(f"Проверка пройдена. Будет скопировано в {target}:\n" + "\n".join(f"- {f}" for f in files))
        return 0
    case.journal(_actor(args), "publish", args.profile, {"to": str(target), "files": len(files)})
    print(f"Опубликовано ({args.profile}): {len(files)} файлов → {target}")
    return 0


HOOK_MARK = "# kinship-kit post-commit"


def cmd_hooks_install(args) -> int:
    case = _case(args)
    git_dir = case.root / ".git"
    if not git_dir.is_dir():
        raise KinError("Дело не под git: git init в папке дела")
    hook = git_dir / "hooks" / "post-commit"
    if hook.exists() and HOOK_MARK not in hook.read_text(encoding="utf-8", errors="replace") and not args.force:
        raise KinError(f"{hook} уже есть и создан не kin — не перезаписываю (--force, если уверены)")
    kin = f"python3 {shlex.quote(str(SKILL_DIR / 'kin.py'))}"
    if args.publish_to:
        if args.profile == "private" and not args.password_protected:
            raise KinError("Автовыкладка приватной сборки (с живыми) — только за паролем: подтвердите --password-protected")
        cmd = (f"{kin} site publish --profile {args.profile} --to {shlex.quote(str(Path(args.publish_to).expanduser().resolve()))}"
               + (" --password-protected" if args.profile == "private" else ""))
        note = f" и выложить ({args.profile})"
    else:
        cmd, note = f"{kin} site build --profile {args.profile}", ""
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{HOOK_MARK}: пересобрать сайт дела{note}. Журнал: .kin/hook.log\n"
                    'cd "$(git rev-parse --show-toplevel)" || exit 0\n'
                    f"{{ date; {cmd}; }} >> .kin/hook.log 2>&1 || echo \"kin: сборка сайта не прошла — см. .kin/hook.log\" >&2\n",
                    encoding="utf-8")
    hook.chmod(0o755)
    print(f"✓ {hook.relative_to(case.root)}: {cmd}")
    return 0


# ------------------------------------------------------------------ парсер


def add_commands(sub, common) -> None:
    p = sub.add_parser("setup", help="Первый шаг: фамилия, название дела, автор коммитов (вопросы или флаги)")
    p.add_argument("--surname")
    p.add_argument("--title")
    p.add_argument("--dir")
    p.add_argument("--author-name")
    p.add_argument("--author-email")
    p.add_argument("--anonymous-author", action="store_true", help="Автор коммитов — «Исследователь»")
    p.add_argument("--lang", choices=["ru", "en"])
    p.add_argument("--agents", choices=["claude", "codex", "both", "none"])
    p.add_argument("--no-denylist", action="store_true", help="Не добавлять фамилию в личный стоп-лист")
    p.add_argument("--kit-author", action="store_true", help="Того же автора задать и копии набора (для правок набора)")
    p.add_argument("--yes", action="store_true", help="Без вопросов: только флаги")
    p.add_argument("--as", dest="actor")
    p.set_defaults(fn=cmd_setup)

    p = sub.add_parser("migrate", help="Обновить схему дела (с резервной копией)")
    p.add_argument("--dry-run", action="store_true")
    common(p)
    p.set_defaults(fn=cmd_migrate)

    p = sub.add_parser("next", help="Следующее действие: ранжирование задач с причинами и ограничениями")
    p.add_argument("--limit", type=int, default=10)
    common(p)
    p.set_defaults(fn=cmd_next)

    p = sub.add_parser("history", help="История изменений и решений по записи")
    p.add_argument("id")
    common(p)
    p.set_defaults(fn=cmd_history)

    g = sub.add_parser("task", help="Исследовательские задачи").add_subparsers(dest="sub", required=True)
    p = g.add_parser("new", help="Задача по шаблону: " + ", ".join(sorted(x.stem for x in TEMPLATES_DIR.glob("*.md"))))
    p.add_argument("type")
    p.add_argument("--goal", required=True)
    p.add_argument("--hypothesis")
    p.add_argument("--expected")
    p.add_argument("--sources", help="Что проверить (архивы, базы, фонды)")
    p.add_argument("--assignee")
    p.add_argument("--priority")
    p.add_argument("--value", help="Доказательная ценность 1–5")
    p.add_argument("--cost", choices=["free", "paid", "unknown"])
    p.add_argument("--access", choices=["online", "request", "onsite", "unknown"])
    p.add_argument("--planned", action="store_true", help="Статус planned вместо ready")
    common(p)
    p.set_defaults(fn=cmd_task_new)
    for action, help_text in (("start", "Взять в работу"), ("ready", "Готова к старту"), ("block", "Заблокировать (--reason)"),
                              ("review", "На ревью"), ("done", "Завершить с результатом (--reason, --evidence)"),
                              ("close", "Закрыть без находки (нужен записанный поиск)"),
                              ("consent", "Решение пользователя по платному/внешнему (--granted|--denied --by)")):
        p = g.add_parser(action, help=help_text)
        p.add_argument("id")
        p.add_argument("--reason")
        p.add_argument("--evidence")
        p.add_argument("--next")
        p.add_argument("--granted", action="store_true")
        p.add_argument("--denied", action="store_true")
        p.add_argument("--by")
        common(p)
        p.set_defaults(fn=cmd_task_action, action=action)

    g = sub.add_parser("hypothesis", help="Гипотезы").add_subparsers(dest="sub", required=True)
    p = g.add_parser("status", help="Решение по гипотезе с обоснованием (accepted/rejected — после ревью)")
    p.add_argument("id")
    p.add_argument("status", choices=["open", "testing", "supported", "weakened", "rejected", "parked", "accepted"])
    p.add_argument("--reason", required=True)
    p.add_argument("--reopen", help="Условия повторного открытия")
    common(p)
    p.set_defaults(fn=cmd_hypothesis_status)

    g = sub.add_parser("search", help="Журнал поиска").add_subparsers(dest="sub", required=True)
    p = g.add_parser("add", help="Записать поиск (и пустой); повтор без --new-basis запрещён")
    for opt in SEARCH_MAP:
        p.add_argument("--" + opt.replace("_", "-"), dest=opt, required=opt in ("source", "result"))
    common(p)
    p.set_defaults(fn=cmd_search_add)
    p = g.add_parser("import", help="Локальная выдача manual/FamilySearch/GWAR → наводки и журнал, без дублей")
    p.add_argument("file")
    p.add_argument("--goal", required=True)
    p.add_argument("--task")
    p.add_argument("--new-basis")
    p.add_argument("--dry-run", action="store_true")
    common(p)
    p.set_defaults(fn=cmd_search_import)
    p = g.add_parser("familysearch", help="Поиск по сохранённым фрагментам FamilySearch (без сети)")
    p.add_argument("files", nargs="+")
    p.add_argument("--surnames", nargs="+", default=[])
    p.add_argument("--beacons", nargs="+", default=[])
    p.add_argument("--config")
    p.add_argument("--out", help="Новый файл выдачи (без перезаписи); иначе JSON в stdout")
    common(p)
    p.set_defaults(fn=cmd_search_familysearch)
    gwar_parser = g.add_parser('gwar', help='Первая мировая: поиск GWAR и сравнение сохранённых карточек')
    gwar_sub = gwar_parser.add_subparsers(dest='gwar_action', required=True)
    p = gwar_sub.add_parser('access', help='Проверить HTTPS и API синтетическим запросом, без личных сведений')
    common(p)
    p.set_defaults(fn=cmd_search_gwar)
    for action in ('search', 'volost'):
        p = gwar_sub.add_parser(action, help='Поиск по человеку/месту' if action == 'search' else 'Поиск по волости/губернии')
        if action == 'search':
            for flag in ('surname', 'given', 'patronymic', 'event-place', 'regiment', 'birth-place', 'gubernia'):
                p.add_argument('--'+flag, help='Поле сайта: место жительства/призыва; не доказанное место рождения'
                               if flag == 'birth-place' else None)
        else:
            p.add_argument('--volost', required=True)
            p.add_argument('--gubernia', required=True)
        p.add_argument('--kind', nargs='+', choices=['all', 'reports', 'hospitals', 'awards', 'pows'], default=['all'])
        p.add_argument('--max-records', type=int, default=1000)
        p.add_argument('--out', required=True, help='Приватный JSON; повтор того же запроса продолжает контрольную точку')
        common(p)
        p.set_defaults(fn=cmd_search_gwar)
    p = gwar_sub.add_parser('page', help='Метаданные выбранных pages_id и адреса сканов, без скачивания изображений')
    p.add_argument('--pages', nargs='+', type=int, required=True)
    p.add_argument('--out', required=True, help='Новый приватный JSON')
    common(p)
    p.set_defaults(fn=cmd_search_gwar)
    for action in ('places', 'surnames'):
        p = gwar_sub.add_parser(action, help='Сравнение написаний в сохранённых выдачах, без сети')
        p.add_argument('--input', dest='inputs', nargs='+', required=True)
        p.add_argument('--target', dest='gwar_target', help='Название/фамилия для ранжирования; сходство не устанавливает тождество')
        p.add_argument('--out', help='Новый файл; иначе JSON в stdout')
        common(p)
        p.set_defaults(fn=cmd_search_gwar)
    p = g.add_parser("check", help="Был ли уже такой безрезультатный поиск")
    p.add_argument("--source", required=True)
    p.add_argument("--query")
    p.add_argument("--period")
    common(p)
    p.set_defaults(fn=cmd_search_check)

    g = sub.add_parser("review", help="Независимое ревью").add_subparsers(dest="sub", required=True)
    for action in ("request", "checklist", "submit", "decide"):
        p = g.add_parser(action)
        p.add_argument("id")
        p.add_argument("--reviewer")
        p.add_argument("--for", dest="decision", choices=["accepted", "rejected", "strongly-corroborated", "merge"],
                       help="Какое решение проверяется (обязательно, чтобы ревью разрешило это решение)")
        p.add_argument("--verdict", choices=["passed", "failed", "needs-work"])
        p.add_argument("--findings")
        p.add_argument("--checked", help="Прочитанные первичные источники A-…;A-…")
        p.add_argument("--by")
        p.add_argument("--reject", action="store_true")
        p.add_argument("--note")
        common(p)
        p.set_defaults(fn=cmd_review, action=action)

    g = sub.add_parser("request", help="Запросы в архивы").add_subparsers(dest="sub", required=True)
    p = g.add_parser("add")
    p.add_argument("--recipient", required=True)
    p.add_argument("--subject", required=True)
    p.add_argument("--task")
    p.add_argument("--channel", choices=["gov-portal", "archive-portal", "email", "post", "in-person", "other"])
    p.add_argument("--text", help="Файл с текстом в папке дела")
    p.add_argument("--cost")
    p.add_argument("--ready", action="store_true")
    common(p)
    p.set_defaults(fn=cmd_request, action="add")
    p = g.add_parser("sent")
    p.add_argument("id")
    p.add_argument("--date")
    p.add_argument("--number")
    p.add_argument("--due")
    common(p)
    p.set_defaults(fn=cmd_request, action="sent")
    p = g.add_parser("answer")
    p.add_argument("id")
    p.add_argument("--artifacts", help="Ответ, зарегистрированный как источник")
    p.add_argument("--refused", action="store_true")
    common(p)
    p.set_defaults(fn=cmd_request, action="answer")

    g = sub.add_parser("agents", help="Роли агентов").add_subparsers(dest="sub", required=True)
    p = g.add_parser("install", help="roles/*.md → .claude/agents и .codex/agents")
    p.add_argument("--target", help="Куда (по умолчанию — папка дела)")
    p.add_argument("--set", default="research", choices=["research", "dev", "all"])
    p.add_argument("--claude", action="store_true")
    p.add_argument("--codex", action="store_true")
    common(p)
    p.set_defaults(fn=cmd_agents_install)

    g = sub.add_parser("hooks", help="Git-хуки дела").add_subparsers(dest="sub", required=True)
    p = g.add_parser("install", help="post-commit: пересобрать сайт (и выложить, если --publish-to)")
    p.add_argument("--profile", default="private", choices=["private", "public"])
    p.add_argument("--publish-to")
    p.add_argument("--password-protected", action="store_true", help="Подтверждение: приватная выкладка только за паролем")
    p.add_argument("--force", action="store_true", help="Перезаписать чужой post-commit")
    common(p)
    p.set_defaults(fn=cmd_hooks_install)


def cmd_site_theme(args) -> int:
    case = _case(args)
    if args.action == "init":
        made = site.theme_init(case, args.full)
        print("\n".join(f"✓ {p.relative_to(case.root)}" for p in made) or "Тема уже есть")
        print("Пересобрать: kin site build. Удачные правки страницы — kin site theme diff → перенести в набор.")
    else:
        print(site.theme_diff(case))
    return 0


def add_site_publish(site_sub, common) -> None:
    p = site_sub.add_parser('check', help='Проверить галерею и раскладку готовой сборки (только чтение)')
    p.add_argument('--profile', choices=['public', 'private'], default='private')
    p.add_argument('--matrix', action='store_true', help='Все люди в фокусе и семейные фильтры во всех режимах')
    common(p)
    p.set_defaults(fn=cmd_site_check)

    p = site_sub.add_parser("documents", help="Диагностика документов реестра или готового экспорта (только чтение)")
    p.add_argument("--scope", choices=["registry", "published"], default="registry")
    p.add_argument("--profile", choices=["public", "private"], default="public")
    p.add_argument("--export", help="Путь к готовому tree.json; только --scope published")
    p.add_argument("--compare", help="Предыдущий JSON-отчёт той же области и профиля")
    p.add_argument("--categories", help="CSV: item_id,artifact_id,category; только пометки отчёта")
    common(p)
    p.set_defaults(fn=cmd_site_documents)

    p = site_sub.add_parser("theme", help="Личное оформление сайта дела: init [--full] | diff")
    p.add_argument("action", choices=["init", "diff"])
    p.add_argument("--full", action="store_true", help="Копия всей страницы, а не только custom.css")
    common(p)
    p.set_defaults(fn=cmd_site_theme)

    p = site_sub.add_parser("publish", help="Собрать с проверками и скопировать в папку веб-сервера")
    p.add_argument("--profile", default="public", choices=["private", "public"])
    p.add_argument("--to")
    p.add_argument("--password-protected", action="store_true", help="Подтверждение: private выкладывается только за паролем")
    p.add_argument("--dry-run", action="store_true")
    common(p)
    p.set_defaults(fn=cmd_site_publish)


__all__ = ["add_commands", "add_site_publish", "install_agents", "REGISTERS", "argparse"]
