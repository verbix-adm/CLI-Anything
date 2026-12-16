"""Orquestra: sincroniza com a fonte, registra ações dos técnicos e publica o painel."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from datetime import datetime, time, timedelta
from typing import Any

from . import painel
from .config import Config
from .db import Banco, agora_utc
from .estado import MOTIVOS_PAUSA, EstadoOS, reconstruir, resumo_tecnicos
from .fontes import criar as criar_fonte

log = logging.getLogger("gestao")

ACOES = {"iniciar", "pausar", "finalizar"}


class ErroAcao(ValueError):
    pass


class Servico:
    def __init__(self, cfg: Config, banco: Banco, fonte=None):
        self.cfg = cfg
        self.banco = banco
        self.fonte = fonte if fonte is not None else criar_fonte(cfg.fonte, cfg)
        self._lock = threading.RLock()
        self._assinantes: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ultimo_json: str = ""
        self.sync: dict[str, Any] = banco.kv_get("sync", {}) or {}
        self.sync.update({"fonte": self.fonte.nome, "rodando": False})
        self.vendas: dict[str, Any] | None = banco.kv_get("vendas")
        if self.vendas and self.vendas.get("dia") != self._hoje().isoformat():
            self.vendas = None
        if self.fonte.nome == "demo" and banco.contar_eventos() == 0 and hasattr(self.fonte, "eventos_iniciais"):
            banco.inserir_eventos(dict(e, grupo=f"demo-{i}", origem="demo")
                                  for i, e in enumerate(self.fonte.eventos_iniciais()))

    # ── tempo ─────────────────────────────────────────────────────────
    def agora(self) -> datetime:
        return datetime.now(self.cfg.tz)

    def _hoje(self):
        return self.agora().date()

    def _inicio_dia(self, dia=None) -> datetime:
        return datetime.combine(dia or self._hoje(), time(0, 0), tzinfo=self.cfg.tz)

    # ── estado ────────────────────────────────────────────────────────
    def estados(self) -> dict[str, EstadoOS]:
        return reconstruir(self.banco.eventos())

    def ordens(self) -> list[dict[str, Any]]:
        return self.banco.ordens()

    def achar_os(self, numero: str) -> dict[str, Any] | None:
        for o in self.ordens():
            if painel.numero_igual(o.get("numero", ""), numero):
                return o
        return None

    def numero_canonico(self, numero: str) -> str:
        numero = str(numero).strip().lstrip("#").strip()
        o = self.achar_os(numero)
        if o:
            return o["numero"]
        for n in self.estados():
            if painel.numero_igual(n, numero):
                return n
        return numero

    # ── sincronização ─────────────────────────────────────────────────
    def sincronizar(self) -> dict[str, Any]:
        """Busca OS e vendas na fonte. Erros não apagam os últimos dados bons."""
        inicio = agora_utc()
        self.sync["rodando"] = True
        erros = []
        try:
            ordens = self.fonte.buscar_ordens()
            self.banco.salvar_ordens(ordens)
            self.sync["ordens"] = len(ordens)
            self.sync["ultimo_ok"] = inicio.isoformat(timespec="seconds")
        except Exception as exc:  # noqa: BLE001
            log.exception("falha ao buscar OS")
            erros.append(f"OS: {exc}")
        try:
            vendas = self.fonte.buscar_vendas_hoje()
            if vendas is not None:
                vendas = dict(vendas, dia=self._hoje().isoformat())
                self.vendas = vendas
                self.banco.kv_set("vendas", vendas)
        except Exception as exc:  # noqa: BLE001
            log.exception("falha ao buscar vendas")
            erros.append(f"Vendas: {exc}")
        self.sync.update({
            "rodando": False,
            "ultima_tentativa": inicio.isoformat(timespec="seconds"),
            "ok": not erros,
            "erro": " | ".join(erros)[:400] if erros else None,
            "duracao_ms": int((agora_utc() - inicio).total_seconds() * 1000),
        })
        self.banco.kv_set("sync", {k: v for k, v in self.sync.items() if k != "rodando"})
        self.fechar_expediente()
        self.publicar()
        return dict(self.sync)

    def fechar_expediente(self) -> int:
        """Pausa automaticamente quem esqueceu OS rodando depois do fechamento."""
        if not self.cfg.pausar_tudo_no_fechamento:
            return 0
        agora = self.agora()
        novos = []
        for numero, est in self.estados().items():
            sessao = est.sessao_aberta()
            if sessao is None:
                continue
            ini = sessao.inicio.astimezone(self.cfg.tz)
            fecha = self.cfg.fechamento(ini.date())
            quando = None
            if fecha and ini < fecha <= agora:
                quando = fecha
            elif agora.date() > ini.date():
                quando = datetime.combine(ini.date(), time(23, 59), tzinfo=self.cfg.tz)
            if quando:
                novos.append({"ts": quando, "tecnico": sessao.tecnico, "os": numero, "tipo": "pausa",
                              "motivo": "fechamento", "auto": True, "grupo": f"fech-{uuid.uuid4().hex[:8]}",
                              "origem": "sistema"})
        if novos:
            self.banco.inserir_eventos(novos)
        return len(novos)

    # ── ações dos técnicos ────────────────────────────────────────────
    def registrar(self, tecnico: str, numero: str, acao: str, motivo: str | None = None,
                  origem: str | None = None) -> dict[str, Any]:
        tecnico = (tecnico or "").strip()
        if not tecnico:
            raise ErroAcao("Escolha o técnico.")
        if acao not in ACOES:
            raise ErroAcao("Ação inválida.")
        if not str(numero or "").strip():
            raise ErroAcao("Digite o número da OS.")
        if motivo and motivo not in MOTIVOS_PAUSA:
            raise ErroAcao("Motivo inválido.")
        with self._lock:
            numero = self.numero_canonico(numero)
            estados = self.estados()
            est = estados.get(numero)
            agora = agora_utc()
            grupo = uuid.uuid4().hex[:12]
            novos: list[dict[str, Any]] = []
            avisos: list[str] = []

            def ev(tipo, tec, os_, motivo=None, auto=False):
                novos.append({"ts": agora, "tecnico": tec, "os": os_, "tipo": tipo, "motivo": motivo,
                              "auto": auto, "grupo": grupo, "origem": origem})

            if acao == "iniciar":
                if est and est.estado == "andamento" and est.tecnico == tecnico:
                    raise ErroAcao(f"A OS {numero} já está em andamento com você.")
                if est and est.estado == "andamento":
                    ev("pausa", est.tecnico, numero, "assumida", auto=True)
                    avisos.append(f"{est.tecnico} estava nessa OS — foi pausada para ele.")
                for outro_num, outro in estados.items():
                    if outro_num != numero and outro.estado == "andamento" and outro.tecnico == tecnico:
                        ev("pausa", tecnico, outro_num, "troca", auto=True)
                        avisos.append(f"A OS {outro_num} ficou pausada (você trocou de OS).")
                if est and est.estado == "finalizada":
                    avisos.append("Essa OS já tinha sido finalizada — registrado como retorno.")
                ev("inicio", tecnico, numero)
            elif acao == "pausar":
                if not est or est.estado != "andamento":
                    raise ErroAcao(f"A OS {numero} não está em andamento.")
                ev("pausa", tecnico, numero, motivo)
            elif acao == "finalizar":
                if est and est.estado == "finalizada":
                    raise ErroAcao(f"A OS {numero} já está finalizada.")
                if not est:
                    avisos.append("Não tinha início registrado — o tempo dessa OS ficou zerado.")
                ev("fim", tecnico, numero)

            ids = self.banco.inserir_eventos(novos)
        if self.achar_os(numero) is None:
            avisos.append("OS ainda não apareceu no Simpllis (confira o número).")
        self.publicar()
        return {"ok": True, "os": numero, "acao": acao, "grupo": grupo, "evento_id": ids[-1], "avisos": avisos,
                "detalhe": self.detalhe_os(numero)}

    def registrar_contato(self, numero: str, quem: str) -> dict[str, Any]:
        numero = self.numero_canonico(numero)
        grupo = uuid.uuid4().hex[:12]
        self.banco.inserir_eventos([{"ts": agora_utc(), "tecnico": quem or "Balcão", "os": numero,
                                     "tipo": "contato", "grupo": grupo, "origem": "balcao"}])
        self.publicar()
        return {"ok": True, "os": numero, "grupo": grupo}

    def desfazer(self, grupo: str, tecnico: str) -> dict[str, Any]:
        eventos = [e for e in self.banco.eventos() if e.grupo == grupo]
        if not eventos:
            raise ErroAcao("Nada para desfazer.")
        principal = eventos[-1]
        if principal.tecnico != tecnico and not any(e.tecnico == tecnico for e in eventos):
            raise ErroAcao("Só quem registrou pode desfazer.")
        limite = timedelta(minutes=self.cfg.desfazer_ate_minutos)
        if principal.criado_em and agora_utc() - principal.criado_em > limite:
            raise ErroAcao(f"Só dá para desfazer nos primeiros {int(self.cfg.desfazer_ate_minutos)} minutos.")
        n = self.banco.apagar_grupo(grupo)
        self.publicar()
        return {"ok": True, "removidos": n}

    # ── leituras ──────────────────────────────────────────────────────
    def detalhe_os(self, numero: str) -> dict[str, Any]:
        numero = self.numero_canonico(numero)
        o = self.achar_os(numero) or {"numero": numero, "status": ""}
        estados = self.estados()
        v = painel.visao_os(o, estados.get(numero), self.cfg, self.agora())
        v["encontrada"] = self.achar_os(numero) is not None
        return v

    def montar_painel(self) -> dict[str, Any]:
        agora = self.agora()
        eventos_hoje = self.banco.eventos(desde=self._inicio_dia() - timedelta(hours=0))
        estados = self.estados()
        return painel.montar(self.ordens(), estados, eventos_hoje, self.vendas, self.cfg, agora, dict(self.sync))

    def montar_fila(self, tecnico: str | None) -> dict[str, Any]:
        return painel.fila(self.ordens(), self.estados(), self.cfg, self.agora(), tecnico)

    def relatorio(self, de, ate) -> dict[str, Any]:
        ini = self._inicio_dia(de)
        fim = self._inicio_dia(ate) + timedelta(days=1)
        eventos = self.banco.eventos()
        estados = reconstruir(eventos)
        resumo = resumo_tecnicos(self.cfg.tecnicos, eventos, estados, ini, fim, self.agora())
        no_periodo = [e for e in eventos if ini <= e.ts < fim]
        ordens = {o["numero"]: o for o in self.ordens()}
        linhas = []
        for e in reversed(no_periodo):
            o = ordens.get(e.os) or {}
            linhas.append(dict(e.to_dict(), aparelho=o.get("aparelho", ""), cliente=o.get("cliente", ""),
                               motivo_nome=MOTIVOS_PAUSA.get(e.motivo or "", e.motivo)))
        paradas = []
        for numero, est in estados.items():
            if est.estado == "pausada":
                o = ordens.get(numero) or {}
                paradas.append({"os": numero, "tecnico": est.tecnico, "motivo": est.motivo,
                                "motivo_nome": MOTIVOS_PAUSA.get(est.motivo or "", est.motivo),
                                "desde": est.desde.isoformat() if est.desde else None,
                                "aparelho": o.get("aparelho", ""), "cliente": o.get("cliente", ""),
                                "segundos_trabalhados": round(est.segundos(self.agora()))})
        paradas.sort(key=lambda p: p["desde"] or "")
        return {"de": de.isoformat(), "ate": ate.isoformat(),
                "tecnicos": [r.to_dict() for r in resumo.values()], "paradas": paradas, "eventos": linhas}

    # ── publicação em tempo real (SSE) ────────────────────────────────
    def ligar_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def assinar(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5)
        self._assinantes.add(q)
        return q

    def cancelar(self, q: asyncio.Queue) -> None:
        self._assinantes.discard(q)

    def painel_json(self) -> str:
        return json.dumps(self.montar_painel(), ensure_ascii=False, default=str)

    def publicar(self, forcar: bool = True) -> None:
        dados = self.painel_json()
        if not forcar and dados == self._ultimo_json:
            return
        self._ultimo_json = dados
        if self._loop is None:
            return

        def entregar():
            for q in list(self._assinantes):
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(dados)

        try:
            self._loop.call_soon_threadsafe(entregar)
        except RuntimeError:
            pass
