"""Tests for the Simpllis → Preço Certo bridge (no network, no browser)."""

from __future__ import annotations

import base64
import json
from datetime import date, timedelta

import httpx
import pytest
from click.testing import CliRunner

from cli_anything.simpllis.core import ponte
from cli_anything.simpllis.simpllis_cli import cli
from cli_anything.simpllis.tests.test_core import _client, _detalhe_html, _mov_p, _simpllis
from cli_anything.simpllis.utils.simpllis_backend import SimpllisClient, SimpllisError

SEGREDO = "ab" * 32
URL = "https://preco-certo.vercel.app/api/assistencia/ponte"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPLLIS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SIMPLLIS_EMAIL", raising=False)
    monkeypatch.delenv("SIMPLLIS_PASSWORD", raising=False)
    yield


def _chave(url=URL, segredo=SEGREDO, prefixo="pcs1."):
    corpo = base64.urlsafe_b64encode(json.dumps({"u": url, "k": segredo}).encode()).decode().rstrip("=")
    return prefixo + corpo


def _it(nome, tipo, valor, grupo):
    return {"id_movimento_item": 1, "nome": nome, "tipo": tipo, "valor": valor, "valor_final": valor,
            "nome_item_grupo": grupo}


def test_quantidade_do_item():
    from cli_anything.simpllis.core.ponte import _item
    assert _item({**_it("LOJISTA - software", 1, 120, ""), "quantidade": "3.0000000000"})["quantidade"] == 3.0
    assert _item(_it("Capa", 0, 60, "ACESSORIOS"))["quantidade"] == 1.0
    assert _item({**_it("x", 1, 1, ""), "quantidade": "abc"})["quantidade"] == 1.0
    assert _item({**_it("x", 1, 1, ""), "quantidade": "0"})["quantidade"] == 1.0


def test_ler_chave_do_preco_certo():
    lida = ponte.ler_chave("  " + _chave() + "\n")
    assert lida.url == URL and lida.segredo == SEGREDO
    assert ponte.ler_chave(_chave(url="http://127.0.0.1:8787/api/assistencia/ponte")).segredo == SEGREDO
    for ruim in ("", "vpt1.xxx", _chave()[:20], _chave(url="http://site.com/x"), _chave(segredo="curto")):
        with pytest.raises(ponte.PonteErro):
            ponte.ler_chave(ruim)


def _cenario():
    hoje = date.today().isoformat()
    pages = {"": ([
        _mov_p(29093, status=1, valor="300.00", venda=f"{hoje} 17:56:31"),
        _mov_p(29100, status=0, valor="500.00", obs="tela " + "x" * 3000),
        _mov_p(29101, status=1, valor="60.00"),  # só capinha: não é OS
        _mov_p(29102, status=0, ativo=0),  # excluída no Simpllis
    ], None)}
    detalhes = {
        30029093: _detalhe_html(
            [_it("troca de bateria", 1, "240.0000000000", "Serviço de assistência"),
             _it("Capa Case", 0, "60.0000000000", "ACESSORIOS")],
            aparelho={"Nome modelo": "iPhone 12", "Cor": "azul", "senha": "4321"}),
        30029100: _detalhe_html([_it("troca de tela", 1, "500", "Serviço de assistência")]),
        30029101: _detalhe_html([_it("Capa", 0, "60", "ACESSORIOS")]),
    }
    return pages, detalhes


def test_leitura_leva_so_as_os_no_formato_do_preco_certo():
    pages, detalhes = _cenario()
    calls: list = []
    cache: dict = {}
    client = _client(_simpllis(pages, detalhes, fones={7: "67999990000"}, calls=calls))
    leitura = ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert leitura["formato"] == "simpllis.assistencia.v1" and leitura["situacao"] == "ok"
    assert leitura["desde"] == (date(2026, 12, 16) - timedelta(days=30)).isoformat()
    por_numero = {o["numero"]: o for o in leitura["os"]}
    assert sorted(o["numero"] for o in leitura["os"] if ponte.e_os(o)) == ["29093", "29100"]
    # O que não é OS vai só com número e situação (sem cliente), para o Preço Certo desfazer a OS
    # antiga que deixou de ser OS.
    assert por_numero["29101"] == {"id": "30029101", "numero": "29101", "status": "venda",
                                   "entrada": por_numero["29101"]["entrada"], "valor": 0, "itens": []}
    assert por_numero["29102"]["itens"] == [] and "cliente" not in por_numero["29102"]
    paga, aberta = por_numero["29093"], por_numero["29100"]
    assert paga["status"] == "venda" and paga["pagaEm"] and paga["valor"] == 300.0
    assert paga["itens"] == [
        {"nome": "troca de bateria", "tipo": "servico", "grupo": "Serviço de assistência", "valor": 240.0,
         "quantidade": 1.0},
        {"nome": "Capa Case", "tipo": "produto", "grupo": "ACESSORIOS", "valor": 60.0, "quantidade": 1.0},
    ]
    assert paga["aparelho"] == "iPhone 12 azul" and paga["telefone"] == "67999990000"
    assert paga["id"] == "30029093" and paga["vendedor"] == "Geral Loja 1"
    assert aberta["status"] == "orcamento" and aberta["pagaEm"] is None
    assert len(aberta["defeito"]) == 1000, "texto longo é cortado, para não recusar a leitura inteira"
    assert "4321" not in json.dumps(leitura), "a senha do aparelho nunca sai"
    # As duas listas (30 dias e vendas de hoje) trazem a mesma venda: entra uma vez só.
    assert calls.count("/v2/movimento/lista") == 2
    detalhes_abertos = calls.count("/v1/movimento/operacoesComMercadoriasDetalhe")
    ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert calls.count("/v1/movimento/operacoesComMercadoriasDetalhe") == detalhes_abertos, "usa o cache"


