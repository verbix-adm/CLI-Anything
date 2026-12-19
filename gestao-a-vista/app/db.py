"""SQLite local: eventos dos técnicos + cache das OS do Simpllis."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS eventos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,              -- UTC ISO-8601: quando aconteceu
    tecnico TEXT NOT NULL,
    os TEXT NOT NULL,
    tipo TEXT NOT NULL,            -- inicio | pausa | fim | contato
    motivo TEXT,
    auto INTEGER NOT NULL DEFAULT 0,
    grupo TEXT,                    -- ação que gerou o evento (para desfazer)
    origem TEXT,
    criado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_eventos_ts ON eventos(ts);
CREATE INDEX IF NOT EXISTS idx_eventos_os ON eventos(os);

CREATE TABLE IF NOT EXISTS ordens_cache (
    numero TEXT PRIMARY KEY,
    dados TEXT NOT NULL,
    primeira_vez TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    chave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);
"""


def agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Evento:
    id: int
    ts: datetime
    tecnico: str
    os: str
    tipo: str
    motivo: str | None = None
    auto: bool = False
    grupo: str | None = None
    origem: str | None = None
    criado_em: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "ts": iso(self.ts), "tecnico": self.tecnico, "os": self.os, "tipo": self.tipo,
            "motivo": self.motivo, "auto": self.auto, "grupo": self.grupo,
        }


class Banco:
    def __init__(self, caminho: Path | str):
        self.caminho = str(caminho)
        if self.caminho != ":memory:":
            Path(self.caminho).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(self.caminho, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        with self._lock:
            self._con.execute("PRAGMA journal_mode=WAL")
            self._con.executescript(SCHEMA)
            self._con.commit()

    # ── eventos ───────────────────────────────────────────────────────
    def inserir_eventos(self, eventos: Iterable[dict[str, Any]]) -> list[int]:
        ids = []
        with self._lock:
            for ev in eventos:
                cur = self._con.execute(
                    "INSERT INTO eventos (ts, tecnico, os, tipo, motivo, auto, grupo, origem, criado_em) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (iso(ev["ts"]), ev["tecnico"], ev["os"], ev["tipo"], ev.get("motivo"),
                     1 if ev.get("auto") else 0, ev.get("grupo"), ev.get("origem"), iso(agora_utc())),
                )
                ids.append(cur.lastrowid)
            self._con.commit()
        return ids

    def _evento(self, row: sqlite3.Row) -> Evento:
        return Evento(
            id=row["id"], ts=datetime.fromisoformat(row["ts"]), tecnico=row["tecnico"], os=row["os"],
            tipo=row["tipo"], motivo=row["motivo"], auto=bool(row["auto"]), grupo=row["grupo"],
            origem=row["origem"], criado_em=datetime.fromisoformat(row["criado_em"]),
        )

    def eventos(self, desde: datetime | None = None, ate: datetime | None = None) -> list[Evento]:
        sql, args = "SELECT * FROM eventos WHERE 1=1", []
        if desde:
            sql += " AND ts >= ?"
            args.append(iso(desde))
        if ate:
            sql += " AND ts < ?"
            args.append(iso(ate))
        sql += " ORDER BY ts, id"
        with self._lock:
            return [self._evento(r) for r in self._con.execute(sql, args).fetchall()]

    def evento(self, evento_id: int) -> Evento | None:
        with self._lock:
            row = self._con.execute("SELECT * FROM eventos WHERE id=?", (evento_id,)).fetchone()
        return self._evento(row) if row else None

    def apagar_grupo(self, grupo: str) -> int:
        with self._lock:
            cur = self._con.execute("DELETE FROM eventos WHERE grupo=?", (grupo,))
            self._con.commit()
            return cur.rowcount

    def contar_eventos(self) -> int:
        with self._lock:
            return self._con.execute("SELECT COUNT(*) FROM eventos").fetchone()[0]

    # ── cache das OS ──────────────────────────────────────────────────
    def salvar_ordens(self, ordens: list[dict[str, Any]]) -> None:
        agora = iso(agora_utc())
        numeros = [o["numero"] for o in ordens]
        with self._lock:
            for o in ordens:
                self._con.execute(
                    "INSERT INTO ordens_cache (numero, dados, primeira_vez, atualizado_em) VALUES (?,?,?,?) "
                    "ON CONFLICT(numero) DO UPDATE SET dados=excluded.dados, atualizado_em=excluded.atualizado_em",
                    (o["numero"], json.dumps(o, ensure_ascii=False), agora, agora),
                )
            if numeros:
                marks = ",".join("?" for _ in numeros)
                self._con.execute(f"DELETE FROM ordens_cache WHERE numero NOT IN ({marks})", numeros)
            else:
                self._con.execute("DELETE FROM ordens_cache")
            self._con.commit()

    def ordens(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._con.execute("SELECT dados, primeira_vez FROM ordens_cache").fetchall()
        out = []
        for r in rows:
            d = json.loads(r["dados"])
            d["_primeira_vez"] = r["primeira_vez"]
            out.append(d)
        return out

    # ── chave/valor ───────────────────────────────────────────────────
    def kv_set(self, chave: str, valor: Any) -> None:
        with self._lock:
            self._con.execute(
                "INSERT INTO kv (chave, valor) VALUES (?,?) ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                (chave, json.dumps(valor, ensure_ascii=False, default=str)),
            )
            self._con.commit()

    def kv_get(self, chave: str, padrao: Any = None) -> Any:
        with self._lock:
            row = self._con.execute("SELECT valor FROM kv WHERE chave=?", (chave,)).fetchone()
        return json.loads(row["valor"]) if row else padrao
