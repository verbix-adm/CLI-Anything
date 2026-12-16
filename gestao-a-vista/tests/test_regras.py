"""Testes das regras: eventos → estado, painel e ações dos técnicos."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.config import Config, carregar
from app.db import Banco, Evento
from app.estado import reconstruir, resumo_tecnicos
from app import painel
from app.servico import ErroAcao, Servico

UTC = timezone.utc
T0 = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)  # 09:00 em Campo Grande


def ev(i, minutos, tecnico, os_, tipo, motivo=None, auto=False):
    return Evento(id=i, ts=T0 + timedelta(minutes=minutos), tecnico=tecnico, os=os_, tipo=tipo, motivo=motivo, auto=auto)


@pytest.fixture
def cfg():
    c = carregar()  # config.example.json
    c.tecnicos = ["Ana", "Beto"]
    return c


class FonteFake:
    nome = "fake"

    def __init__(self, ordens=None, vendas=None):
        self.ordens = ordens or []
        self.vendas = vendas

    def buscar_ordens(self):
        return self.ordens

    def buscar_vendas_hoje(self):
        return self.vendas


# ── estado ────────────────────────────────────────────────────────────
def test_tempo_trabalhado_soma_sessoes():
    estados = reconstruir([
        ev(1, 0, "Ana", "10", "inicio"),
        ev(2, 30, "Ana", "10", "pausa", "peca"),
        ev(3, 60, "Ana", "10", "inicio"),
        ev(4, 75, "Ana", "10", "fim"),
    ])
    e = estados["10"]
    assert e.estado == "finalizada"
    assert e.segundos(T0 + timedelta(hours=5)) == 45 * 60
    assert e.pausas == 1


def test_troca_conta_como_largada():
    estados = reconstruir([
        ev(1, 0, "Ana", "10", "inicio"),
        ev(2, 20, "Ana", "10", "pausa", "troca", auto=True),
        ev(3, 20, "Ana", "11", "inicio"),
    ])
    assert estados["10"].estado == "pausada"
    assert estados["10"].trocas == 1
    assert estados["10"].pausas == 0
    agora = T0 + timedelta(minutes=50)
    r = resumo_tecnicos(["Ana"], [ev(2, 20, "Ana", "10", "pausa", "troca", auto=True)], estados,
                        T0 - timedelta(hours=1), T0 + timedelta(hours=10), agora)
    assert r["Ana"].trocas == 1
    assert r["Ana"].os_atual == "11"
    assert r["Ana"].pausadas_comigo[0]["os"] == "10"
    assert r["Ana"].segundos == 50 * 60


def test_retorno_depois_de_finalizada():
    estados = reconstruir([ev(1, 0, "Ana", "10", "inicio"), ev(2, 10, "Ana", "10", "fim"),
                           ev(3, 30, "Beto", "10", "inicio")])
    assert estados["10"].retrabalhos == 1
    assert estados["10"].estado == "andamento"
    assert estados["10"].tecnico == "Beto"


# ── classificação de status ───────────────────────────────────────────
@pytest.mark.parametrize("status,categoria", [
    ("Aberta", "aberta"),
    ("EM ANDAMENTO", "andamento"),
    ("Aguardando aprovação", "aguardando_aprovacao"),
    ("Orçamento", "orcamento"),
    ("Aguardando peça", "aguardando_peca"),
    ("Pronta", "pronta"),
    ("Entregue", "encerrada"),
    ("Cancelada", "encerrada"),
])
def test_classificar(cfg, status, categoria):
    assert cfg.classificar(status)[0] == categoria


def test_status_desconhecido_vai_para_aberta(cfg):
    assert cfg.classificar("Xyz qualquer") == ("aberta", False)


# ── painel ────────────────────────────────────────────────────────────
def os_(numero, status, entrada_h, prazo_h=None, **extra):
    entrada = T0 - timedelta(hours=entrada_h)
    d = {"numero": numero, "status": status, "entrada": entrada.isoformat(), "cliente": "Maria Souza",
         "aparelho": "iPhone 13", "telefone": "67999990000"}
    if prazo_h is not None:
        d["prazo"] = (entrada + timedelta(hours=prazo_h)).isoformat()
    d.update(extra)
    return d


def test_painel_listas(cfg):
    ordens = [
        os_("1", "Aberta", 50, 24),            # atrasada e sem início
        os_("2", "Aberta", 1, 48),             # só sem início
        os_("3", "Em andamento", 5, 48),       # andamento (Simpllis)
        os_("4", "Pronta", 3, 48),             # avisar cliente
        os_("5", "Entregue", 3, 48),           # encerrada: fora
        os_("6", "Aguardando aprovação", 60, 200, atualizada_em=(T0 - timedelta(hours=30)).isoformat()),
    ]
    p = painel.montar(ordens, {}, [], {"total": 3000, "quantidade": 5, "ticket_medio": 600}, cfg, T0, {})
    assert [o["numero"] for o in p["atrasadas"]] == ["1"]
    assert [o["numero"] for o in p["sem_inicio"]] == ["1", "2"]
    motivos = {o["numero"]: o["cliente_motivo"] for o in p["cliente"]}
    assert motivos == {"4": "Avisar que está pronto", "6": "Cobrar aprovação"}
    assert p["numeros"]["na_bancada"] == 1
    assert p["meta"]["vendido"] == 3000


def test_contato_limpa_item_cliente(cfg):
    ordens = [os_("4", "Pronta", 3, 48, atualizada_em=(T0 - timedelta(hours=1)).isoformat())]
    estados = reconstruir([ev(1, -10, "Balcão", "4", "contato")])
    p = painel.montar(ordens, estados, [], None, cfg, T0, {})
    assert p["cliente"] == []


def test_registro_local_tem_prioridade_sobre_simpllis(cfg):
    ordens = [os_("1", "Aberta", 2, 48)]
    estados = reconstruir([ev(1, -30, "Ana", "1", "inicio")])
    p = painel.montar(ordens, estados, [], None, cfg, T0, {})
    assert p["sem_inicio"] == []
    assert p["numeros"]["na_bancada"] == 1


def test_prazo_so_com_data_vale_ate_fechamento(cfg):
    o = {"numero": "9", "status": "Aberta", "prazo": "2026-12-16T00:00:00-04:00"}
    prazo, estimado = painel.prazo_efetivo(o, None, cfg)
    assert not estimado
    assert prazo.astimezone(cfg.tz).hour == 18


def test_meta_ritmo(cfg):
    meio_dia = datetime(2026, 12, 16, 13, 0, tzinfo=cfg.tz)  # quarta, 50% do expediente
    assert painel.meta_vendas({"total": 2900}, cfg, meio_dia)["ritmo"] == "no_ritmo"
    assert painel.meta_vendas({"total": 1000}, cfg, meio_dia)["ritmo"] == "abaixo"
    assert painel.meta_vendas({"total": 7000}, cfg, meio_dia)["ritmo"] == "batida"


def test_numero_igual_ignora_zeros_e_hash():
    assert painel.numero_igual("#0123", "123")
    assert not painel.numero_igual("123", "124")


# ── serviço (ações) ───────────────────────────────────────────────────
@pytest.fixture
def servico(cfg):
    fonte = FonteFake([os_("100", "Aberta", 2, 48), os_("200", "Aberta", 1, 48)])
    s = Servico(cfg, Banco(":memory:"), fonte=fonte)
    s.sincronizar()
    return s


def test_iniciar_outra_pausa_a_anterior(servico):
    servico.registrar("Ana", "100", "iniciar")
    r = servico.registrar("Ana", "200", "iniciar")
    assert any("100" in a for a in r["avisos"])
    estados = servico.estados()
    assert estados["100"].estado == "pausada" and estados["100"].motivo == "troca"
    assert estados["200"].estado == "andamento"


def test_assumir_os_de_outro(servico):
    servico.registrar("Ana", "100", "iniciar")
    servico.registrar("Beto", "100", "iniciar")
    e = servico.estados()["100"]
    assert e.tecnico == "Beto" and e.estado == "andamento"


def test_erros_de_fluxo(servico):
    with pytest.raises(ErroAcao):
        servico.registrar("Ana", "100", "pausar")
    servico.registrar("Ana", "100", "iniciar")
    with pytest.raises(ErroAcao):
        servico.registrar("Ana", "100", "iniciar")
    servico.registrar("Ana", "100", "finalizar")
    with pytest.raises(ErroAcao):
        servico.registrar("Ana", "100", "finalizar")
    with pytest.raises(ErroAcao):
        servico.registrar("", "100", "iniciar")


def test_desfazer_remove_acao_inteira(servico):
    servico.registrar("Ana", "100", "iniciar")
    r = servico.registrar("Ana", "200", "iniciar")
    servico.desfazer(r["grupo"], "Ana")
    estados = servico.estados()
    assert estados["100"].estado == "andamento"
    assert "200" not in estados


def test_desfazer_de_outro_tecnico_nao_pode(servico):
    r = servico.registrar("Ana", "100", "iniciar")
    with pytest.raises(ErroAcao):
        servico.desfazer(r["grupo"], "Beto")


def test_numero_com_zero_a_esquerda_acha_a_os(servico):
    r = servico.registrar("Ana", "0100", "iniciar")
    assert r["os"] == "100"


def test_falha_na_fonte_mantem_ultimos_dados(cfg):
    class Quebrada(FonteFake):
        def buscar_ordens(self):
            raise RuntimeError("fora do ar")

    s = Servico(cfg, Banco(":memory:"), fonte=FonteFake([os_("1", "Aberta", 1, 48)]))
    s.sincronizar()
    s.fonte = Quebrada()
    sync = s.sincronizar()
    assert sync["ok"] is False and "fora do ar" in sync["erro"]
    assert len(s.ordens()) == 1


def test_fechamento_pausa_quem_esqueceu(cfg):
    s = Servico(cfg, Banco(":memory:"), fonte=FonteFake([]))
    ontem = datetime.now(cfg.tz) - timedelta(days=1)
    inicio = ontem.replace(hour=15, minute=0, second=0, microsecond=0)
    s.banco.inserir_eventos([{"ts": inicio, "tecnico": "Ana", "os": "7", "tipo": "inicio"}])
    assert s.fechar_expediente() == 1
    e = s.estados()["7"]
    assert e.estado == "pausada" and e.motivo == "fechamento"
    assert e.segundos(datetime.now(UTC)) <= 9 * 3600
