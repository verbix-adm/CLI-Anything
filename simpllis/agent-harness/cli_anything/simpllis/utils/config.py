"""Paths and environment settings for the Simpllis harness.

Everything the harness persists lives in ``SIMPLLIS_HOME`` (default
``~/.cli-anything-simpllis``):

- ``session.json``        cookies + auth headers captured at login (replayed by httpx)
- ``storage_state.json``  Playwright storage state (cookies + localStorage) for browser reuse
- ``endpoints.json``      user overrides of the internal-API endpoint map
- ``login.json``          e-mail and password typed in the bridge's login window (fills the next one)
- ``discovery/<ts>/``     traffic captures produced by ``discover``
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_BASE_URL = "https://simpllis.app"
LOGIN_PATH = "/auth/login"


def home() -> Path:
    path = Path(os.environ.get("SIMPLLIS_HOME", str(Path.home() / ".cli-anything-simpllis"))).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def session_file() -> Path:
    return home() / "session.json"


def storage_state_file() -> Path:
    return home() / "storage_state.json"


def endpoints_file() -> Path:
    return home() / "endpoints.json"


def login_file() -> Path:
    return home() / "login.json"


def discovery_dir() -> Path:
    path = home() / "discovery"
    path.mkdir(parents=True, exist_ok=True)
    return path


def base_url() -> str:
    return os.environ.get("SIMPLLIS_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def empresa() -> int:
    """The Simpllis company the bridge reads (the store's assistência, 2313); a login in another
    company is refused, so the bridge never reads another store's OS. ``SIMPLLIS_EMPRESA``
    overrides it."""
    try:
        return int(os.environ.get("SIMPLLIS_EMPRESA", "2313"))
    except ValueError:
        return 2313


def credentials() -> tuple[str | None, str | None]:
    return os.environ.get("SIMPLLIS_EMAIL"), os.environ.get("SIMPLLIS_PASSWORD")


def chromium_path() -> str | None:
    """Optional explicit Chromium/Chrome binary for Playwright.

    Useful when Playwright's own browser download is not available, e.g.
    ``SIMPLLIS_CHROMIUM_PATH=/opt/pw-browsers/chromium-1243/chrome-linux64/chrome``.
    """
    value = os.environ.get("SIMPLLIS_CHROMIUM_PATH")
    return value or None


def browser_channel() -> str | None:
    """Optional Playwright channel (e.g. ``chrome`` to use the installed Google Chrome)."""
    value = os.environ.get("SIMPLLIS_BROWSER_CHANNEL")
    return value or None
