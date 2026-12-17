"""Atomic, locked JSON saves (``utils/session.py``), which every file of the bridge goes through.

A crash or power cut in the middle of a save must leave the old file or the new one, whole: a cut
``ponte-comentarios.json`` used to load as ``{}`` and forget every locked OS.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from cli_anything.simpllis.utils import session

HARNESS = Path(session.__file__).resolve().parents[3]  # simpllis/agent-harness

OLD = {"30029093": {"travada": "Pix &amp; cartão", "linhas": list(range(50))}}
NEW = {"30029093": {"linhas": list(range(80))}, "30029100": {"pendente": True}}


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _temps(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


def _without_fcntl(monkeypatch):
    """As on Windows: ``import fcntl`` fails."""
    monkeypatch.setitem(sys.modules, "fcntl", None)


# ── the save ──────────────────────────────────────────────────────────
def test_save_puts_the_whole_new_file_in_place_and_leaves_nothing_behind(tmp_path):
    path = tmp_path / "pasta" / "ponte.json"  # the folder is made on the first save
    session._locked_save_json(path, OLD, indent=2, ensure_ascii=False)
    assert _read(path) == OLD and "Pix &amp; cartão" in path.read_text(encoding="utf-8")
    session._locked_save_json(path, NEW)
    assert _read(path) == NEW
    assert _temps(path.parent) == []
    assert not session._backup_path(path).exists(), "a .bak only when asked for"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_save_keeps_the_mode_the_file_had(tmp_path):
    """``ponte.json`` holds the bridge's secret and is 0600: the new file must not open it up."""
    path = tmp_path / "ponte.json"
    session._locked_save_json(path, OLD)
    for mode in (0o600, 0o644):
        path.chmod(mode)
        session._locked_save_json(path, NEW)
        assert stat.S_IMODE(path.stat().st_mode) == mode


# ── interrupted saves ─────────────────────────────────────────────────
def test_data_that_does_not_serialise_leaves_the_old_file(tmp_path):
    """The old save emptied the file first and ``json.dump`` then failed halfway through it."""
    path = tmp_path / "ponte-comentarios.json"
    session._locked_save_json(path, OLD)
    with pytest.raises(TypeError):
        session._locked_save_json(path, {"30029093": {"linhas": [1, 2]}, "x": object()})
    assert _read(path) == OLD
    assert _temps(tmp_path) == []


def test_write_cut_halfway_leaves_the_old_file(tmp_path, monkeypatch):
    """The disk fills up halfway through the new text: the file is still the old one, whole."""
    path = tmp_path / "ponte-comentarios.json"
    session._locked_save_json(path, OLD)
    real_fdopen = os.fdopen

    class Cut:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

        def write(self, text):
            self.f.write(text[: len(text) // 2])
            self.f.flush()
            raise OSError(errno.ENOSPC, "No space left on device")

        def __getattr__(self, name):
            return getattr(self.f, name)

    monkeypatch.setattr(os, "fdopen", lambda fd, *a, **kw: Cut(real_fdopen(fd, *a, **kw)))
    with pytest.raises(OSError):
        session._locked_save_json(path, NEW)
    monkeypatch.undo()
    assert _read(path) == OLD
    assert _temps(tmp_path) == [], "the cut temp file goes"


CRASH = """
import os, sys
from pathlib import Path
from cli_anything.simpllis.utils import session

def die(*args, **kwargs):
    os._exit(9)  # no cleanup at all: a crash, or the power going

setattr(os, sys.argv[2], die)
session._locked_save_json(Path(sys.argv[1]), {"novo": list(range(5000))}, backup=True)
"""


@pytest.mark.parametrize("where", ["fsync", "replace"])
def test_process_dying_mid_save_leaves_the_old_file(tmp_path, where):
    """The bridge dies after writing the new text, before it reached the disk (``fsync``) or right
    before it takes the file's place (``replace``): the file is the old one, whole."""
    path = tmp_path / "ponte-comentarios.json"
    session._locked_save_json(path, OLD)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(HARNESS), os.environ.get("PYTHONPATH")]))}
    proc = subprocess.run([sys.executable, "-c", CRASH, str(path), where], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 9, proc.stderr
    assert _read(path) == OLD
    assert len(_temps(tmp_path)) == 1, "the dead save's temp file stays, unused"
    session._locked_save_json(path, NEW)
    assert _read(path) == NEW, "and does not get in the way of the next save"


@pytest.mark.parametrize("fcntl", ["fcntl", "windows"])
def test_a_reader_never_finds_a_cut_file(tmp_path, monkeypatch, fcntl):
    """What a power cut would freeze at any moment: a reader polling the file while several writers
    save (each on its own temp file) only ever finds one whole version or the other."""
    if fcntl == "windows":
        _without_fcntl(monkeypatch)
    path = tmp_path / "ponte-fotos.json"
    versions = [{"linhas": [str(i) * 80] * 1500} for i in range(2)]  # ~120 KB: writes take a while
    session._locked_save_json(path, versions[0])
    stop = threading.Event()
    bad: list[str] = []

    def reader():
        while not stop.is_set():
            try:
                if _read(path) not in versions:
                    bad.append("another version")
            except ValueError as exc:
                bad.append(f"cut file: {exc}")

    def writer(n):
        for i in range(15):
            session._locked_save_json(path, versions[(n + i) % 2])

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(3)]
    r = threading.Thread(target=reader)
    r.start()
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    stop.set()
    r.join(60)
    assert bad == []
    assert _read(path) in versions
    assert _temps(tmp_path) == []


