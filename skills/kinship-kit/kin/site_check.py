"""Read-only browser checks of built data, using only the bundled trusted template."""
from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import http.server
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
from pathlib import Path

from . import site
from .store import KinError


def _tree_path(out: Path) -> Path:
    tree = out / 'tree.json'
    if not tree.resolve().is_relative_to(out.resolve()):
        raise KinError('tree.json должен находиться внутри папки сборки.')
    return tree


def _copy_data(out: Path, root: Path) -> None:
    tree = _tree_path(out)
    data = json.loads(tree.read_text(encoding='utf-8'))
    (root / 'tree.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    for aid, artifact in data.get('arts', {}).items():
        for file in artifact.get('files', []):
            name = file['n']
            if not isinstance(aid, str) or aid in {'.', '..'} or Path(aid).name != aid or '/' in aid or '\\' in aid \
                    or not isinstance(name, str) or name in {'.', '..'} or Path(name).name != name or '/' in name or '\\' in name:
                raise KinError('Недопустимый путь документа в tree.json.')
            src = out / 'docs' / aid / name
            if src.is_file() and src.resolve().is_relative_to(out.resolve()):
                dest = root / 'docs' / aid / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)
    for folder in ('fonts', 'icons'):
        shutil.copytree(site.WEB / folder, root / folder)


def probe(out: Path, language: str, width: int, height: int, matrix: bool) -> dict:
    chrome = site.find_chrome()
    if not chrome:
        return {'complete': False, 'unavailable': 'Chrome/Chromium не найден', 'errors': []}
    result, ready = {}, threading.Event()
    with tempfile.TemporaryDirectory(prefix='kin-site-check.') as tmp:
        root = Path(tmp) / 'site'
        root.mkdir()
        _copy_data(out, root)
        page = site.translate((site.WEB / 'index.html').read_text(encoding='utf-8'), language)
        token = secrets.token_urlsafe(32)
        options = json.dumps({'matrix': matrix, 'token': token})
        checker = (site.WEB / 'check-site.js').read_text(encoding='utf-8')
        page = page.replace('</body>', '<script>window.KIN_CHECK_OPTIONS=' + options +
                            ';</script><script>' + checker + '</script></body>')
        scripts = re.findall(r'<script>(.*?)</script>', page, re.S)
        hashes = ' '.join("'sha256-" + base64.b64encode(hashlib.sha256(s.encode('utf-8')).digest()).decode('ascii') + "'"
                          for s in scripts)
        (root / 'index.html').write_bytes(page.encode('utf-8'))

        class Handler(site._Quiet):
            def end_headers(self):
                # Only toolkit JS runs. PDF frame URLs are checked, bytes fetched separately.
                self.send_header('Content-Security-Policy', f"default-src 'self'; script-src {hashes}; "
                                 "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'none'; "
                                 "object-src 'none'; base-uri 'none'; form-action 'none'")
                self.send_header('X-Content-Type-Options', 'nosniff')
                super().end_headers()

            def do_GET(self):
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    super().do_GET()

            def do_POST(self):
                if not self._host_ok() or self.path != '/__kin_check' \
                        or self.headers.get('Origin') != f'http://127.0.0.1:{port}' \
                        or not secrets.compare_digest(self.headers.get('X-Kin-Check', ''), token):
                    self.send_error(421)
                    return
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 16_000_000:
                        raise ValueError('size')
                    value = json.loads(self.rfile.read(size))
                    if not isinstance(value, dict):
                        raise ValueError('object expected')
                except (ValueError, OSError):
                    self.send_error(400)
                    return
                result.update(value)
                self.send_response(204)
                self.end_headers()
                ready.set()

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
        port = srv.server_address[1]
        Handler.allowed_hosts = frozenset({f'127.0.0.1:{port}', f'localhost:{port}'})
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        cmd = [chrome, '--headless=new', '--disable-gpu', '--no-first-run', '--disable-background-networking',
               '--disable-dev-shm-usage', f'--user-data-dir={tmp}/chrome', f'--window-size={width},{height}',
               f'http://127.0.0.1:{port}/index.html']
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            cmd.insert(1, '--no-sandbox')
        proc = None
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    start_new_session=os.name != 'nt')
            if not ready.wait(120):
                return {'complete': False, 'unavailable': 'Проверка не завершилась за 120 секунд', 'errors': []}
        except OSError as e:
            return {'complete': False, 'unavailable': str(e), 'errors': []}
        finally:
            if proc:
                if os.name == 'nt':
                    with contextlib.suppress(OSError, subprocess.SubprocessError):
                        subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
                    if proc.poll() is None:
                        proc.terminate()
                else:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                if os.name != 'nt':
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=3)
    return result


def run(out: Path, *, matrix: bool = False) -> dict:
    if not _tree_path(out).is_file():
        raise KinError('Готовая сборка не найдена: сначала kin site build --profile <профиль>.')
    views = []
    for language in ('ru', 'en'):
        for width, height in ((1440, 1000), (390, 844)):
            views.append({'language': language, 'viewport': [width, height], **probe(out, language, width, height, matrix)})
    complete = all(v.get('complete') for v in views)
    errors = sum(len(v.get('errors', [])) for v in views)
    return {'status': 'incomplete' if not complete else 'fail' if errors else 'pass', 'content_audit': 'not-run',
            'template': 'bundled', 'custom_theme_checked': False, 'matrix': matrix, 'views': views,
            'errors': errors, 'limits': ['PDF: URL страницы и загрузка байтов; не визуальное чтение PDF.',
                                       'Эмуляция desktop/mobile; без проверки на физическом телефоне.',
                                       'Исторический смысл и независимый перечень ожидаемых привязок проверяются отдельно.']}
