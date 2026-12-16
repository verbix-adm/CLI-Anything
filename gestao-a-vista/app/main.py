"""Servidor web do Gestão à Vista.

Telas:
  /tv          painel da TV (não precisa tocar, atualiza sozinho)
  /tecnico     registro rápido de início/pausa/fim + fila do técnico + balcão
  /relatorio   números por técnico e histórico
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import socket
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config as config_mod
from .db import Banco
from .estado import MOTIVOS_PAUSA
from .painel import VERSAO
from .servico import ErroAcao, Servico

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("gestao")

WEB = config_mod.RAIZ / "web"


class Acao(BaseModel):
    tecnico: str
    os: str
    acao: str
    motivo: str | None = None


class Desfazer(BaseModel):
    tecnico: str


class Contato(BaseModel):
    quem: str = "Balcão"


def criar_app(cfg: config_mod.Config | None = None, servico: Servico | None = None,
              sincronizar_ao_iniciar: bool = True) -> FastAPI:
    cfg = cfg or config_mod.carregar()
    if servico is None:
        pasta = Path(os.environ.get("GAV_DADOS", config_mod.RAIZ / "dados"))
        arquivo = "demo.db" if cfg.fonte == "demo" else "gestao.db"
        servico = Servico(cfg, Banco(pasta / arquivo))

    async def laco_sync():
        while True:
            try:
                await asyncio.to_thread(servico.sincronizar)
            except Exception:  # noqa: BLE001
                log.exception("erro no laço de sincronização")
            await asyncio.sleep(max(15, cfg.intervalo_sync_segundos))

    async def laco_relogio():
        # Recalcula o painel a cada 30 s (atrasos mudam com o tempo, mesmo sem dados novos).
        while True:
            await asyncio.sleep(30)
            try:
                await asyncio.to_thread(servico.publicar)
            except Exception:  # noqa: BLE001
                log.exception("erro ao publicar painel")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        servico.ligar_loop(asyncio.get_running_loop())
        tarefas = []
        if sincronizar_ao_iniciar:
            tarefas = [asyncio.create_task(laco_sync()), asyncio.create_task(laco_relogio())]
        yield
        for t in tarefas:
            t.cancel()

    app = FastAPI(title="Gestão à Vista", version=VERSAO, lifespan=lifespan)
    app.state.servico = servico
    app.mount("/static", StaticFiles(directory=WEB), name="static")

    def pagina(nome: str) -> FileResponse:
        return FileResponse(WEB / nome, headers={"Cache-Control": "no-cache"})

    @app.get("/", include_in_schema=False)
    def inicio():
        return pagina("index.html")

    @app.get("/tv", include_in_schema=False)
    def tv():
        return pagina("tv.html")

    @app.get("/tecnico", include_in_schema=False)
    def tecnico():
        return pagina("tecnico.html")

    @app.get("/relatorio", include_in_schema=False)
    def relatorio_pagina():
        return pagina("relatorio.html")

    # ── API ───────────────────────────────────────────────────────────
    @app.get("/api/config")
    def api_config():
        return {"loja": cfg.loja, "fuso": cfg.fuso, "tecnicos": cfg.tecnicos, "motivos": MOTIVOS_PAUSA, "versao": VERSAO,
                "fonte": servico.fonte.nome, "desfazer_ate_minutos": cfg.desfazer_ate_minutos,
                "enderecos": enderecos_rede(cfg.porta)}

    @app.get("/api/painel")
    def api_painel():
        return JSONResponse(servico.montar_painel())

    @app.get("/api/stream")
    async def api_stream(request: Request):
        fila = servico.assinar()

        async def gerar():
            try:
                yield "retry: 5000\n\n"
                dados = await asyncio.to_thread(servico.painel_json)
                yield f"event: painel\ndata: {dados}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        dados = await asyncio.wait_for(fila.get(), timeout=15)
                        yield f"event: painel\ndata: {dados}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                servico.cancelar(fila)

        return StreamingResponse(gerar(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/os/{numero}")
    def api_os(numero: str):
        return servico.detalhe_os(numero)

    @app.get("/api/fila")
    def api_fila(tecnico: str | None = None):
        return servico.montar_fila(tecnico)

    @app.post("/api/eventos")
    def api_registrar(acao: Acao, request: Request):
        try:
            return servico.registrar(acao.tecnico, acao.os, acao.acao, acao.motivo,
                                     origem=request.client.host if request.client else None)
        except ErroAcao as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/eventos/{grupo}/desfazer")
    def api_desfazer(grupo: str, corpo: Desfazer):
        try:
            return servico.desfazer(grupo, corpo.tecnico)
        except ErroAcao as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cliente/{numero}/feito")
    def api_contato(numero: str, corpo: Contato):
        return servico.registrar_contato(numero, corpo.quem)

    @app.post("/api/sync")
    async def api_sync():
        return await asyncio.to_thread(servico.sincronizar)

    @app.get("/api/status")
    def api_status():
        p = servico.montar_painel()
        return {"versao": VERSAO, "fonte": servico.fonte.nome, "config": cfg.caminho, "sync": servico.sync,
                "ordens_em_cache": len(servico.ordens()), "status_nao_reconhecidos": p["desconhecidos"]}

    def _periodo(de: str | None, ate: str | None) -> tuple[date, date]:
        hoje = datetime.now(cfg.tz).date()
        d1 = date.fromisoformat(de) if de else hoje
        d2 = date.fromisoformat(ate) if ate else d1
        if d2 < d1:
            d1, d2 = d2, d1
        if (d2 - d1) > timedelta(days=400):
            raise HTTPException(400, "Período muito grande.")
        return d1, d2

    @app.get("/api/relatorio")
    def api_relatorio(de: str | None = None, ate: str | None = None):
        return servico.relatorio(*_periodo(de, ate))

    @app.get("/api/eventos.csv")
    def api_csv(de: str | None = None, ate: str | None = None):
        d1, d2 = _periodo(de, ate)
        dados = servico.relatorio(d1, d2)
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["data_hora", "tecnico", "os", "acao", "motivo", "automatico", "aparelho", "cliente"])
        for e in reversed(dados["eventos"]):
            local = datetime.fromisoformat(e["ts"]).astimezone(cfg.tz).strftime("%d/%m/%Y %H:%M:%S")
            w.writerow([local, e["tecnico"], e["os"], e["tipo"], e["motivo_nome"] or "", "sim" if e["auto"] else "",
                        e["aparelho"], e["cliente"]])
        nome = f"registros_{d1.isoformat()}_{d2.isoformat()}.csv"
        return StreamingResponse(iter(["﻿" + buf.getvalue()]), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{nome}"'})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return RedirectResponse("/static/favicon.svg")

    return app


def enderecos_rede(porta: int) -> list[str]:
    ips = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return [f"http://{ip}:{porta}" for ip in sorted(ips) if not ip.startswith("127.")]


def main() -> None:
    import uvicorn

    cfg = config_mod.carregar()
    app = criar_app(cfg)
    print("\n  Gestão à Vista —", cfg.loja, f"(fonte: {cfg.fonte})")
    print(f"  TV:       http://localhost:{cfg.porta}/tv")
    for end in enderecos_rede(cfg.porta):
        print(f"  Técnicos: {end}/tecnico")
    print()
    uvicorn.run(app, host="0.0.0.0", port=cfg.porta, log_level="warning")


if __name__ == "__main__":
    main()
