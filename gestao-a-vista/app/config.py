"""Configuração do Gestão à Vista (config.json + .env)."""

from __future__ import annotations

import json
import os
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parent.parent
DIAS = ["seg", "ter", "qua", "qui", "sex", "sab", "dom"]


def carregar_env(caminho: Path) -> None:
    """Lê um .env simples (CHAVE=valor) sem sobrescrever variáveis já definidas."""
    if not caminho.exists():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
            valor = valor[1:-1]
        os.environ.setdefault(chave.strip(), valor)


def normalizar(texto: str) -> str:
    """minúsculas, sem acentos, espaços simples."""
    sem_acento = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(sem_acento.lower().split())


def _hora(valor: str) -> time:
    h, m = valor.split(":")
    return time(int(h), int(m))


@dataclass
class Config:
    loja: str = "Minha Loja"
    fonte: str = "demo"
    fuso: str = "America/Campo_Grande"
    porta: int = 8080
    intervalo_sync_segundos: int = 60
    tecnicos: list[str] = field(default_factory=list)
    expediente: dict[str, list[str] | None] = field(default_factory=dict)
    pausar_tudo_no_fechamento: bool = True
    metas: dict[str, Any] = field(default_factory=dict)
    prazo_padrao_horas: float = 48
    cobrar_aprovacao_apos_horas: float = 24
    desfazer_ate_minutos: float = 10
    status: dict[str, list[str]] = field(default_factory=dict)
    caminho: str = ""

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.fuso)

    # ── expediente ────────────────────────────────────────────────────
    def horario(self, dia: date) -> tuple[datetime, datetime] | None:
        faixa = self.expediente.get(DIAS[dia.weekday()])
        if not faixa:
            return None
        abre, fecha = _hora(faixa[0]), _hora(faixa[1])
        return (datetime.combine(dia, abre, tzinfo=self.tz), datetime.combine(dia, fecha, tzinfo=self.tz))

    def fechamento(self, dia: date) -> datetime | None:
        h = self.horario(dia)
        return h[1] if h else None

    # ── metas ─────────────────────────────────────────────────────────
    def meta_vendas(self, dia: date) -> float:
        por_dia = self.metas.get("vendas_por_dia") or {}
        chave = DIAS[dia.weekday()]
        if chave in por_dia:
            return float(por_dia[chave] or 0)
        return float(self.metas.get("vendas_dia") or 0)

    def meta_os(self) -> int:
        return int(self.metas.get("os_finalizadas_dia") or 0)

    # ── status do Simpllis → categoria ────────────────────────────────
    def classificar(self, status: str) -> tuple[str, bool]:
        """Retorna (categoria, reconhecido). Ordem do config importa."""
        alvo = normalizar(status)
        if not alvo:
            return "aberta", False
        for categoria, chaves in self.status.items():
            for chave in chaves:
                if normalizar(chave) == alvo:
                    return categoria, True
        for categoria, chaves in self.status.items():
            for chave in chaves:
                c = normalizar(chave)
                if c and c in alvo:
                    return categoria, True
        return "aberta", False


def carregar(caminho: str | os.PathLike | None = None) -> Config:
    carregar_env(RAIZ / ".env")
    candidato = Path(caminho or os.environ.get("GAV_CONFIG") or RAIZ / "config.json")
    if not candidato.exists():
        candidato = RAIZ / "config.example.json"
    dados = json.loads(candidato.read_text(encoding="utf-8"))
    cfg = Config(**{k: v for k, v in dados.items() if k in Config.__dataclass_fields__})
    cfg.caminho = str(candidato)
    if os.environ.get("GAV_FONTE"):
        cfg.fonte = os.environ["GAV_FONTE"]
    if os.environ.get("GAV_PORTA"):
        cfg.porta = int(os.environ["GAV_PORTA"])
    return cfg