def _preco_certo(recebidos: list, status: int = 200):
    def handler(req):
        # Preço Certo sem as fotos e os comentários (versão anterior): nada a fazer
        if req.url.path.endswith("/fotos") or req.url.path.endswith("/comentarios"):
            return httpx.Response(404, json={"error": "x"})
        recebidos.append((req.method, req.headers.get("authorization"), json.loads(req.content or b"null")))
        return httpx.Response(status, json={"ok": True} if status == 200 else {"error": "x"})
    return httpx.MockTransport(handler)


def test_ciclo_le_e_manda_com_a_chave():
    pages, detalhes = _cenario()
    recebidos: list = []
    logs: list = []
    estado = ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=logs.append,
                         client_factory=lambda: _client(_simpllis(pages, detalhes)),
                         transport=_preco_certo(recebidos))
    assert estado == "ok"
    [(metodo, auth, corpo)] = recebidos
    assert metodo == "POST" and auth == "Bearer " + SEGREDO
    assert corpo["situacao"] == "ok" and len([o for o in corpo["os"] if ponte.e_os(o)]) == 2
    assert "2 OS enviadas" in logs[-1]


def test_simpllis_pedindo_login_avisa_o_preco_certo_e_abre_o_navegador():
    recebidos: list = []
    entradas: list = []
    sem_sessao = lambda: SimpllisClient(base_url="https://simpllis.app", sess={}, auto_login=False,  # noqa: E731
                                        transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    chave = ponte.Chave(URL, SEGREDO)
    assert ponte.ciclo(chave, {}, log=lambda m: None, client_factory=sem_sessao,
                       transport=_preco_certo(recebidos)) == "login"
    assert ponte.ciclo(chave, {}, log=lambda m: None, client_factory=sem_sessao, entrar=lambda: entradas.append(1),
                       transport=_preco_certo(recebidos)) == "login"
    assert [c["situacao"] for _, _, c in recebidos] == ["login", "login"]
    assert "os" not in recebidos[0][2]
    assert entradas == [1]


def test_falha_do_simpllis_vira_aviso_de_erro():
    recebidos: list = []
    quebrado = lambda: _client(lambda r: httpx.Response(500, text="erro"))  # noqa: E731
    assert ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=lambda m: None, client_factory=quebrado,
                       transport=_preco_certo(recebidos)) == "erro"
    assert [c["situacao"] for _, _, c in recebidos] == ["erro"]


def test_respostas_do_preco_certo():
    chave = ponte.Chave(URL, SEGREDO)
    with pytest.raises(ponte.PonteErro, match="não vale mais"):
        ponte.enviar(chave, ponte.aviso("login"), transport=_preco_certo([], 401))
    with pytest.raises(ponte.PonteErro, match="desligada"):
        ponte.enviar(chave, ponte.aviso("login"), transport=_preco_certo([], 404))
    with pytest.raises(SimpllisError):
        ponte.enviar(chave, ponte.aviso("login"), transport=_preco_certo([], 503))
    ponte.conferir(chave, transport=_preco_certo([]))


def test_cli_ligar_guarda_a_chave():
    runner = CliRunner()
    r = runner.invoke(cli, ["ponte", "ligar", _chave(), "--sem-conferir"])
    assert r.exit_code == 0, r.output
    assert "preco-certo.vercel.app" in r.output
    assert ponte.carregar_chave().segredo == SEGREDO
    r = runner.invoke(cli, ["ponte", "ligar", "lixo", "--sem-conferir"])
    assert r.exit_code != 0 and "não é a chave" in r.output


def test_sem_chave_a_ponte_diz_como_ligar():
    with pytest.raises(ponte.PonteErro, match="ponte ligar"):
        ponte.carregar_chave()


