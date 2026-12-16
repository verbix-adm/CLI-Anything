"""Persisted login session (cookies + auth headers) with locked JSON saves."""

from __future__ import annotations

import json
import os
import time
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
