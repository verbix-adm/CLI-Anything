"""HTTP backend: replays the logged-in browser session against Simpllis' JSON API."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from . import config, endpoints as endpoints_mod, session as session_mod

AUTH_FAIL_STATUS = {401, 419, 440}


class SimpllisError(RuntimeError):
    pass


class AuthRequired(SimpllisError):
    pass


class SimpllisHTTPError(SimpllisError):
    """Simpllis answered with an error status; ``status`` and the parsed ``body`` are kept."""

    def __init__(self, message: str, status: int, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


def get_path(data: Any, dotted: str | None) -> Any:
    """Walk ``a.b.0.c`` through dicts/lists. Empty path returns ``data``."""
    if not dotted:
        return data
    node = data
    for part in dotted.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, list) and part.lstrip("-").isdigit():
            idx = int(part)
            node = node[idx] if -len(node) <= idx < len(node) else None
        else:
            return None
        if node is None:
            return None
    return node


def _fill_template(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        out = value
        for k, v in mapping.items():
            out = out.replace("{" + k + "}", v)
        return out
    if isinstance(value, dict):
        return {k: _fill_template(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill_template(v, mapping) for v in value]
    return value


class SimpllisClient:
    def __init__(
        self,
        base_url: str | None = None,
        endpoints: dict[str, Any] | None = None,
        sess: dict[str, Any] | None = None,
        auto_login: bool = True,
        transport: httpx.BaseTransport | None = None,
        headless: bool = True,
        timeout: float = 30.0,
    ):
        self.base_url = (base_url or config.base_url()).rstrip("/")
        self.endpoints = endpoints if endpoints is not None else endpoints_mod.load()
        self.session = sess if sess is not None else session_mod.load()
        self.auto_login = auto_login
        self.headless = headless
        self._transport = transport
        self._timeout = timeout
        self._http: httpx.Client | None = None

    # ── plumbing ──────────────────────────────────────────────────────
    @property
    def api_base(self) -> str:
        return (self.endpoints.get("api_base") or self.base_url).rstrip("/")

    def build_url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return urljoin(self.api_base + "/", path.lstrip("/"))

    def _client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(
                transport=self._transport,
                timeout=self._timeout,
                follow_redirects=True,
                headers={
                    "Accept": "application/json, text/plain, */*",
                    "X-Requested-With": "XMLHttpRequest",
                    "User-Agent": "cli-anything-simpllis/1.0",
                },
            )
            self._load_cookies()
        return self._http

    def _load_cookies(self) -> None:
        if self._http is None:
            return
        self._http.cookies.clear()
        for c in (self.session or {}).get("cookies") or []:
            if isinstance(c, dict) and c.get("name"):
                self._http.cookies.set(c["name"], c.get("value", ""), domain=c.get("domain", ""), path=c.get("path", "/"))

    def _persist_cookies(self) -> None:
        if self._http is None or self.session is None:
            return
        by_key = {(c.get("name"), c.get("domain")): c for c in self.session.get("cookies") or [] if isinstance(c, dict)}
        changed = False
        for cookie in self._http.cookies.jar:
            key = (cookie.name, cookie.domain)
            old = by_key.get(key)
            if old is None or old.get("value") != cookie.value:
                by_key[key] = {"name": cookie.name, "value": cookie.value, "domain": cookie.domain,
                               "path": cookie.path or "/"}
                changed = True
        if changed:
            self.session["cookies"] = list(by_key.values())
            session_mod.save(self.session)

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    # ── auth ──────────────────────────────────────────────────────────
    def has_session(self) -> bool:
        return bool(self.session and (self.session.get("cookies") or self.session.get("headers")))

    def login(self, email: str | None = None, password: str | None = None, headless: bool | None = None,
              recorder=None) -> dict[str, Any]:
        env_email, env_password = config.credentials()
        email = email or env_email
        password = password or env_password
        if not email or not password:
            raise AuthRequired("Informe SIMPLLIS_EMAIL e SIMPLLIS_PASSWORD (ou --email/--password).")
        login_cfg = self.endpoints.get("login")
        if isinstance(login_cfg, dict) and login_cfg.get("path"):
            snap = self._http_login(login_cfg, email, password)
        else:
            from . import browser_backend

            snap = browser_backend.login(
                email, password, base_url=self.base_url,
                headless=self.headless if headless is None else headless, recorder=recorder,
            )
        session_mod.save(snap)
        self.session = snap
        if self._http is not None:
            self._load_cookies()
        return snap

    def _http_login(self, cfg: dict[str, Any], email: str, password: str) -> dict[str, Any]:
        mapping = {"email": email, "password": password}
        client = self._client()
        client.cookies.clear()
        resp = client.request(
            cfg.get("method", "POST"), self.build_url(cfg["path"]),
            json=_fill_template(cfg.get("json"), mapping) if cfg.get("json") is not None else None,
            data=_fill_template(cfg.get("form"), mapping) if cfg.get("form") is not None else None,
        )
        if resp.status_code >= 400:
            raise AuthRequired(f"Login HTTP falhou ({resp.status_code}): {resp.text[:200]}")
        headers: dict[str, str] = {}
        if cfg.get("token_path"):
            token = get_path(resp.json(), cfg["token_path"])
            if not token:
                raise AuthRequired("Login respondeu sem token.")
            headers[cfg.get("header_name", "Authorization")] = cfg.get("header_format", "Bearer {token}").replace(
                "{token}", str(token))
        for k, v in (cfg.get("extra_headers") or {}).items():
            headers[k] = v
        cookies = [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path or "/"}
                   for c in client.cookies.jar]
        return {"base_url": self.base_url, "created_at": time.time(), "cookies": cookies, "headers": headers,
                "method": "http"}

    def ensure_session(self) -> None:
        if not self.has_session():
            if not self.auto_login:
                raise AuthRequired("Sem sessão. Rode: cli-anything-simpllis auth login")
            self.login()

    # ── requests ──────────────────────────────────────────────────────
    def _looks_like_login(self, resp: httpx.Response) -> bool:
        if resp.status_code in AUTH_FAIL_STATUS:
            return True
        final = urlparse(str(resp.url)).path
        if config.LOGIN_PATH in final:
            return True
        ctype = resp.headers.get("content-type", "")
        if "html" in ctype and resp.request.headers.get("accept", "").startswith("application/json"):
            body = resp.text[:5000].lower()
            return 'type="password"' in body or "type='password'" in body
        return False

    def request(self, method: str, path: str, params: dict[str, Any] | None = None,
                json_body: Any = None, _retry: bool = True, *, data: dict[str, Any] | None = None,
                files: dict[str, Any] | None = None) -> Any:
        """Call the API. ``data``/``files`` send a form (multipart when there are files), as the
        Simpllis page does for photos; otherwise ``json_body`` goes as JSON."""
        self.ensure_session()
        client = self._client()
        headers = session_mod.request_headers(self.session or {})
        resp = client.request(method.upper(), self.build_url(path), params=params, json=json_body,
                              data=data, files=files, headers=headers)
        if self._looks_like_login(resp):
            imported = (self.session or {}).get("source") == "import-cookies"
            if _retry and self.auto_login and not imported:
                self.login()
                return self.request(method, path, params=params, json_body=json_body, _retry=False,
                                    data=data, files=files)
            raise AuthRequired("Sessão do Simpllis expirou. Entre no Simpllis pelo navegador (o login tem "
                               "reCAPTCHA) e rode: cli-anything-simpllis auth import-cookies")
        if resp.status_code >= 400:
            try:
                body = resp.json()
            except ValueError:
                body = None
            raise SimpllisHTTPError(f"{method.upper()} {resp.url} -> HTTP {resp.status_code}: {resp.text[:300]}",
                                    resp.status_code, body)
        self._persist_cookies()
        ctype = resp.headers.get("content-type", "")
        if "json" in ctype:
            return resp.json()
        try:
            return resp.json()
        except ValueError:
            return resp.text

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self.request("GET", path, params=params)

    def fetch_list(self, entry: dict[str, Any], extra_params: dict[str, Any] | None = None,
                   limit: int | None = None) -> list[dict[str, Any]]:
        """Fetch a (possibly paginated) list endpoint described in the endpoint map."""
        if not entry or not entry.get("path"):
            raise SimpllisError("Endpoint não configurado. Rode 'discover' e 'endpoints set'.")
        params = dict(entry.get("params") or {})
        params.update(extra_params or {})
        page_param = entry.get("page_param")
        per_page_param = entry.get("per_page_param")
        per_page = int(entry.get("per_page") or 100)
        if per_page_param:
            params[per_page_param] = per_page
        page = int(entry.get("page_start") or 1)
        items: list[dict[str, Any]] = []
        for _ in range(int(entry.get("max_pages") or 1)):
            if page_param:
                params[page_param] = page
            data = self.request(entry.get("method", "GET"), entry["path"], params=params,
                                json_body=entry.get("json"))
            batch = get_path(data, entry.get("items_path"))
            if isinstance(batch, dict):
                batch = list(batch.values())
            if not isinstance(batch, list):
                raise SimpllisError(f"Resposta sem lista em items_path={entry.get('items_path')!r}")
            items.extend(x for x in batch if isinstance(x, dict))
            if limit and len(items) >= limit:
                return items[:limit]
            if not page_param or len(batch) < per_page:
                break
            last_page = get_path(data, entry.get("last_page_path")) if entry.get("last_page_path") else None
            if last_page is not None and page >= int(last_page):
                break
            page += 1
        return items
