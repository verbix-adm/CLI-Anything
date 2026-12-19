"""Browser backend: drives the real Simpllis web app with Playwright.

Simpllis ships no public API, so the browser is the "real software" this
harness controls. It is used for three things:

1. ``login``   — fill the real login form, then snapshot cookies, storage and
                 the auth headers the front-end sends to its JSON backend.
2. ``crawl``   — visit pages while recording every XHR/fetch call
                 (Phase 1 "map GUI actions to API calls" of CLI-Anything).
3. ``scrape_tables`` — read HTML tables as a last-resort data source.

Day-to-day data reads then go through plain HTTP (``simpllis_backend``),
replaying the captured session, so the browser only runs at login time.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from typing import Any, Iterable
from urllib.parse import parse_qs, urljoin, urlparse

from . import config

STANDARD_HEADERS = {
    "accept", "accept-encoding", "accept-language", "cache-control", "connection", "content-length",
    "content-type", "cookie", "host", "origin", "pragma", "referer", "user-agent", "priority",
    "if-none-match", "if-modified-since", "upgrade-insecure-requests", "dnt",
}
SECRET_KEYS = re.compile(r"pass(word)?|senha|secret", re.I)
JWT_RE = re.compile(r"^(Bearer\s+)?[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}$")
LOGOUT_RE = re.compile(r"logout|sair|signout|sign-out|exit", re.I)


class LoginError(RuntimeError):
    pass


class BrowserUnavailable(RuntimeError):
    pass


def _import_playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError as exc:  # pragma: no cover - depends on install
        raise BrowserUnavailable(
            "Playwright não está instalado. Rode:\n"
            "  pip install playwright\n"
            "  python -m playwright install chromium"
        ) from exc
    from playwright.sync_api import sync_playwright

    return sync_playwright


def _launch(p, headless: bool):
    kwargs: dict[str, Any] = {"headless": headless}
    exe = config.chromium_path()
    channel = config.browser_channel()
    if exe:
        kwargs["executable_path"] = exe
    elif channel:
        kwargs["channel"] = channel
    try:
        return p.chromium.launch(**kwargs)
    except Exception as exc:  # pragma: no cover - depends on install
        raise BrowserUnavailable(
            f"Não consegui abrir o Chromium ({exc}).\n"
            "Rode 'python -m playwright install chromium' ou defina SIMPLLIS_CHROMIUM_PATH / "
            "SIMPLLIS_BROWSER_CHANNEL=chrome."
        ) from exc


def _scrub(value: Any) -> Any:
    """Remove passwords from captured request bodies."""
    if isinstance(value, dict):
        return {k: ("***" if SECRET_KEYS.search(str(k)) else _scrub(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _scrub_text(text: str | None) -> str | None:
    if not text:
        return text
    try:
        return json.dumps(_scrub(json.loads(text)), ensure_ascii=False)
    except (ValueError, TypeError):
        return re.sub(r"((?:pass(?:word)?|senha)[^=&]*=)[^&]*", r"\1***", text, flags=re.I)


class TrafficRecorder:
    """Collects XHR/fetch traffic and the auth headers the SPA sends."""

    def __init__(self, max_body_chars: int = 60000):
        self.records: list[dict[str, Any]] = []
        self.auth_headers: dict[str, str] = {}
        self.api_hosts: Counter[str] = Counter()
        self.max_body_chars = max_body_chars
        self.current_page: str | None = None

    def attach(self, context) -> None:
        context.on("requestfinished", self._on_finished)
        context.on("requestfailed", self._on_failed)

    def _base_record(self, request) -> dict[str, Any]:
        try:
            headers = request.all_headers()
        except Exception:
            headers = dict(request.headers)
        custom = {k: v for k, v in headers.items() if k.lower() not in STANDARD_HEADERS and not k.startswith(":")
                  and not k.lower().startswith("sec-")}
        return {
            "ts": time.time(),
            "page": self.current_page,
            "method": request.method,
            "url": request.url,
            "resource_type": request.resource_type,
            "request_headers": custom,
            "post_data": _scrub_text(request.post_data),
        }

    def _on_finished(self, request) -> None:
        if request.resource_type not in ("xhr", "fetch"):
            return
        rec = self._base_record(request)
        host = urlparse(request.url).netloc
        self.api_hosts[host] += 1
        for k, v in rec["request_headers"].items():
            self.auth_headers[k] = v
        try:
            response = request.response()
        except Exception:
            response = None
        if response is not None:
            rec["status"] = response.status
            rec["content_type"] = response.headers.get("content-type", "")
            try:
                if "json" in rec["content_type"]:
                    rec["json"] = _scrub(response.json())
                else:
                    rec["text"] = (response.text() or "")[: self.max_body_chars]
            except Exception as exc:  # body may be gone after navigation
                rec["body_error"] = str(exc)[:200]
        self.records.append(rec)

    def _on_failed(self, request) -> None:
        if request.resource_type not in ("xhr", "fetch"):
            return
        rec = self._base_record(request)
        rec["failed"] = request.failure
        self.records.append(rec)


def _first_visible(page, selectors: Iterable[str]):
    for sel in selectors:
        loc = page.locator(sel)
        try:
            count = loc.count()
        except Exception:
            continue
        for i in range(count):
            item = loc.nth(i)
            try:
                if item.is_visible():
                    return item
            except Exception:
                continue
    return None


EMAIL_SELECTORS = [
    "input[type=email]",
    "input[name*=email i]", "input[id*=email i]", "input[formcontrolname*=email i]",
    "input[name*=login i]", "input[id*=login i]",
    "input[name*=usuario i]", "input[id*=usuario i]",
    "input[type=text]",
]
PASSWORD_SELECTORS = ["input[type=password]"]
SUBMIT_SELECTORS = [
    "button[type=submit]", "input[type=submit]",
    "button:has-text('Entrar')", "button:has-text('Acessar')", "button:has-text('Login')",
]
ERROR_SELECTORS = [".alert", ".toast", ".invalid-feedback", ".error", "[role=alert]", ".swal2-html-container"]


def _visible_error(page) -> str | None:
    for sel in ERROR_SELECTORS:
        loc = _first_visible(page, [sel])
        if loc is not None:
            try:
                text = loc.inner_text().strip()
            except Exception:
                text = ""
            if text:
                return text[:300]
    return None


def _storage_dump(page) -> dict[str, dict[str, str]]:
    try:
        return page.evaluate(
            """() => {
                const dump = (s) => { const o = {}; for (let i = 0; i < s.length; i++) { const k = s.key(i); o[k] = s.getItem(k); } return o; };
                return {local: dump(window.localStorage), session: dump(window.sessionStorage)};
            }"""
        )
    except Exception:
        return {"local": {}, "session": {}}


def _guess_token(storage: dict[str, dict[str, str]]) -> str | None:
    for bucket in ("local", "session"):
        for key, value in (storage.get(bucket) or {}).items():
            if not isinstance(value, str):
                continue
            candidates = [value]
            try:  # tokens are often stored inside a JSON blob
                parsed = json.loads(value)
                if isinstance(parsed, dict):
                    candidates += [v for v in parsed.values() if isinstance(v, str)]
            except ValueError:
                pass
            for cand in candidates:
                cand = cand.strip().strip('"')
                if JWT_RE.match(cand) and ("token" in key.lower() or "auth" in key.lower() or cand.count(".") == 2):
                    return cand if cand.lower().startswith("bearer ") else f"Bearer {cand}"
    return None


def _snapshot(context, page, recorder: TrafficRecorder, base_url: str) -> dict[str, Any]:
    storage = _storage_dump(page)
    headers = dict(recorder.auth_headers)
    guessed = False
    if not any(k.lower() in ("authorization", "x-access-token", "x-auth-token", "token") for k in headers):
        token = _guess_token(storage)
        if token:
            headers["Authorization"] = token
            guessed = True
    return {
        "base_url": base_url,
        "landing_url": page.url,
        "created_at": time.time(),
        "cookies": context.cookies(),
        "headers": headers,
        "headers_guessed": guessed,
        "api_hosts": dict(recorder.api_hosts.most_common()),
        "storage_keys": {k: sorted(v.keys()) for k, v in storage.items()},
    }


def login(
    email: str,
    password: str,
    base_url: str | None = None,
    headless: bool = True,
    recorder: TrafficRecorder | None = None,
    timeout_ms: int = 45000,
) -> dict[str, Any]:
    """Log into Simpllis with the real login form and return a session snapshot."""
    base_url = (base_url or config.base_url()).rstrip("/")
    recorder = recorder or TrafficRecorder()
    sync_playwright = _import_playwright()
    with sync_playwright() as p:
        browser = _launch(p, headless)
        context = browser.new_context(locale="pt-BR", viewport={"width": 1440, "height": 900})
        recorder.attach(context)
        page = context.new_page()
        recorder.current_page = base_url + config.LOGIN_PATH
        page.goto(base_url + config.LOGIN_PATH, wait_until="domcontentloaded", timeout=timeout_ms)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass

        if page.locator("iframe[src*=recaptcha], iframe[src*=hcaptcha], .g-recaptcha").count():
            raise LoginError("A página de login tem CAPTCHA; faça login com --headed uma vez.")

        email_input = _first_visible(page, EMAIL_SELECTORS)
        password_input = _first_visible(page, PASSWORD_SELECTORS)
        if email_input is None or password_input is None:
            raise LoginError(f"Não achei os campos de login em {page.url}")
        email_input.fill(email)
        password_input.fill(password)
        submit = _first_visible(page, SUBMIT_SELECTORS)
        if submit is not None:
            submit.click()
        else:
            password_input.press("Enter")

        try:
            page.wait_for_url(lambda url: config.LOGIN_PATH not in url, timeout=timeout_ms)
        except Exception as exc:
            msg = _visible_error(page) or "o site continuou na tela de login"
            raise LoginError(f"Login no Simpllis falhou: {msg}") from exc
        try:
            page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        recorder.current_page = page.url
        snap = _snapshot(context, page, recorder, base_url)
        context.storage_state(path=str(config.storage_state_file()))
        browser.close()
    return snap


def _chrome_instalado() -> bool:
    """Google Chrome installed on Windows, where Playwright's "chrome" channel looks for it."""
    for var in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.environ.get(var)
        if base and os.path.isfile(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")):
            return True
    return False


def _canal_padrao() -> str | None:
    """On Windows, the Google Chrome the store already uses for the Simpllis (location included);
    without it, the Edge that ships with Windows. No browser download either way."""
    import sys

    if config.chromium_path() or config.browser_channel():
        return config.browser_channel()
    if not sys.platform.startswith("win"):
        return None
    return "chrome" if _chrome_instalado() else "msedge"


LOGAR_PATH = "/login/logar"


def credenciais_do_login(post_data: str | None) -> tuple[str | None, str | None]:
    """E-mail and password from the body the Simpllis login page sends (JSON or a form)."""
    if not post_data:
        return None, None
    try:
        corpo = json.loads(post_data)
    except ValueError:
        corpo = {k: v[0] for k, v in parse_qs(post_data).items() if v}
    if not isinstance(corpo, dict):
        return None, None
    email = corpo.get("email") or corpo.get("login")
    senha = corpo.get("password") or corpo.get("senha")
    if isinstance(email, str) and isinstance(senha, str) and email.strip() and senha:
        return email.strip(), senha
    return None, None


def credenciais_para_preencher() -> tuple[str | None, str | None]:
    """SIMPLLIS_EMAIL / SIMPLLIS_PASSWORD when set; otherwise the last ones typed in the window."""
    from . import session as session_mod

    email, password = config.credentials()
    if email and password:
        return email, password
    try:
        return session_mod.carregar_login()
    except Exception:  # noqa: BLE001 - a bad login.json never keeps the window from opening
        return None, None


def entrar_manual(base_url: str | None = None, timeout_ms: int = 0, *, renovar: bool = False,
                  salvar: bool = True) -> dict[str, Any]:
    """Open Simpllis in a visible browser and wait for a person to log in.

    The Simpllis login has reCAPTCHA ("Não sou um robô"), so a person does it;
    this never tries to get around it. E-mail and password are filled in
    (SIMPLLIS_EMAIL / SIMPLLIS_PASSWORD, or the ones typed the last time in this
    window, kept in ``login.json``). The browser profile is kept in
    ``SIMPLLIS_HOME/navegador-chrome`` (the store's Chrome on Windows) or
    ``SIMPLLIS_HOME/navegador`` (Edge, other systems, ``SIMPLLIS_CHROMIUM_PATH``)
    so the next login is quicker. ``renovar`` logs
    the window out of Simpllis first, for a new login while the old one is still
    valid (asked from the Bancada). Returns the session snapshot, also saved to
    ``session.json`` unless ``salvar`` is False. ``timeout_ms=0`` waits as long
    as it takes; closing the window raises.
    """
    from . import session as session_mod

    base_url = (base_url or config.base_url()).rstrip("/")
    sync_playwright = _import_playwright()
    email, password = credenciais_para_preencher()
    digitado: dict[str, str] = {}

    host = urlparse(base_url).hostname or ""

    def anotar(request) -> None:
        url = urlparse(request.url)
        do_simpllis = url.hostname == host or (url.hostname or "").endswith("." + host)
        if request.method != "POST" or LOGAR_PATH not in url.path or not do_simpllis:
            return
        try:
            novo_email, nova_senha = credenciais_do_login(request.post_data)
        except Exception:  # noqa: BLE001 - an odd body just isn't remembered
            return
        if novo_email and nova_senha:
            digitado.update(email=novo_email, senha=nova_senha)

    with sync_playwright() as p:
        kwargs: dict[str, Any] = {"headless": False, "locale": "pt-BR", "no_viewport": True}
        canal = None if config.chromium_path() else _canal_padrao()
        if config.chromium_path():
            kwargs["executable_path"] = config.chromium_path()
        elif canal:
            kwargs["channel"] = canal
        # Chrome gets its own profile: one Edge wrote may be newer than the Chrome reading it.
        perfil = config.home() / ("navegador-chrome" if canal == "chrome" else "navegador")
        try:
            context = p.chromium.launch_persistent_context(str(perfil), **kwargs)
        except Exception as exc:  # pragma: no cover - depends on install
            raise BrowserUnavailable(f"Não consegui abrir o navegador ({exc}).") from exc
        try:
            # The Simpllis login page asks for the location as it opens (the account of the
            # assistência works that way): allowed here, for the Simpllis only, so nobody has to
            # find the browser's "Permitir" bubble. Where the PC can't tell, the page goes on without.
            try:
                origem = f"{urlparse(base_url).scheme}://{urlparse(base_url).netloc}"
                context.grant_permissions(["geolocation"], origin=origem)
            except Exception:  # noqa: BLE001 - the person can still allow it in the window
                pass
            if renovar:
                # Só os cookies do Simpllis: os do "Não sou um robô" ficam.
                context.clear_cookies(domain=re.compile(r"(^|\.)" + re.escape(host or "simpllis.app") + "$"))
            context.on("request", anotar)
            page = context.pages[0] if context.pages else context.new_page()
            page.bring_to_front()
            page.goto(base_url + config.LOGIN_PATH, wait_until="domcontentloaded", timeout=60000)
            if config.LOGIN_PATH in page.url and email and password:
                try:  # the login form is drawn by the page's script after it loads
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                email_input = _first_visible(page, EMAIL_SELECTORS)
                password_input = _first_visible(page, PASSWORD_SELECTORS)
                if email_input is not None and password_input is not None:
                    email_input.fill(email)
                    password_input.fill(password)
            # A pessoa marca "Não sou um robô" e entra (com mais de uma empresa, escolhe a dela);
            # espera sair do /auth.
            page.wait_for_url(lambda url: "/auth" not in urlparse(url).path, timeout=timeout_ms)
            # The login is read right away: someone closing the window a second later can't lose it.
            landing, cookies = page.url, context.cookies()
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass  # a page that never goes quiet still had time to set its cookies
            try:
                landing, cookies = page.url, context.cookies()  # plus what the page set meanwhile
            except Exception:
                pass  # window already closed: keep what was read on leaving /auth
            snap = {
                "base_url": base_url,
                "landing_url": landing,
                "created_at": time.time(),
                "cookies": cookies,
                "headers": {},
                "method": "browser-manual",
                "source": "entrar",
            }
            if salvar:  # a login the bridge may still refuse (another company) is not kept here
                try:
                    context.storage_state(path=str(config.storage_state_file()))
                except Exception:  # noqa: BLE001 - only for the discovery tools
                    pass
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001 - the window already gone (closed, crashed) keeps the login read
                pass
    if salvar:
        session_mod.save(snap)
    lembrar_login(digitado)
    return snap


def lembrar_login(digitado: dict[str, str]) -> bool:
    """Keeps what was typed in the window for the next one. Never spoils the login just made: a
    login.json that can't be written (full disk, locked file) is only not remembered."""
    from . import session as session_mod

    if not (digitado.get("email") and digitado.get("senha")):
        return False
    try:
        session_mod.salvar_login(digitado["email"], digitado["senha"])
    except Exception:  # noqa: BLE001 - remembering is a convenience
        return False
    return True


def _page_outline(page) -> dict[str, Any]:
    try:
        return page.evaluate(
            """() => {
                const txt = (e) => (e.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
                const tables = [...document.querySelectorAll('table')].slice(0, 5).map(t => ({
                    headers: [...t.querySelectorAll('thead th, tr:first-child th')].map(txt),
                    rows: t.querySelectorAll('tbody tr').length,
                }));
                const headings = [...document.querySelectorAll('h1,h2,h3,h4,.card-title,.page-title')].slice(0, 12).map(txt);
                return {title: document.title, url: location.href, headings, tables};
            }"""
        )
    except Exception:
        return {"url": page.url}


def _nav_links(page, base_url: str) -> list[str]:
    try:
        hrefs = page.evaluate("() => [...document.querySelectorAll('a[href]')].map(a => a.href)")
    except Exception:
        return []
    origin = urlparse(base_url).netloc
    out: list[str] = []
    for href in hrefs:
        parsed = urlparse(href)
        if parsed.netloc != origin or LOGOUT_RE.search(href) or href.startswith("javascript:"):
            continue
        clean = href.split("?")[0] if "#" not in href else href
        if clean not in out:
            out.append(clean)
    return out


def _context_with_state(browser):
    state = config.storage_state_file()
    if not state.exists():
        raise LoginError("Sem sessão salva. Rode primeiro: cli-anything-simpllis auth login")
    return browser.new_context(storage_state=str(state), locale="pt-BR", viewport={"width": 1440, "height": 900})


def crawl(
    paths: list[str],
    crawl_nav: bool = True,
    max_pages: int = 25,
    base_url: str | None = None,
    headless: bool = True,
    recorder: TrafficRecorder | None = None,
    settle_ms: int = 2500,
) -> dict[str, Any]:
    """Visit pages with the saved session while recording API traffic."""
    base_url = (base_url or config.base_url()).rstrip("/")
    recorder = recorder or TrafficRecorder()
    pages: list[dict[str, Any]] = []
    sync_playwright = _import_playwright()
    with sync_playwright() as p:
        browser = _launch(p, headless)
        context = _context_with_state(browser)
        recorder.attach(context)
        page = context.new_page()

        queue: list[str] = [urljoin(base_url + "/", path.lstrip("/")) if not path.startswith("http") else path
                            for path in (paths or ["/"])]
        seen: set[str] = set()
        while queue and len(pages) < max_pages:
            url = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            recorder.current_page = url
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                page.wait_for_timeout(settle_ms)
            except Exception as exc:
                pages.append({"url": url, "error": str(exc)[:200]})
                continue
            if config.LOGIN_PATH in page.url:
                raise LoginError("Sessão expirada (voltou para o login). Rode: cli-anything-simpllis auth login")
            outline = _page_outline(page)
            outline["requested_url"] = url
            pages.append(outline)
            if crawl_nav:
                for link in _nav_links(page, base_url):
                    if link not in seen and link not in queue:
                        queue.append(link)
        context.storage_state(path=str(config.storage_state_file()))
        browser.close()
    return {"pages": pages, "records": recorder.records, "auth_headers": recorder.auth_headers,
            "api_hosts": dict(recorder.api_hosts.most_common())}


def scrape_tables(path: str, base_url: str | None = None, headless: bool = True) -> list[list[dict[str, str]]]:
    """Fallback reader: return every HTML table on a page as a list of row dicts."""
    base_url = (base_url or config.base_url()).rstrip("/")
    sync_playwright = _import_playwright()
    with sync_playwright() as p:
        browser = _launch(p, headless)
        context = _context_with_state(browser)
        page = context.new_page()
        page.goto(urljoin(base_url + "/", path.lstrip("/")), wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        tables = page.evaluate(
            """() => [...document.querySelectorAll('table')].map(t => {
                const txt = (e) => (e.innerText || '').trim().replace(/\\s+/g, ' ');
                let headers = [...t.querySelectorAll('thead th')].map(txt);
                const rows = [...t.querySelectorAll('tbody tr')].map(tr => [...tr.querySelectorAll('td')].map(txt));
                if (!headers.length && rows.length) headers = rows[0].map((_, i) => 'col' + i);
                return rows.map(r => Object.fromEntries(headers.map((h, i) => [h || ('col' + i), r[i] ?? ''])));
            })"""
        )
        browser.close()
    return tables