def test_so_uma_ponte_por_computador(monkeypatch):
    # Duas pontes ao mesmo tempo mandariam a mesma foto duas vezes ao Simpllis: a segunda espera.
    from cli_anything.simpllis.utils import config

    monkeypatch.setattr(ponte, "carregar_chave", lambda: ponte.Chave(URL, SEGREDO))
    rodadas: list = []
    monkeypatch.setattr(ponte, "ciclo", lambda *a, **kw: rodadas.append(1))
    outra = ponte._travar(config.home() / "ponte.lock")
    assert outra is not None
    with pytest.raises(ponte.PonteErro, match="Outra ponte"):
        ponte.rodar(uma_vez=True, abrir_navegador=False, log=lambda _m: None)
    assert rodadas == []

    esperas: list = []

    def dormir(segundos):
        esperas.append(segundos)
        outra.close()  # a outra ponte fechou

    def parar(*_a, **_kw):
        rodadas.append(1)
        raise KeyboardInterrupt  # Ctrl+C depois da primeira volta

    monkeypatch.setattr(ponte.time, "sleep", dormir)
    monkeypatch.setattr(ponte, "ciclo", parar)
    logs: list = []
    with pytest.raises(KeyboardInterrupt):
        ponte.rodar(abrir_navegador=False, log=logs.append)
    assert rodadas == [1] and esperas == [ponte.TRAVA_ESPERA_S]
    assert logs[0].startswith("Outra ponte já está rodando neste computador; espero ela fechar")
    trava = ponte._travar(config.home() / "ponte.lock")
    assert trava is not None, "ao parar, a ponte solta a vez"
    trava.close()


def test_ponte_anota_o_processo_e_le_a_chave_nova_a_cada_volta(monkeypatch):
    chaves = [ponte.Chave(URL, SEGREDO), ponte.Chave(URL, "novo" * 16)]
    monkeypatch.setattr(ponte, "carregar_chave", lambda: chaves[0])
    usadas: list = []
    pids: list = []

    def volta(chave, *_a, **_kw):
        usadas.append(chave.segredo)
        pids.append(ponte.arquivo_pid().read_text(encoding="ascii").split())
        if len(usadas) == 1:
            chaves[0] = chaves[1]  # "ponte ligar" com a chave nova, com a ponte rodando
            return
        raise KeyboardInterrupt

    monkeypatch.setattr(ponte, "ciclo", volta)
    monkeypatch.setattr(ponte.time, "sleep", lambda _s: None)
    with pytest.raises(KeyboardInterrupt):
        ponte.rodar(abrir_navegador=False, log=lambda _m: None)
    assert usadas == [SEGREDO, "novo" * 16], "a chave trocada vale na volta seguinte"
    import os

    assert pids[0] == [str(os.getpid()), str(os.getppid())]
    assert not ponte.arquivo_pid().exists(), "ao parar, a ponte apaga a anotação"


def test_parar_fecha_a_ponte_que_esta_rodando(monkeypatch):
    logs: list = []
    # Nenhuma rodando: não mexe em nada, nem numa anotação velha.
    ponte.arquivo_pid().write_text("4242 4243\n", encoding="ascii")
    mortos: list = []
    monkeypatch.setattr(ponte, "_matar", lambda pid, pai: mortos.append((pid, pai)))
    assert ponte.parar(log=logs.append) is False and mortos == []
    # Uma rodando (segura a vez e anotou o processo): é fechada, e a vez fica livre.
    outra = ponte._travar(ponte.arquivo_trava())

    def matar(pid, pai):
        mortos.append((pid, pai))
        outra.close()

    monkeypatch.setattr(ponte, "_matar", matar)
    monkeypatch.setattr(ponte.time, "sleep", lambda _s: None)
    assert ponte.parar(log=logs.append) is True
    assert mortos == [(4242, 4243)] and logs[-1] == "A ponte antiga foi fechada."
    # A anotação aponta para quem está parando (ou a janela dele): não fecha a si mesmo.
    import os

    outra = ponte._travar(ponte.arquivo_trava())
    mortos.clear()
    ponte.arquivo_pid().write_text(f"4242 {os.getppid()}\n", encoding="ascii")
    ponte.parar(log=logs.append)
    assert mortos == [(4242, 0)]
    outra = ponte._travar(ponte.arquivo_trava())
    mortos.clear()
    ponte.arquivo_pid().write_text(f"{os.getpid()} 1\n", encoding="ascii")
    assert ponte.parar(log=logs.append) is True and mortos == []
    # Sem anotação: diz para fechar a janela.
    ponte.arquivo_pid().unlink()
    assert ponte.parar(log=logs.append) is True
    assert "feche a janela dela" in logs[-1]
    outra.close()
    r = CliRunner().invoke(cli, ["ponte", "parar"])
    assert r.exit_code == 0 and "Nenhuma ponte rodando." in r.output
