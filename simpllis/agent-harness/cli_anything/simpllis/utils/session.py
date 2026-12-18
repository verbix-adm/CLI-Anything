"""Persisted login session (cookies + auth headers) with locked JSON saves."""

from __future__ import annotations

import base64
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import config


def _locked_save_json(path: Path, data: Any, **dump_kwargs) -> None:
    """Write JSON under an exclusive lock (see cli-anything guides/session-locking.md)."""
    try:
        f = open(path, "r+", encoding="utf-8")
    except FileNotFoundError:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        f = open(path, "w", encoding="utf-8")
    with f:
        locked = False
        try:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            locked = True
        except (ImportError, OSError):
            pass
        try:
            f.seek(0)
            f.truncate()
            json.dump(data, f, **dump_kwargs)
            f.flush()
        finally:
            if locked:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def load(path: Path | None = None) -> dict[str, Any] | None:
    path = path or config.session_file()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def save(data: dict[str, Any], path: Path | None = None) -> None:
    data = dict(data)
    data.setdefault("saved_at", time.time())
    _locked_save_json(path or config.session_file(), data, indent=2, ensure_ascii=False)


def clear() -> None:
    for path in (config.session_file(), config.storage_state_file()):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def cookie_header_values(sess: dict[str, Any]) -> dict[str, str]:
    """Flatten saved cookies into ``name -> value``."""
    out: dict[str, str] = {}
    for c in sess.get("cookies") or []:
        if isinstance(c, dict) and c.get("name"):
            out[c["name"]] = c.get("value", "")
    return out


def request_headers(sess: dict[str, Any]) -> dict[str, str]:
    """Headers to replay on API calls: captured auth headers + XSRF echo."""
    headers = {k: v for k, v in (sess.get("headers") or {}).items() if v}
    cookies = cookie_header_values(sess)
    xsrf = cookies.get("XSRF-TOKEN")
    if xsrf and not any(k.lower() == "x-xsrf-token" for k in headers):
        headers["X-XSRF-TOKEN"] = unquote(xsrf)
    return headers


_COOKIE_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")  # RFC 6265 token


def _cookie_from_curl(cmd: str) -> str:
    """Pull the cookie string out of DevTools "Copy as cURL (bash)" output (``-b`` or ``-H 'cookie: …'``)."""
    import shlex

    try:
        tokens = shlex.split(cmd.replace("\\\n", " "))
    except ValueError:
        return ""
    for i, tok in enumerate(tokens[:-1]):
        nxt = tokens[i + 1].lstrip("$")
        if tok in ("-b", "--cookie"):
            return nxt
        if tok in ("-H", "--header") and nxt.lower().startswith("cookie:"):
            return nxt
    return ""


def parse_cookie_header(text: str) -> dict[str, str]:
    """Parse a browser ``Cookie:`` header (as copied from DevTools) into ``name -> value``.

    Accepts the bare value, a line starting with ``Cookie:`` or a whole
    "Copy as cURL" command; tolerates newlines,
    surrounding quotes and a trailing ``;``. Values are kept verbatim (still URL-encoded).
    """
    text = (text or "").strip()
    if text.startswith("curl "):
        text = _cookie_from_curl(text)
    text = text.strip("'\"")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):  # pasted header blocks: keep only the Cookie line
        if ln.lower().startswith("cookie:"):
            text = ln
            break
        if ln.lower() == "cookie" and i + 1 < len(lines):  # DevTools UI: name and value on separate lines
            text = lines[i + 1]
            break
    else:
        text = " ".join(lines)
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1]
    out: dict[str, str] = {}
    for part in text.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and _COOKIE_NAME.match(name.strip()):
            out[name.strip()] = value.strip()
    return out


def session_from_cookies(cookies: dict[str, str], base_url: str) -> dict[str, Any]:
    """Build a saved-session dict from plain cookies (manual login in a real browser)."""
    host = base_url.split("://", 1)[-1].split("/", 1)[0]
    return {
        "base_url": base_url.rstrip("/"),
        "created_at": time.time(),
        "source": "import-cookies",
        "cookies": [{"name": k, "value": v, "domain": host, "path": "/"} for k, v in cookies.items()],
        "headers": {},
    }


def storage_state_from_session(sess: dict[str, Any]) -> dict[str, Any]:
    """Playwright ``storage_state`` equivalent so browser discovery can reuse the session."""
    secure = str(sess.get("base_url", "")).startswith("https")
    return {
        "cookies": [
            {"name": c["name"], "value": c.get("value", ""), "domain": c.get("domain", ""),
             "path": c.get("path", "/"), "expires": -1, "httpOnly": False, "secure": secure, "sameSite": "Lax"}
            for c in sess.get("cookies") or [] if isinstance(c, dict) and c.get("name")
        ],
        "origins": [],
    }


TOKEN_COOKIE = "auth_bearer_token"


def _jwt(valor: str) -> dict[str, Any] | None:
    partes = unquote(valor or "").split(".")
    if len(partes) != 3:
        return None
    try:
        corpo = json.loads(base64.urlsafe_b64decode(partes[1] + "=" * (-len(partes[1]) % 4)))
    except (ValueError, TypeError):
        return None
    return corpo if isinstance(corpo, dict) else None


def _instante(valor: Any) -> str | None:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(valor, timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def validade(sess: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """When the Simpllis login was made and when it runs out (ISO, UTC), from the token the login
    left in the ``auth_bearer_token`` cookie (a JWT: ``iat``/``exp``, 24 h apart). ``(None, None)``
    when the session has no such token (an old cookie paste, another login method)."""
    jwt = _jwt(cookie_header_values(sess or {}).get(TOKEN_COOKIE, ""))
    if jwt is None:
        return None, None
    iat, exp = jwt.get("iat"), jwt.get("exp")
    desde, vence = _instante(iat), _instante(exp)
    if desde and vence and exp <= iat:
        return None, None
    return desde, vence


# ── login lembrado ───────────────────────────────────────────────────────
def carregar_login() -> tuple[str | None, str | None]:
    """The e-mail and password typed in the bridge's login window (to fill in the next one)."""
    dados = load(config.login_file()) or {}
    email, senha = dados.get("email"), dados.get("senha")
    if isinstance(email, str) and isinstance(senha, str) and email and senha:
        return email, senha
    return None, None


def salvar_login(email: str, senha: str) -> None:
    caminho = config.login_file()
    _locked_save_json(caminho, {"email": email, "senha": senha, "salvo_em": time.time()},
                      ensure_ascii=False)
    try:
        os.chmod(caminho, 0o600)
    except OSError:
        pass
