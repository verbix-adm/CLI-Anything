"""Testes HTTP das rotas (modo demonstração, banco temporário)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import carregar
from app.db import Banco
from app.main import criar_app
from app.servico import Servico


@pytest.fixture
def cliente():
    cfg = carregar()
    cfg.fonte = "demo"
    servico = Servico(cfg, Banco(":memory:"))
    servico.sincronizar()
    app = criar_app(cfg, servico, sincronizar_ao_iniciar=False)
    with TestClient(app) as c:
        yield c


def test_paginas(cliente):
    for rota in ("/", "/tv", "/tecnico", "/relatorio"):
        r = cliente.get(rota)
        assert r.status_code == 200 and "<html" in r.text


def test_painel_tem_blocos(cliente):
    p = cliente.get("/api/painel").json()
    for chave in ("meta", "numeros", "atrasadas", "sem_inicio", "cliente", "bancada", "fuso"):
        assert chave in p
    assert p["sync"]["fonte"] == "demo"


def test_registrar_e_desfazer(cliente):
    tec = cliente.get("/api/config").json()["tecnicos"][0]
    r = cliente.post("/api/eventos", json={"tecnico": tec, "os": "5121", "acao": "iniciar"})
    assert r.status_code == 200, r.text
    grupo = r.json()["grupo"]
    assert cliente.get("/api/os/5121").json()["local"] == "andamento"
    assert cliente.post(f"/api/eventos/{grupo}/desfazer", json={"tecnico": tec}).status_code == 200
    assert cliente.get("/api/os/5121").json()["local"] in (None, "pausada", "finalizada")


def test_acao_invalida_da_400(cliente):
    r = cliente.post("/api/eventos", json={"tecnico": "X", "os": "1", "acao": "pausar"})
    assert r.status_code == 400
    assert "não está em andamento" in r.json()["detail"]


def test_csv(cliente):
    r = cliente.get("/api/eventos.csv")
    assert r.status_code == 200
    assert r.text.lstrip("﻿").startswith("data_hora;tecnico;os;acao")


def test_contato(cliente):
    p = cliente.get("/api/painel").json()
    alvo = p["cliente"][0]["numero"]
    cliente.post(f"/api/cliente/{alvo}/feito", json={"quem": "Balcão"})
    depois = [c["numero"] for c in cliente.get("/api/painel").json()["cliente"]]
    assert alvo not in depois
