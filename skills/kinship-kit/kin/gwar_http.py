"""Bounded read-only requests to GWAR; scoped CA trust, cookies only in memory.

Adapted from research_common.py / gwar.py, ex-ussr-kinship-research 1.46.0,
© 2026 Denis Shiryaev, MIT (LICENSE). No global TLS changes or access workarounds.
"""
from __future__ import annotations

import http.client
import http.cookiejar
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__
from .search_leads import _bad_constant, _object
from .store import KinError

BASE = 'https://gwar.mil.ru'
MAX_RESPONSE = 16 * 1024 * 1024
PATHS = {'/heroes/', '/gt_data/?builder=Heroes', '/gt_data/?builder=HeroesStranitsa'}


class SourceError(KinError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != 'https' or parsed.netloc != 'gwar.mil.ru' or req.get_method() == 'POST':
            raise SourceError('GWAR перенаправляет запрос; проверьте доступ и формат API в браузере.', code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class SourceClient:
    def __init__(self):
        context = ssl.create_default_context()
        for name in ('russian_trusted_root_ca.pem', 'russian_trusted_sub_ca.pem'):
            path = Path(__file__).parent / 'ca' / name
            if not path.is_file():
                raise SourceError('Отсутствуют сертификаты GWAR; переустановите навык. Проверка TLS не отключается.')
            context.load_verify_locations(cafile=str(path))
        self.opener = urllib.request.build_opener(SameOriginRedirect(),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), urllib.request.HTTPSHandler(context=context))
        self.last_request = 0.0

    def request(self, path, body=None, as_json=True):
        if path not in PATHS or (body is None) != (path == '/heroes/'):
            raise SourceError('Разрешены только главная форма и поисковые POST GWAR.')
        data = None if body is None else json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')
        headers = {'User-Agent': f'kinship-kit/{__version__} (source research)',
                   'Accept': 'application/json' if as_json else 'text/html', 'Accept-Encoding': 'identity'}
        if data is not None:
            headers.update({'Content-Type': 'application/json', 'Origin': BASE, 'Referer': BASE+'/heroes/'})
        time.sleep(max(0, .4 - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        req = urllib.request.Request(BASE+path, data=data, headers=headers)
        try:
            with self.opener.open(req, timeout=45) as response:
                raw = response.read(MAX_RESPONSE+1)
                if len(raw) > MAX_RESPONSE:
                    raise SourceError('Ответ GWAR превышает 16 MiB; состояние сохранено, уменьшите объём запроса.')
                text = raw.decode('utf-8-sig')
        except urllib.error.HTTPError as e:
            # No retries for access limits, CAPTCHA or unavailable source.
            e.close()
            raise SourceError(f'HTTP {e.code}: запросы GWAR остановлены; проверьте доступ или повторите позже.', e.code) from e
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as e:
            raise SourceError('Ошибка сети/TLS GWAR; проверьте доступ, цепочку и срок сертификатов.') from e
        except UnicodeError as e:
            raise SourceError('Ответ GWAR не является UTF-8; формат источника не подтверждён.') from e
        if re.search(r'<(?:iframe|div|form)[^>]*(?:smartcaptcha|g-recaptcha|captcha-container|challenge-platform)', text, re.I):
            raise SourceError('GWAR показывает проверку доступа; её проходит пользователь в браузере.', 403)
        if not as_json:
            return text
        if text.lstrip().startswith('<'):
            raise SourceError('Вместо JSON GWAR вернул страницу: проверьте вход или проверку доступа в браузере.', 403)
        try:
            data = json.loads(text, object_pairs_hook=_object, parse_constant=_bad_constant)
            json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
            return data
        except (ValueError, RecursionError, KinError) as e:
            raise SourceError('Некорректный JSON GWAR; формат источника не подтверждён.') from e
