"""Reconstrói o estado de cada OS e de cada técnico a partir dos eventos.

Eventos (tabela ``eventos``):
- ``inicio``  técnico começou/retomou a OS
- ``pausa``   parou (motivo: peca, orcamento, cliente, prioridade, intervalo;
              automáticos: troca = começou outra OS, assumida = outro técnico pegou,
              fechamento = fim do expediente)
- ``fim``     terminou o serviço
- ``contato`` balcão falou com o cliente (limpa o item de "Falar com cliente")
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

from .db import Evento

MOTIVOS_PAUSA = {
    "peca": "Aguardando peça",
    "orcamento": "Orçamento pronto",
    "cliente": "Falar com cliente",
    "prioridade": "Outra prioridade",
    "intervalo": "Intervalo",
    "troca": "Trocou de OS",
    "assumida": "Outro técnico assumiu",
    "fechamento": "Fim do expediente",
}
MOTIVOS_AUTOMATICOS = {"troca", "assumida", "fechamento"}


@dataclass
class Sessao:
    tecnico: str
    inicio: datetime
    fim: datetime | None = None

    def segundos_em(self, de: datetime, ate: datetime, agora: datetime) -> float:
        fim = self.fim or agora
        a, b = max(self.inicio, de), min(fim, ate)
        return max(0.0, (b - a).total_seconds())


@dataclass
class EstadoOS:
    numero: str
    estado: str | None = None          # andamento | pausada | finalizada
    tecnico: str | None = None         # técnico da sessão atual / última
    desde: datetime | None = None      # início da sessão atual ou da pausa
    motivo: str | None = None
    motivo_auto: bool = False
    primeiro_inicio: datetime | None = None
    finalizada_em: datetime | None = None
    finalizada_por: str | None = None
    pausas: int = 0
    trocas: int = 0
    retrabalhos: int = 0
    ultimo_contato: datetime | None = None
    sessoes: list[Sessao] = field(default_factory=list)
    tecnicos: list[str] = field(default_factory=list)

    def segundos(self, agora: datetime) -> float:
        total = 0.0
        for s in self.sessoes:
            total += ((s.fim or agora) - s.inicio).total_seconds()
        return max(0.0, total)

    def sessao_aberta(self) -> Sessao | None:
        if self.sessoes and self.sessoes[-1].fim is None:
            return self.sessoes[-1]
        return None


def _fechar(os_: EstadoOS, ts: datetime) -> None:
    s = os_.sessao_aberta()
    if s is not None:
        s.fim = max(ts, s.inicio)


def reconstruir(eventos: Iterable[Evento]) -> dict[str, EstadoOS]:
    estados: dict[str, EstadoOS] = {}
    for ev in sorted(eventos, key=lambda e: (e.ts, e.id)):
        os_ = estados.setdefault(ev.os, EstadoOS(numero=ev.os))
        if ev.tipo == "inicio":
            _fechar(os_, ev.ts)
            if os_.estado == "finalizada":
                os_.retrabalhos += 1
            os_.estado = "andamento"
            os_.tecnico = ev.tecnico
            os_.desde = ev.ts
            os_.motivo = None
            os_.motivo_auto = False
            os_.primeiro_inicio = os_.primeiro_inicio or ev.ts
            os_.sessoes.append(Sessao(ev.tecnico, ev.ts))
            if ev.tecnico not in os_.tecnicos:
                os_.tecnicos.append(ev.tecnico)
        elif ev.tipo == "pausa":
            if os_.estado == "andamento":
                _fechar(os_, ev.ts)
            os_.estado = "pausada"
            os_.desde = ev.ts
            os_.motivo = ev.motivo
            os_.motivo_auto = ev.auto
            if ev.auto:
                if ev.motivo == "troca":
                    os_.trocas += 1
            else:
                os_.pausas += 1
                os_.tecnico = os_.tecnico or ev.tecnico
        elif ev.tipo == "fim":
            _fechar(os_, ev.ts)
            os_.estado = "finalizada"
            os_.desde = ev.ts
            os_.motivo = None
            os_.finalizada_em = ev.ts
            os_.finalizada_por = ev.tecnico
            os_.tecnico = os_.tecnico or ev.tecnico
            if ev.tecnico not in os_.tecnicos:
                os_.tecnicos.append(ev.tecnico)
        elif ev.tipo == "contato":
            os_.ultimo_contato = ev.ts
    return estados


@dataclass
class ResumoTecnico:
    nome: str
    os_atual: str | None = None
    desde: datetime | None = None
    iniciadas: int = 0
    finalizadas: int = 0
    pausas: int = 0
    trocas: int = 0
    segundos: float = 0.0
    pausadas_comigo: list[dict] = field(default_factory=list)
    os_finalizadas: list[str] = field(default_factory=list)
    media_por_os: float | None = None

    def to_dict(self) -> dict:
        return {
            "nome": self.nome,
            "os_atual": self.os_atual,
            "desde": self.desde.isoformat() if self.desde else None,
            "iniciadas": self.iniciadas,
            "finalizadas": self.finalizadas,
            "pausas": self.pausas,
            "trocas": self.trocas,
            "segundos": round(self.segundos),
            "media_por_os_segundos": round(self.media_por_os) if self.media_por_os is not None else None,
            "pausadas_comigo": self.pausadas_comigo,
            "os_finalizadas": self.os_finalizadas,
        }


def resumo_tecnicos(
    nomes: list[str],
    eventos: list[Evento],
    estados: dict[str, EstadoOS],
    de: datetime,
    ate: datetime,
    agora: datetime,
) -> dict[str, ResumoTecnico]:
    """Números por técnico no intervalo [de, ate)."""
    resumo: dict[str, ResumoTecnico] = {n: ResumoTecnico(n) for n in nomes}

    def get(nome: str) -> ResumoTecnico:
        return resumo.setdefault(nome, ResumoTecnico(nome))

    iniciadas: dict[str, set[str]] = {}
    for ev in eventos:
        if not (de <= ev.ts < ate):
            continue
        r = get(ev.tecnico)
        if ev.tipo == "inicio":
            iniciadas.setdefault(ev.tecnico, set()).add(ev.os)
        elif ev.tipo == "fim":
            r.finalizadas += 1
            r.os_finalizadas.append(ev.os)
        elif ev.tipo == "pausa":
            if ev.auto and ev.motivo == "troca":
                r.trocas += 1
            elif not ev.auto:
                r.pausas += 1
    for nome, conj in iniciadas.items():
        get(nome).iniciadas = len(conj)

    for os_ in estados.values():
        for s in os_.sessoes:
            get(s.tecnico).segundos += s.segundos_em(de, ate, agora)
        aberta = os_.sessao_aberta()
        if aberta is not None:
            r = get(aberta.tecnico)
            if r.desde is None or aberta.inicio > r.desde:
                r.os_atual, r.desde = os_.numero, aberta.inicio
        elif os_.estado == "pausada" and os_.tecnico:
            get(os_.tecnico).pausadas_comigo.append({
                "os": os_.numero, "motivo": os_.motivo, "desde": os_.desde.isoformat() if os_.desde else None,
            })
    for r in resumo.values():
        r.pausadas_comigo.sort(key=lambda p: p["desde"] or "")
        tempos = [estados[n].segundos(agora) for n in r.os_finalizadas if n in estados]
        if tempos:
            r.media_por_os = sum(tempos) / len(tempos)
    return resumo