def test_writers_wait_for_the_lock(tmp_path):
    """Where there is ``fcntl`` (not Windows), a save waits for the writer holding the lock."""
    fcntl = pytest.importorskip("fcntl")
    path = tmp_path / "session.json"
    session._locked_save_json(path, OLD)
    with open(tmp_path / "session.json.lock", "a") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        t = threading.Thread(target=session._locked_save_json, args=(path, NEW))
        t.start()
        t.join(0.3)
        assert t.is_alive() and _read(path) == OLD, "waits"
        fcntl.flock(held.fileno(), fcntl.LOCK_UN)
    t.join(30)
    assert not t.is_alive() and _read(path) == NEW


# ── Windows: os.replace refused while another process has the file open ──
@pytest.fixture
def windows_replace(monkeypatch):
    """``os.replace`` as Windows answers it (PermissionError, WinError 5 or 32) while another process
    (the CLI next to the bridge loop, an antivirus) has the target open, and no ``fcntl``.

    ``hold(path, until=n)`` opens ``path`` the way that process would and closes it after the
    save's n-th wait (``until=None``: never). Gives the replace calls and the waits from then on."""
    _without_fcntl(monkeypatch)
    real_replace = os.replace
    calls: list[str] = []
    waits: list[float] = []
    held: list = []

    def hold(path: Path, until: int | None = None):
        calls.clear()
        waits.clear()
        held.append((path, open(path, encoding="utf-8"), until))
        return calls, waits

    def replace(src, dst):
        calls.append(os.fspath(dst))
        if any(Path(dst) == p and not f.closed for p, f, _ in held):
            raise PermissionError(13, "Acesso negado", os.fspath(dst))
        return real_replace(src, dst)

    def sleep(seconds):
        waits.append(seconds)
        for _, f, until in held:
            if until == len(waits):
                f.close()

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(session.time, "sleep", sleep)
    yield hold
    for _, f, _ in held:
        f.close()


def test_replace_refused_is_tried_again(tmp_path, windows_replace):
    path = tmp_path / "ponte-comentarios.json"
    session._locked_save_json(path, OLD)
    calls, waits = windows_replace(path, until=2)
    session._locked_save_json(path, NEW)
    assert len(calls) == 3 and waits == [0.05, 0.1], "the other process let go after the second wait"
    assert _read(path) == NEW
    assert _temps(tmp_path) == []


@pytest.mark.parametrize("backup", [False, True])
def test_replace_always_refused_writes_in_place_instead_of_failing(tmp_path, windows_replace, backup):
    """The bridge loop must not crash: after the tries, the file is written in place as before."""
    path = tmp_path / "ponte-comentarios.json"
    session._locked_save_json(path, OLD, backup=backup)
    calls, waits = windows_replace(path)
    before = path.stat().st_ino
    session._locked_save_json(path, NEW, backup=backup)
    assert calls.count(os.fspath(path)) == session.REPLACE_ATTEMPTS
    assert waits == [0.05, 0.1, 0.2, 0.4]
    assert _read(path) == NEW
    if os.name != "nt":
        assert path.stat().st_ino == before, "written in place"
    assert _temps(tmp_path) == [], "the unused temp file goes"
    if backup:
        assert _read(session._backup_path(path)) == OLD, "the copy is still made: .bak is not open"


# ── .bak copy (the photos and comments journals) ──────────────────────
def test_backup_keeps_the_previous_good_file_for_the_loader(tmp_path):
    path = tmp_path / "ponte-comentarios.json"
    bak = session._backup_path(path)
    assert bak.name == "ponte-comentarios.json.bak"
    session._locked_save_json(path, OLD, backup=True)
    assert not bak.exists(), "nothing before the first save"
    session._locked_save_json(path, NEW, backup=True)
    assert _read(bak) == OLD and session._load_json_or_backup(path) == NEW
    # A save written in place (Windows, the file held open) and cut halfway:
    text = path.read_text(encoding="utf-8")
    path.write_text(text[: len(text) // 2], encoding="utf-8")
    assert session._load_json_or_backup(path) == OLD
    # The next save does not copy the damaged file over the good copy.
    session._locked_save_json(path, {"30029093": {}}, backup=True)
    assert _read(bak) == OLD and session._load_json_or_backup(path) == {"30029093": {}}
    assert _temps(tmp_path) == []


def test_load_without_a_usable_copy_fails_as_before(tmp_path):
    path = tmp_path / "ponte-fotos.json"
    with pytest.raises(FileNotFoundError):
        session._load_json_or_backup(path)
    path.write_text("", encoding="utf-8")  # emptied, no copy
    with pytest.raises(ValueError):
        session._load_json_or_backup(path)
    session._backup_path(path).write_text('{"cortado": ', encoding="utf-8")  # damaged copy too
    with pytest.raises(ValueError):
        session._load_json_or_backup(path)
    # A missing file is a fresh start (someone cleared it), not a damaged one: the copy is not used.
    session._backup_path(path).write_text(json.dumps(OLD), encoding="utf-8")
    path.unlink()
    with pytest.raises(FileNotFoundError):
        session._load_json_or_backup(path)
