"""End-to-end tests against the REAL Simpllis (needs SIMPLLIS_EMAIL / SIMPLLIS_PASSWORD).

Following the CLI-Anything rule "no graceful degradation", these tests fail
(not skip) when credentials are missing. Run them explicitly:

    SIMPLLIS_EMAIL=... SIMPLLIS_PASSWORD=... pytest cli_anything/simpllis/tests/test_full_e2e.py -v -s
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from cli_anything.simpllis.utils import config


def _resolve_cli(name):
    force = os.environ.get("CLI_ANYTHING_FORCE_INSTALLED", "").strip() == "1"
    path = shutil.which(name)
    if path:
        return [path]
    if force:
        raise RuntimeError(f"{name} not found in PATH. Install with: pip install -e .")
    return [sys.executable, "-m", "cli_anything.simpllis"]


CLI = _resolve_cli("cli-anything-simpllis")


def _run(args, check=True):
    return subprocess.run(CLI + args, capture_output=True, text=True, check=check, timeout=300)


@pytest.fixture(scope="module", autouse=True)
def creds():
    email, password = config.credentials()
    assert email and password, "Defina SIMPLLIS_EMAIL e SIMPLLIS_PASSWORD para os testes E2E."


def test_login_real():
    r = _run(["--json", "auth", "login"])
    data = json.loads(r.stdout)
    assert data["ok"] is True
    assert config.LOGIN_PATH not in (data["landing_url"] or "")
    print(f"\n  landing: {data['landing_url']}  api_hosts: {data['api_hosts']}")


def test_discover_writes_capture():
    r = _run(["--json", "discover", "--max-pages", "6"])
    data = json.loads(r.stdout)
    assert int(data["records"]) > 0
    assert os.path.getsize(data["markdown"]) > 0
    print(f"\n  ENDPOINTS: {data['markdown']}")


def test_os_list_real():
    r = _run(["--json", "os", "list", "--abertas", "--limit", "5"])
    items = json.loads(r.stdout)
    assert isinstance(items, list)
    for item in items:
        assert item["numero"]


def test_vendas_resumo_real():
    r = _run(["--json", "vendas", "resumo"])
    data = json.loads(r.stdout)
    assert data["total"] >= 0
