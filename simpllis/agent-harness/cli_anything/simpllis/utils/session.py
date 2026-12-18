"""Persisted login session (cookies + auth headers), and the atomic, locked JSON saves that all
the harness's state goes through."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import config

# On Windows ``os.replace`` fails with PermissionError while another process has the target open
# (the CLI next to the bridge loop, an antivirus scan). The save tries this many times, waiting
# REPLACE_RETRY_S and then twice as long each time (0.75 s in all), before writing in place.
REPLACE_ATTEMPTS = 5
REPLACE_RETRY_S = 0.05


def _backup_path(path: Path) -> Path:
    """The previous good copy that ``_locked_save_json(..., backup=True)`` keeps."""
    return path.with_name(path.name + ".bak")


@contextlib.contextmanager
def _write_lock(path: Path) -> Iterator[None]:
    """Exclusive ``fcntl`` lock that serialises the writers of ``path`` (see cli-anything
    guides/session-locking.md); none on Windows, or where the filesystem refuses it.

    It is held on ``<name>.lock`` beside ``path``: every save puts a new file at ``path``, so a
    lock on the file being replaced would not stop a writer that opened the new one.
    """
    with contextlib.ExitStack() as stack:
        try:
            import fcntl

            f = stack.enter_context(open(path.with_name(path.name + ".lock"), "a"))
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass  # Windows / unsupported FS: proceed unlocked
        else:
            stack.callback(fcntl.flock, f.fileno(), fcntl.LOCK_UN)
        yield


def _write_temp(path: Path, text: str) -> str:
    """Write ``text`` to a new file beside ``path`` (a unique name, so writers never collide) and
    flush it to the disk. Returns its name; nothing is left behind if this fails."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if os.name != "nt":  # mkstemp makes it private (0600): keep the mode the file had
            with contextlib.suppress(OSError):
                os.chmod(tmp, stat.S_IMODE(os.stat(path).st_mode))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return tmp


def _replace(tmp: str, path: Path) -> bool:
    """``os.replace(tmp, path)``, tried again for a moment while it is refused (on Windows: the
    file is open in another process). False when it never went; ``tmp`` is then still there."""
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            if attempt + 1 < REPLACE_ATTEMPTS:
                time.sleep(REPLACE_RETRY_S * 2 ** attempt)
    return False


def _fsync_dir(directory: Path) -> None:
    """Make the rename itself durable (POSIX only: Windows cannot open a directory for this)."""
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_in_place(path: Path, text: str) -> None:
    """The old save, rewriting ``path`` itself. Not crash-safe: only for when it cannot be replaced."""
    try:
        f = open(path, "r+", encoding="utf-8")
    except FileNotFoundError:
        f = open(path, "w", encoding="utf-8")
    with f:
        f.seek(0)
        f.truncate()
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def _keep_backup(path: Path) -> None:
    """Copy ``path`` to ``<name>.bak`` when it is whole JSON; a damaged one leaves the older copy."""
    try:
        old = path.read_text(encoding="utf-8")
        json.loads(old)
    except (OSError, ValueError):
        return
    bak = _backup_path(path)
    try:
        tmp = _write_temp(bak, old)
    except OSError:
        return
    if not _replace(tmp, bak):
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _locked_save_json(path: Path, data: Any, *, backup: bool = False, **dump_kwargs) -> None:
    """Save ``data`` as JSON so that a crash or power cut leaves either the old file or the new
    one, whole, never a cut one.

    The JSON goes to a temp file in the same directory, flushed and fsynced, which then takes
    the place of ``path`` with ``os.replace``; writers wait for each other on an ``fcntl`` lock
    where there is one. On Windows ``os.replace`` is refused while another process has ``path``
    open (the bridge loop and the CLI run side by side): it is tried again for a moment, then
    ``path`` is rewritten in place as before, rather than failing the save. With ``backup``,
    the file about to be replaced, when it is whole JSON, is kept as ``<name>.bak`` first, for
    ``_load_json_or_backup``.
    """
    path = Path(path)
    text = json.dumps(data, **dump_kwargs)  # before touching the disk: bad data leaves the file be
    path.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock(path):
        if backup:
            _keep_backup(path)
        tmp = _write_temp(path, text)
        replaced = False
        try:
            replaced = _replace(tmp, path)
            if not replaced:
                _write_in_place(path, text)
        finally:
            if not replaced:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
        if replaced:
            _fsync_dir(path.parent)


def _load_json_or_backup(path: Path) -> Any:
    """The JSON in ``path``; when that is damaged (a save cut by a crash or power cut), the JSON in
    its ``.bak`` copy. Raises as reading ``path`` does when neither can be used, and when ``path``
    is missing (a fresh start, not a damaged file)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        try:
            return json.loads(_backup_path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        raise


def load(path: Path | None = None) -> dict[str, Any] | None:
    path = path or config.session_file()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, ValueError):  # ValueError: bad JSON or bytes that aren't UTF-8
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


def _jwt(valor: Any) -> dict[str, Any] | None:
    if not isinstance(valor, str):
        return None
    partes = unquote(valor).split(".")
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


def instantes(sess: dict[str, Any] | None) -> tuple[float | None, float | None]:
    """``iat`` and ``exp`` (epoch seconds) of the token the Simpllis login left in the
    ``auth_bearer_token`` cookie (a JWT, 24 h apart); ``None`` for what is missing or unreadable."""
    jwt = _jwt(cookie_header_values(sess or {}).get(TOKEN_COOKIE, ""))
    if jwt is None:
        return None, None
    iat, exp = (v if _instante(v) else None for v in (jwt.get("iat"), jwt.get("exp")))
    if iat is not None and exp is not None and exp <= iat:
        return None, None
    return iat, exp


def token(sess: dict[str, Any] | None) -> dict[str, Any] | None:
    """The claims of the token the Simpllis login left (``None``: no login in this session)."""
    return _jwt(cookie_header_values(sess or {}).get(TOKEN_COOKIE, ""))


def empresa(sess: dict[str, Any] | None) -> int | None:
    """The Simpllis company the login was made in (``id_empresa`` in the token; 2313 for the
    store's assistência); ``None`` when the session has no such token or claim."""
    valor = (token(sess) or {}).get("id_empresa")
    if isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return valor
    if isinstance(valor, str) and valor.strip().isdecimal():
        try:
            return int(valor)
        except ValueError:
            return None
    return None


def validade(sess: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """When the Simpllis login was made and when it runs out (ISO, UTC). ``(None, None)`` when the
    session has no such token (an old cookie paste, another login method)."""
    iat, exp = instantes(sess)
    return (_instante(iat) if iat is not None else None), (_instante(exp) if exp is not None else None)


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
