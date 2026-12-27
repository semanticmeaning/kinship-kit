"""Проверенная выкладка папки целиком; переносимо между POSIX и Windows.

Два rename не составляют атомарный обмен: между ними возможен короткий 404.
Смешанная версия никогда не копируется в live. Каталог состояния — вне web root.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import stat
import sys
import tempfile
from pathlib import Path, PurePosixPath

from . import __version__, audit, person_search, site
from .store import Case, KinError

MANIFEST = ".kin-publish.json"


def _plain(path: Path) -> None:
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or
            not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
        raise KinError(f"{path}: ссылки, junction и специальные файлы при выкладке не поддерживаются")


def _files(root: Path) -> list[Path]:
    """Без следования по ссылкам, включая junction в Python 3.10 на Windows."""
    _plain(root)
    result = []
    for path in sorted(root.iterdir()):
        _plain(path)
        result.extend(_files(path) if path.is_dir() else [path])
    return result


def input_digest(case: Case, profile: str) -> str:
    """Отпечаток входов, а не разрешение на возврат произвольной старой копии.

Любая правка входов запрещает автоматический откат. Сырой журнал и производные
сборки исключены: сама публикация не должна менять отпечаток. Учитывается стабильный
признак действительности обязательного ревью принятых H, зависящий от журнала.
"""
    digest = hashlib.sha256()
    digest.update(json.dumps([str(case.root), profile, __version__]).encode())
    digest.update(json.dumps(person_search.review_inputs(case), sort_keys=True).encode())
    paths = [case.root / "case.json"]
    for name in ("registry", "sources", "stories", "theme", "drafts/_accepted"):
        root = case.root / name
        if root.exists() or root.is_symlink():
            paths.extend(_files(root))
    for path in sorted(paths):
        _plain(path)
        digest.update(json.dumps([path.relative_to(case.root).as_posix(), _hash(path)]).encode())
    return digest.hexdigest()


def _hash(path: Path) -> str:
    content = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            content.update(block)
    return content.hexdigest()


def _manifest(root: Path) -> dict:
    if root.is_symlink():
        _plain(root)
    if not root.exists():
        return {"files": []}
    _plain(root)
    path = root / MANIFEST
    if not any(root.iterdir()):
        return {"files": []}
    try:
        _plain(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        files = data["files"]
        if data.get("profile") not in ("public", "private") or not isinstance(files, list):
            raise ValueError
        seen = set()
        for value in files:
            if not isinstance(value, str):
                raise ValueError
            rel = PurePosixPath(value)
            if (not value or rel.is_absolute() or rel.as_posix() != value or
                    any(p in (".", "..") or any(c in p for c in ':\\<>"|?*') or
                        any(ord(c) < 32 for c in p) or p.endswith((".", " "))
                        or PurePosixPath(p).name.upper().split(".")[0] in
                        {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                         *(f"LPT{i}" for i in range(1, 10))} for p in rel.parts) or
                    value == MANIFEST or value in seen):
                raise ValueError
            seen.add(value)
        for value in seen:
            if any(parent.as_posix() in seen for parent in PurePosixPath(value).parents):
                raise ValueError
        return data
    except (OSError, ValueError, KeyError, TypeError):
        raise KinError(f"{path}: нет корректного манифеста kin site publish — разберитесь вручную") from None


@contextlib.contextmanager
def _locked(target: Path):
    state = target.parent / f".{target.name}.kin-publish"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    _plain(state)
    if os.name != "nt" and (state.stat().st_mode & 0o077 or state.stat().st_uid != os.getuid()):
        raise KinError(f"{state}: каталог состояния должен принадлежать вам и иметь права 0700")
    lock = state / "lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise KinError(f"Выкладка занята: {lock}. После аварии сначала проверьте процесс и каталог previous; "
                       "затем удалите пустой lock вручную. Старую копию автоматически не возвращайте.") from None
    try:
        yield state
    finally:
        lock.rmdir()


def _cleanup(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        print(f"предупреждение: не удалось убрать {path}: {error}", file=sys.stderr)


def _withdraw(target: Path, previous: Path) -> None:
    if previous.exists() or previous.is_symlink():
        retired = previous.with_name(f"retired-{secrets.token_hex(12)}")
        try:
            os.replace(previous, retired)
        except OSError as error:
            quarantine = previous.with_name(f"quarantine-{secrets.token_hex(12)}")
            os.replace(target, quarantine)
            raise KinError(f"Сайт закрыт в {quarantine}: прежняя копия {previous} занята. "
                           "Остановите выкладку, проверьте копии и перенесите актуальную закрытую копию "
                           "на место previous перед повторной публикацией; в live её не возвращайте.") from error
        print(f"предупреждение: более ранняя копия сохранена в {retired}; проверьте и удалите её вручную", file=sys.stderr)
    os.replace(target, previous)


def _ownership(src: Path, dest: Path) -> None:
    if os.name != "nt":
        before, after = src.stat(), dest.stat()
        if (before.st_uid, before.st_gid) != (after.st_uid, after.st_gid):
            try:
                os.chown(dest, before.st_uid, before.st_gid)
            except OSError as error:
                raise KinError(f"{dest}: не удалось сохранить владельца/группу {src}; "
                               "подготовьте права папки для пользователя выкладки") from error


def _metadata(src: Path, dest: Path) -> None:
    _ownership(src, dest)
    # После chown восстанавливаются также mode/setgid и доступные xattrs/ACL POSIX.
    shutil.copystat(src, dest)


def _copy_preserving(src, dest):
    result = shutil.copy2(src, dest)
    _metadata(Path(src), Path(dest))
    return result


def publish(case: Case, profile: str, target: Path, *, dry_run: bool = False) -> list[str]:
    """Один писатель на дело и цель. При отзыве/неясности старый сайт закрывается до аудита."""
    with case.lock(), _locked(target) as state:
        previous = state / "previous"
        base = target if target.exists() else previous
        old = _manifest(base)
        owned = set(old["files"])
        try:
            digest = input_digest(case, profile)
        except Exception:
            # Неизвестный формат/декодирование новых входов ревью — тоже неясная актуальность.
            if not dry_run and target.exists():
                _withdraw(target, previous)
                print("Старая публикация закрыта: не удалось проверить актуальность входов.", file=sys.stderr)
            raise
        safe = old.get("input_digest") == digest and old.get("profile") == profile
        if not dry_run and target.exists() and not safe:
            _withdraw(target, previous)
            base = previous
            print("Старая публикация закрыта до проверки изменённых входов; откат к ней запрещён.", file=sys.stderr)
        if target.exists() and previous.exists():
            raise KinError(f"{previous}: осталась прежняя копия; проверьте и уберите её перед новой выкладкой")
        pending = list(state.glob("quarantine-*"))
        if pending:
            raise KinError(f"{pending[0]}: осталась закрытая актуальная копия; проверьте previous и "
                           "перенесите её на место previous перед повторной выкладкой")
        # mkdir учитывает umask; mkdtemp принудительно дал бы 0700 новому live.
        stage = state / f"stage-{secrets.token_hex(12)}"
        stage.mkdir()
        built = Path(tempfile.mkdtemp(prefix="build-", dir=state))
        try:
            if base.exists():
                _files(base)
                if any(p.name.casefold() == ".git" for p in base.iterdir()):
                    raise KinError("Git-метаданные нельзя хранить в корне раздачи: перенесите выкладку в папку docs "
                                   "репозитория (рецепт и переход — docs/deploy.md)")
            res = audit.run(case)
            if res["errors"]:
                raise KinError(f"Публикация остановлена: ошибок аудита {len(res['errors'])} (kin audit)")
            site.build_into(case, profile, built, strict_layout=True)
            files = [p.relative_to(built).as_posix() for p in _files(built)]
            if base.exists():
                shutil.copytree(base, stage, dirs_exist_ok=True, copy_function=_copy_preserving)
                # До создания файлов: setgid у существующих папок должен задать группу новым файлам.
                for src in [p for p in base.rglob("*") if p.is_dir()] + [base]:
                    _metadata(src, stage / src.relative_to(base))
            for rel in old["files"] + [MANIFEST]:
                path = stage / rel
                if path.is_file():
                    path.unlink()
            for rel in files:
                dest = stage / rel
                if dest.exists():
                    raise KinError(f"{rel}: новый файл пересекается с чужим файлом или каталогом — разберите вручную")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(built / rel, dest)
                if rel in owned and (base / rel).is_file():
                    # Прежде copy2 писала в старый inode и сохраняла его владельца/группу.
                    _ownership(base / rel, dest)
                if _hash(dest) != _hash(built / rel):
                    raise KinError(f"{rel}: копия не совпала с проверенной сборкой")
            site.validate(case, profile, stage, layout=False,
                          approved_docs={f for f in files if f.startswith("docs/")})
            (stage / MANIFEST).write_text(json.dumps({"profile": profile, "files": files, "input_digest": digest},
                                                   ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            # Ручная правка файлов вне Case.lock тоже не должна проскочить во время сборки.
            if input_digest(case, profile) != digest:
                if not dry_run and target.exists():
                    _withdraw(target, previous)
                raise KinError("Входы изменились во время сборки: сайт закрыт; повторите выкладку")
            if dry_run:
                return files
            if target.exists():
                os.replace(target, previous)
            try:
                os.replace(stage, target)
            except BaseException:
                if safe and previous.exists():
                    try:
                        os.replace(previous, target)
                    except OSError as error:
                        raise KinError(f"Сбой замены и отката: {error}. Сайт закрыт; копия в {previous}. "
                                       "Повторите проверенную выкладку.") from error
                raise
            _cleanup(previous)
            return files
        except BaseException:
            if not dry_run and target.exists():
                try:
                    unchanged = input_digest(case, profile) == digest
                except Exception:
                    unchanged = False
                if not unchanged:
                    _withdraw(target, previous)
                    print("Сайт закрыт: входы изменились во время неудачной сборки; откат запрещён.", file=sys.stderr)
            raise
        finally:
            _cleanup(stage)
            _cleanup(built)
