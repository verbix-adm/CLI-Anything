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
    assert "4321" not in json.dumps(leitura), "a senha do aparelho da OS paga não sai"
    assert "dispositivo" not in paga and "dispositivo" not in aberta, "sem dados do aparelho, nada vai"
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


# ── login do Simpllis: validade, pedido da Bancada e janela ──────────────
def _jwt(iat, exp, empresa=2313):
    def parte(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{parte({'alg': 'HS256'})}.{parte({'iat': iat, 'exp': exp, 'id_empresa': empresa})}.assinatura"


def _sessao_com_token(iat=1797455403, exp=1797541803, empresa=2313):
    return {"cookies": [{"name": "auth_bearer_token", "value": _jwt(iat, exp, empresa), "domain": "simpllis.app"},
                        {"name": "_bsid", "value": "x", "domain": "simpllis.app"}],
            "headers": {}}


def _sessao_novo(atras_s=60, empresa=2313):
    import time

    agora = int(time.time())
    return _sessao_com_token(iat=agora - atras_s, exp=agora - atras_s + 86400, empresa=empresa)


def test_validade_do_login_vem_do_token():
    from cli_anything.simpllis.utils import session as sessao

    assert sessao.validade(_sessao_com_token()) == ("2026-12-16T21:10:03+00:00", "2026-12-17T21:10:03+00:00")
    assert sessao.validade(None) == (None, None)
    assert sessao.validade({"cookies": [{"name": "sid", "value": "1"}]}) == (None, None), "colou o cookie"
    assert sessao.validade({"cookies": [{"name": "auth_bearer_token", "value": "não.é.jwt"}]}) == (None, None)
    assert sessao.validade(_sessao_com_token(iat=10, exp=5)) == (None, None)
    assert sessao.validade(_sessao_com_token(iat="x", exp=1797541803)) == (None, "2026-12-17T21:10:03+00:00")


def test_leitura_diz_ate_quando_vale_o_login_e_atende_o_pedido_da_bancada():
    pages, detalhes = _cenario()
    recebidos: list = []
    respostas = [{"ok": True, "os": 2}, {"ok": True, "os": 0, "entrar": "2026-12-18T12:00:00.000Z"}]

    def handler(req):
        if req.url.path.endswith("/fotos") or req.url.path.endswith("/comentarios"):
            return httpx.Response(404, json={"error": "x"})
        recebidos.append(json.loads(req.content))
        return httpx.Response(200, json=respostas.pop(0))

    pedidos: list = []
    logs: list = []

    def volta():
        return ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=logs.append,
                           client_factory=lambda: _client(_simpllis(pages, detalhes), sess=_sessao_com_token()),
                           pedir_login=lambda p: pedidos.append(p) or True,
                           transport=httpx.MockTransport(handler))

    assert volta() == "ok"
    assert recebidos[0]["loginDesde"] == "2026-12-16T21:10:03+00:00"
    assert recebidos[0]["loginVence"] == "2026-12-17T21:10:03+00:00"
    assert pedidos == []
    assert volta() == "ok"
    assert pedidos == ["2026-12-18T12:00:00.000Z"]
    assert "Pediram o login do Simpllis na Bancada" in logs[-1]
    # Sem o token (cookie colado à mão, outro login): vai sem a validade.
    respostas.append({"ok": True})
    ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=logs.append,
                client_factory=lambda: _client(_simpllis(pages, detalhes)), transport=httpx.MockTransport(handler))
    assert recebidos[-1]["loginDesde"] is None and recebidos[-1]["loginVence"] is None


def test_janela_de_login_abre_uma_vez_por_pedido_e_guarda_o_login_entre_as_voltas():
    import threading

    from cli_anything.simpllis.utils import session as sessao

    liberar = threading.Event()
    chamadas: list = []
    novo = _sessao_novo()

    def abrir(**kw):
        chamadas.append(kw)
        if kw.get("renovar"):
            liberar.wait(5)
        return novo

    logs: list = []
    janela = ponte.JanelaDeLogin(abrir, log=logs.append)
    assert janela.pedir("p1") is True
    assert janela.pedir("p1") is False and janela.pedir("p2") is False, "uma janela por vez"
    assert janela.aplicar() is False and sessao.load() is None, "não grava no meio do login"
    liberar.set()
    janela._janela.join(5)
    assert chamadas == [{"renovar": True, "salvar": False, "timeout_ms": 600000}], "a janela do toque vive 10 min"
    assert janela.acordar.is_set(), "o login feito acorda a ponte para ler logo"
    assert janela.aplicar() is True
    assert sessao.validade(sessao.load()) == sessao.validade(novo)
    assert "renovado" in logs[-1]
    assert janela.pedir("p1") is False, "o mesmo toque não abre de novo"
    assert janela.pedir("p2") is False, "o toque feito com a janela aberta foi atendido por ela"
    # Fechou a janela sem entrar: segue com o login de antes, e um toque novo abre de novo.
    janela._abrir = lambda **kw: (_ for _ in ()).throw(RuntimeError("Target closed"))
    assert janela.pedir("p4") is True
    janela._janela.join(5)
    assert janela.aplicar() is False and "fechou sem login" in logs[-1]
    # O mesmo toque, que o Preço Certo manda de novo depois da janela que fechou: não reabre.
    assert janela.pedir("p4") is False
    # Sem login novo e válido (sem token, mais velho que o gravado, ou em outra empresa): fica o de antes.
    ruins = ({"cookies": [], "headers": {}}, _sessao_novo(atras_s=3600), _sessao_novo(atras_s=1, empresa=99))
    for n, ruim in enumerate(ruins):
        janela._abrir = lambda ruim=ruim, **kw: ruim
        assert janela.pedir(f"r{n}") is True
        janela._janela.join(5)
        assert janela.aplicar() is False and "sigo com o login de antes" in logs[-1]
    assert "a ponte lê a empresa 2313" in logs[-1]
    assert sessao.validade(sessao.load()) == sessao.validade(novo)


def test_login_vencido_da_janela_nao_vale_nem_sem_login_gravado():
    from cli_anything.simpllis.utils import session as sessao

    assert sessao.load() is None
    assert ponte._problema_do_login(_sessao_novo(atras_s=90000)) is not None
    assert ponte._problema_do_login(_sessao_novo(atras_s=1)) is None


def test_janela_do_toque_que_passa_de_10_minutos_avisa_e_libera_o_proximo_toque(monkeypatch):
    logs: list = []
    janela = ponte.JanelaDeLogin(lambda **kw: (_ for _ in ()).throw(TimeoutError("timeout")), log=logs.append)
    monkeypatch.setattr(ponte, "JANELA_DO_TOQUE_S", 0.0)
    assert janela.pedir("t1") is True
    janela._janela.join(5)
    assert "ficou 10 minutos sem login" in logs[-1]
    assert janela.pedir("t2") is True
    # Fechou antes do tempo (ou a página não abriu): não diz que foram 10 minutos.
    monkeypatch.setattr(ponte, "JANELA_DO_TOQUE_S", 600.0)
    janela._janela.join(5)
    assert janela.pedir("t3") is True
    janela._janela.join(5)
    assert "fechou sem login" in logs[-1]


def test_login_em_outra_empresa_nunca_vale_nem_sem_login_gravado(monkeypatch):
    from cli_anything.simpllis.utils import session as sessao

    assert sessao.load() is None
    assert "a ponte lê a empresa 2313" in ponte._problema_do_login(_sessao_novo(atras_s=1, empresa=99))
    monkeypatch.setenv("SIMPLLIS_EMPRESA", "99")
    assert ponte._problema_do_login(_sessao_novo(atras_s=1, empresa=99)) is None


def test_login_recusado_na_janela_nao_diz_login_feito():
    logs: list = []
    sem_sessao = lambda: SimpllisClient(base_url="https://simpllis.app", sess={}, auto_login=False,  # noqa: E731
                                        transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=logs.append, client_factory=sem_sessao,
                       entrar=lambda: False, transport=_preco_certo([])) == "login"
    assert not any("Login feito" in m for m in logs)


def test_login_guardado_de_outra_empresa_conta_como_sem_login():
    recebidos: list = []
    entradas: list = []
    outra = lambda: SimpllisClient(base_url="https://simpllis.app", sess=_sessao_novo(empresa=99),  # noqa: E731
                                   auto_login=False, transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=lambda m: None, client_factory=outra,
                       entrar=lambda: entradas.append(1), transport=_preco_certo(recebidos)) == "login"
    assert entradas == [1] and [c["situacao"] for _, _, c in recebidos] == ["login"]


def test_ponte_entrar_so_guarda_login_da_empresa_da_loja(monkeypatch):
    from cli_anything.simpllis.utils import browser_backend
    from cli_anything.simpllis.utils import session as sessao

    chamadas: list = []
    snap = {"valor": _sessao_novo(atras_s=1, empresa=99)}
    monkeypatch.setattr(browser_backend, "entrar_manual", lambda **kw: chamadas.append(kw) or snap["valor"])
    r = CliRunner().invoke(cli, ["ponte", "entrar"])
    assert r.exit_code != 0 and "a ponte lê a empresa 2313" in r.output
    assert sessao.load() is None
    assert chamadas == [{"renovar": True, "salvar": False}], "sempre a tela de login"
    snap["valor"] = _sessao_novo(atras_s=1)
    r = CliRunner().invoke(cli, ["ponte", "entrar"])
    assert r.exit_code == 0 and "Login guardado" in r.output
    assert sessao.validade(sessao.load()) == sessao.validade(snap["valor"])


def test_janela_que_cai_ao_fechar_guarda_o_login_ja_lido(monkeypatch):
    from cli_anything.simpllis.utils import browser_backend

    token = _sessao_novo(atras_s=1)["cookies"]

    class Pagina:
        url = "https://simpllis.app/app"

        def bring_to_front(self): pass
        def goto(self, *a, **kw): pass
        def wait_for_url(self, *a, **kw): pass
        def wait_for_load_state(self, *a, **kw): raise RuntimeError("Target closed")

    class Contexto:
        pages = [Pagina()]

        def clear_cookies(self, **kw): pass
        def on(self, *a): pass
        def cookies(self): return token
        def storage_state(self, **kw): raise RuntimeError("Target closed")
        def close(self): raise RuntimeError("Target page, context or browser has been closed")

    class Playwright:
        chromium = type("C", (), {"launch_persistent_context": lambda self, *a, **kw: Contexto()})()

        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(browser_backend, "_import_playwright", lambda: Playwright)
    monkeypatch.setattr(browser_backend, "credenciais_para_preencher", lambda: (None, None))
    snap = browser_backend.entrar_manual(base_url="https://simpllis.app", renovar=True, salvar=True)
    assert snap["cookies"] == token, "o navegador caiu depois do login: o login lido fica"


def test_simpllis_pede_login_com_o_preco_certo_fora_e_a_janela_abre_mesmo_assim():
    entradas: list = []
    sem_sessao = lambda: SimpllisClient(base_url="https://simpllis.app", sess={}, auto_login=False,  # noqa: E731
                                        transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=lambda m: None, client_factory=sem_sessao,
                       entrar=lambda: entradas.append(1), transport=_preco_certo([], 503)) == "login"
    assert entradas == [1]


def test_session_json_ilegivel_vira_sem_login_e_a_janela_abre():
    from cli_anything.simpllis.utils import config
    from cli_anything.simpllis.utils import session as sessao

    config.session_file().write_bytes(b'{"cookies": "\xc3')
    assert sessao.load() is None
    recebidos: list = []
    entradas: list = []
    # O cliente lê o session.json ilegível como "sem login" (nada sai para a internet: transporte falso).
    sem_rede = lambda: SimpllisClient(base_url="https://simpllis.app", auto_login=False,  # noqa: E731
                                      transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=lambda m: None, entrar=lambda: entradas.append(1),
                       client_factory=sem_rede, transport=_preco_certo(recebidos)) == "login"
    assert entradas == [1] and [c["situacao"] for _, _, c in recebidos] == ["login"]


def test_janela_de_login_nao_abre_de_novo_com_o_login_novo_esperando(monkeypatch):
    from cli_anything.simpllis.utils import session as sessao

    novo = _sessao_novo(atras_s=1)
    janela = ponte.JanelaDeLogin(lambda **kw: novo, log=lambda m: None)
    assert janela.pedir("p1") is True
    janela._janela.join(5)
    # A leitura que saiu antes de gravar ainda é do login de antes e traz outro toque: já atendido.
    assert janela.pedir("p2") is False
    # Gravar falhou (arquivo preso no Windows): o login novo fica para a volta seguinte.
    original = sessao.save
    monkeypatch.setattr(sessao, "save", lambda snap: (_ for _ in ()).throw(PermissionError("preso")))
    with pytest.raises(PermissionError):
        janela.aplicar()
    monkeypatch.setattr(sessao, "save", original)
    assert janela.aplicar() is True
    assert sessao.validade(sessao.load()) == sessao.validade(novo)


def test_toque_durante_a_janela_conta_como_atendido_so_se_o_login_der_certo():
    import threading

    liberar = threading.Event()
    abertas: list = []
    resultado: dict = {"snap": _sessao_novo(atras_s=1)}

    def abrir(**kw):
        abertas.append(kw)
        liberar.wait(5)
        if resultado["snap"] is None:
            raise RuntimeError("Target closed")
        return resultado["snap"]

    janela = ponte.JanelaDeLogin(abrir, log=lambda m: None)
    assert janela.pedir("x") is True
    assert janela.pedir("y") is False, "uma janela por vez"
    liberar.set()
    janela._janela.join(5)
    # Login feito; outro toque chega antes de gravar (a leitura ainda era do login de antes).
    assert janela.pedir("z") is False
    assert janela.aplicar() is True
    # O Preço Certo ainda manda esses toques até receber a leitura com o login novo: já atendidos.
    assert janela.pedir("y") is False and janela.pedir("z") is False
    assert len(abertas) == 1, "nenhuma segunda janela depois do login"
    # A janela fechou sem login: o toque feito com ela aberta abre outra.
    liberar.clear()
    resultado["snap"] = None
    assert janela.pedir("a") is True
    assert janela.pedir("b") is False
    liberar.set()
    janela._janela.join(5)
    assert janela.aplicar() is False
    liberar.clear()
    assert janela.pedir("b") is True
    liberar.set()
    janela._janela.join(5)
    assert len(abertas) == 3


def test_login_json_estragado_nao_impede_a_janela(monkeypatch):
    from cli_anything.simpllis.utils import browser_backend, config

    config.login_file().write_bytes(b'{"email": "loja@x.com", "senha": "\xc3')
    assert browser_backend.credenciais_para_preencher() == (None, None)
    monkeypatch.setattr(browser_backend.config, "credentials", lambda: (None, None))
    from cli_anything.simpllis.utils import session as sessao

    monkeypatch.setattr(sessao, "carregar_login", lambda: (_ for _ in ()).throw(PermissionError("x")))
    assert browser_backend.credenciais_para_preencher() == (None, None)


def test_login_vencido_espera_a_janela_aberta_ou_abre_uma(monkeypatch):
    import threading
    import time as _time
    import types

    from cli_anything.simpllis.utils import session as sessao

    liberar = threading.Event()
    chamadas: list = []
    novo = _sessao_novo()

    def abrir(**kw):
        chamadas.append(kw)
        if kw.get("renovar"):
            liberar.wait(5)
        return novo

    logs: list = []
    janela = ponte.JanelaDeLogin(abrir, log=logs.append)
    janela.pedir("p1")
    threading.Timer(0.05, liberar.set).start()
    janela.esperar()  # o login venceu com a janela do pedido aberta: espera ela, não abre outra
    assert len(chamadas) == 1
    assert sessao.validade(sessao.load()) == sessao.validade(novo)
    # Nada aberto nem pronto: abre uma, que tira o login morto do navegador e não grava sozinha.
    mais_novo = _sessao_novo(atras_s=1)
    janela._abrir = lambda **kw: chamadas.append(kw) or mais_novo
    janela.esperar()
    assert chamadas[-1] == {"renovar": True, "salvar": False}
    assert sessao.validade(sessao.load()) == sessao.validade(mais_novo)
    # Login em outra empresa: não grava, e a próxima volta abre outra janela.
    janela._abrir = lambda **kw: _sessao_novo(atras_s=0, empresa=99)
    assert janela.esperar() is False
    assert sessao.validade(sessao.load()) == sessao.validade(mais_novo)
    assert "a ponte lê a empresa 2313" in logs[-1]
    # A janela voltou com o mesmo token (o navegador não saiu do login morto): não é login novo.
    janela._abrir = lambda **kw: mais_novo
    assert janela.esperar() is False
    # A janela saiu da tela de login sem login (sem o token): não grava.
    janela._abrir = lambda **kw: {"cookies": [{"name": "_bsid", "value": "y"}], "headers": {}}
    assert janela.esperar() is False
    assert sessao.load()["cookies"] == mais_novo["cookies"]
    # O login de antes já morreu: vale o login novo da loja mesmo com o relógio do computador
    # adiantado um dia (o token parece vencido para ele).
    qualquer = _sessao_novo(atras_s=-5)
    adiantado = types.SimpleNamespace(time=lambda: _time.time() + 90000, monotonic=_time.monotonic,
                                      sleep=_time.sleep)
    monkeypatch.setattr(ponte, "time", adiantado)
    janela._abrir = lambda **kw: qualquer
    assert janela.esperar() is True
    assert sessao.load()["cookies"] == qualquer["cookies"]


def test_login_vencido_guarda_o_login_feito_se_gravar_falhar(monkeypatch):
    from cli_anything.simpllis.utils import session as sessao

    novo = _sessao_novo(atras_s=1)
    janela = ponte.JanelaDeLogin(lambda **kw: novo, log=lambda m: None)
    original = sessao.save
    monkeypatch.setattr(sessao, "save", lambda snap: (_ for _ in ()).throw(PermissionError("preso")))
    with pytest.raises(PermissionError):
        janela.esperar()
    monkeypatch.setattr(sessao, "save", original)
    assert janela.aplicar() is True, "o login feito espera a volta seguinte, sem nova janela"
    assert sessao.validade(sessao.load()) == sessao.validade(novo)


def test_rodar_liga_a_janela_de_login(monkeypatch):
    from cli_anything.simpllis.utils import browser_backend

    monkeypatch.setattr(ponte, "carregar_chave", lambda: ponte.Chave(URL, SEGREDO))
    vistos: list = []

    def volta(_chave, _cache, **kw):
        vistos.append(kw)
        raise KeyboardInterrupt

    monkeypatch.setattr(ponte, "ciclo", volta)
    monkeypatch.setattr(browser_backend, "entrar_manual", lambda **kw: {})
    with pytest.raises(KeyboardInterrupt):
        ponte.rodar(log=lambda _m: None)
    assert vistos[0]["entrar"].__name__ == "esperar" and vistos[0]["pedir_login"].__name__ == "pedir"
    with pytest.raises(KeyboardInterrupt):
        ponte.rodar(uma_vez=True, log=lambda _m: None)
    assert vistos[1]["pedir_login"] is None, "rodando uma vez só, não deixa janela para trás"
    with pytest.raises(KeyboardInterrupt):
        ponte.rodar(abrir_navegador=False, log=lambda _m: None)
    assert vistos[2]["entrar"] is None and vistos[2]["pedir_login"] is None


def test_janela_de_login_lembra_o_email_e_a_senha_digitados(monkeypatch):
    import os

    from cli_anything.simpllis.utils import browser_backend, config
    from cli_anything.simpllis.utils import session as sessao

    assert browser_backend.credenciais_do_login(
        json.dumps({"email": " loja@x.com ", "password": "s3nha", "_tk": "captcha"})) == ("loja@x.com", "s3nha")
    assert browser_backend.credenciais_do_login("email=loja%40x.com&password=a%26b") == ("loja@x.com", "a&b")
    assert browser_backend.credenciais_do_login(json.dumps({"email": "loja@x.com"})) == (None, None)
    assert browser_backend.credenciais_do_login(None) == (None, None)
    assert browser_backend.credenciais_do_login("[1, 2]") == (None, None)
    assert browser_backend.credenciais_para_preencher() == (None, None)
    sessao.salvar_login("loja@x.com", "s3nha")
    assert browser_backend.credenciais_para_preencher() == ("loja@x.com", "s3nha")
    if os.name != "nt":
        assert os.stat(config.login_file()).st_mode & 0o077 == 0, "só o dono do computador lê"
    monkeypatch.setenv("SIMPLLIS_EMAIL", "env@x.com")
    monkeypatch.setenv("SIMPLLIS_PASSWORD", "envsenha")
    assert browser_backend.credenciais_para_preencher() == ("env@x.com", "envsenha"), "o ambiente vale antes"


def test_lembrar_o_login_nunca_atrapalha_o_login_feito(monkeypatch):
    from cli_anything.simpllis.utils import browser_backend, config
    from cli_anything.simpllis.utils import session as sessao

    assert browser_backend.lembrar_login({}) is False
    monkeypatch.setattr(sessao, "salvar_login", lambda *a: (_ for _ in ()).throw(OSError("disco cheio")))
    assert browser_backend.lembrar_login({"email": "loja@x.com", "senha": "s"}) is False
    # session.json estragado: o login novo da janela vale.
    config.session_file().write_bytes(b'{"cookies": "\xc3')
    assert ponte._problema_do_login(_sessao_novo(atras_s=1)) is None


def test_no_windows_a_janela_usa_o_chrome_da_loja_e_ja_deixa_a_localizacao(monkeypatch, tmp_path):
    import sys

    from cli_anything.simpllis.utils import browser_backend

    monkeypatch.delenv("SIMPLLIS_CHROMIUM_PATH", raising=False)
    monkeypatch.delenv("SIMPLLIS_BROWSER_CHANNEL", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    for var in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        monkeypatch.setenv(var, str(tmp_path / var))
    assert browser_backend._canal_padrao() == "msedge", "sem o Chrome, o Edge do Windows"
    chrome = tmp_path / "PROGRAMFILES" / "Google" / "Chrome" / "Application" / "chrome.exe"
    chrome.parent.mkdir(parents=True)
    chrome.write_bytes(b"")
    assert browser_backend._canal_padrao() == "chrome", "com o Chrome instalado, ele"

    abertos: list = []
    permitido: list = []

    class Pagina:
        url = "https://simpllis.app/app/vendas/nova-venda"

        def bring_to_front(self): pass
        def goto(self, *a, **kw): pass
        def wait_for_url(self, *a, **kw): pass
        def wait_for_load_state(self, *a, **kw): pass

    class Contexto:
        pages = [Pagina()]

        def grant_permissions(self, permissoes, origin=None): permitido.append((permissoes, origin))
        def clear_cookies(self, **kw): pass
        def on(self, *a): pass
        def cookies(self): return _sessao_novo(atras_s=1)["cookies"]
        def close(self): pass

    class Playwright:
        chromium = type("C", (), {
            "launch_persistent_context": lambda self, perfil, **kw: abertos.append((perfil, kw)) or Contexto()})()

        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(browser_backend, "_import_playwright", lambda: Playwright)
    monkeypatch.setattr(browser_backend, "credenciais_para_preencher", lambda: (None, None))
    browser_backend.entrar_manual(base_url="https://simpllis.app", renovar=True, salvar=False)
    perfil, kw = abertos[0]
    assert kw["channel"] == "chrome" and perfil.endswith("navegador-chrome")
    assert permitido == [(["geolocation"], "https://simpllis.app")], "só o Simpllis"


def _devs(*itens):
    """Customer devices as /v1/pessoa/buscarItensPessoa returns them (newest = biggest id)."""
    return {"itens": json.dumps({"1114": {
        "nome_tipo": "dispositivo",
        "atributos": {"1": "Nome modelo", "2": "Cor", "3": "IMEI/SN", "5": "Avarias", "8": "senha"},
        "itens": {str(i): {**d, "ativo": 1} for i, d in itens}}})}


def test_os_aberta_leva_os_dados_do_aparelho_com_a_senha_para_o_i_da_bancada():
    # Pedido do dono, 22/12/2026: o “i” da Bancada mostra os dados do dispositivo, a senha inclusive.
    hoje = date.today().isoformat()
    pages = {"": ([
        _mov_p(29200, status=0, valor="500.00"),
        _mov_p(29201, pessoa=8, status=0, valor="300.00"),  # sem aparelho na OS: o do cliente
        _mov_p(29202, pessoa=9, status=1, valor="200.00", venda=f"{hoje} 10:00:00"),
    ], None)}
    servico = [_it("troca de tela", 1, "500", "Serviço de assistência")]
    detalhes = {
        30029200: _detalhe_html(servico, aparelho={
            "id_pessoa_item": 77, "Nome modelo": "iPhone 13", "Cor": "azul", "IMEI/SN": "356789101112131",
            "Avarias": "tela trincada", "senha": " ab  cd ", "Obs": "   ", "Extra": {"x": 1}}),
        30029201: _detalhe_html(servico),
        30029202: _detalhe_html(servico, aparelho={"Nome modelo": "iPhone 11", "senha": "4321"}),
    }
    devices = {8: _devs((1, {"1": "iPhone 8", "8": "0000"}),
                        (5, {"1": "iPhone 14", "2": "preto", "5": "tampa riscada", "8": " 24  68 "})),
               9: _devs((1, {"1": "iPhone 11", "8": "4321"}))}
    cache: dict = {}
    client = _client(_simpllis(pages, detalhes, devices=devices))
    leitura = ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    por_numero = {o["numero"]: o for o in leitura["os"]}
    assert por_numero["29200"]["dispositivo"] == [
        {"nome": "Nome modelo", "valor": "iPhone 13"},
        {"nome": "Cor", "valor": "azul"},
        {"nome": "IMEI/SN", "valor": "356789101112131"},
        {"nome": "Avarias", "valor": "tela trincada"},
        {"nome": "senha", "valor": " ab  cd "},
    ], "na ordem do Simpllis, com os espaços da senha, sem chave técnica, vazio nem dado aninhado"
    assert por_numero["29200"]["aparelho"] == "iPhone 13 azul"
    # Sem aparelho na OS, o mesmo que dá o nome: o último dispositivo do cliente.
    assert por_numero["29201"]["aparelho"] == "iPhone 14 preto"
    assert por_numero["29201"]["dispositivo"] == [
        {"nome": "Nome modelo", "valor": "iPhone 14"},
        {"nome": "Cor", "valor": "preto"},
        {"nome": "Avarias", "valor": "tampa riscada"},
        {"nome": "senha", "valor": " 24  68 "},
    ], "a senha do aparelho do cliente também vai com os espaços"
    # Paga: não vai, e a senha não fica no arquivo do cache (nem o aparelho do cliente sem OS aberta).
    assert "dispositivo" not in por_numero["29202"]
    assert "4321" not in json.dumps(leitura) and "4321" not in json.dumps(cache)
    assert sorted(cache["dispositivos"]) == ["8"]


def test_cache_antigo_le_o_detalhe_de_novo_uma_vez_e_guarda_o_aparelho_sem_senha():
    pages = {"": ([_mov_p(29300, status=0, valor="500.00")], None)}
    detalhes = {30029300: _detalhe_html([_it("troca de tela", 1, "500", "Serviço de assistência")],
                                        aparelho={"Nome modelo": "iPhone 13", "senha": "1234"})}
    calls: list = []
    client = _client(_simpllis(pages, detalhes, calls=calls))
    cache: dict = {}
    ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    # O cache de uma ponte de antes: o detalhe sem “dispositivo” e o aparelho do cliente sem a senha.
    for item in cache["mov"].values():
        item["detalhe"].pop("dispositivo")
    cache["pessoa"] = {"7": [{"tipo": "dispositivo", "Nome modelo": "iPhone 8"}]}
    antes = calls.count("/v1/movimento/operacoesComMercadoriasDetalhe")
    leitura = ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert calls.count("/v1/movimento/operacoesComMercadoriasDetalhe") == antes + 1
    assert leitura["os"][0]["dispositivo"][-1] == {"nome": "senha", "valor": "1234"}
    assert cache["pessoa"] == {"7": [{"tipo": "dispositivo", "Nome modelo": "iPhone 8"}]}, "sem senha, fica"
    ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert calls.count("/v1/movimento/operacoesComMercadoriasDetalhe") == antes + 1, "depois, usa o cache"


def test_os_aberta_sem_aparelho_tira_nome_e_senha_do_mesmo_aparelho_do_cliente():
    # Revisão do PR #4: o nome guardado de antes (iPhone 8) não se junta ao IMEI e à senha do
    # aparelho novo do cliente (iPhone 14).
    pages = {"": ([_mov_p(29700, pessoa=8, status=0, valor="300.00")], None)}
    detalhes = {30029700: _detalhe_html([_it("troca de tela", 1, "300", "Serviço de assistência")])}
    devices = {8: _devs((1, {"1": "iPhone 8"}), (5, {"1": "iPhone 14", "2": "preto", "8": "2468"}))}
    client = _client(_simpllis(pages, detalhes, devices=devices))
    cache: dict = {"pessoa": {"8": [{"tipo": "dispositivo", "Nome modelo": "iPhone 8"}]}}
    os_ = ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))["os"][0]
    assert os_["aparelho"] == "iPhone 14 preto"
    assert os_["dispositivo"][0] == {"nome": "Nome modelo", "valor": "iPhone 14"}
    assert os_["dispositivo"][-1] == {"nome": "senha", "valor": "2468"}
    assert cache["pessoa"]["8"][0]["Nome modelo"] == "iPhone 14" and "2468" not in json.dumps(cache["pessoa"])


def test_os_paga_sem_aparelho_guarda_o_nome_sem_senha_e_nao_pergunta_de_novo():
    # Revisão do PR #4: a OS paga sem aparelho dá o nome pelo aparelho do cliente; ele fica no
    # cache, sem a senha, e o Simpllis não é consultado de novo a cada leitura.
    hoje = date.today().isoformat()
    pages = {"": ([_mov_p(29600, pessoa=9, status=1, valor="200.00", venda=f"{hoje} 10:00:00")], None)}
    detalhes = {30029600: _detalhe_html([_it("troca de tela", 1, "200", "Serviço de assistência")])}
    devices = {9: _devs((1, {"1": "iPhone 11", "8": "4321"}))}
    calls: list = []
    client = _client(_simpllis(pages, detalhes, devices=devices, calls=calls))
    cache: dict = {}
    leitura = ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert leitura["os"][0]["aparelho"] == "iPhone 11" and "dispositivo" not in leitura["os"][0]
    assert "4321" not in json.dumps(cache), "da OS paga, a senha nem entra na ponte"
    assert calls.count("/v1/pessoa/buscarItensPessoa") == 1
    ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert calls.count("/v1/pessoa/buscarItensPessoa") == 1, "a leitura seguinte usa o cache"
    ponte.salvar_cache(cache)
    novo = ponte.carregar_cache()
    assert novo["pessoa"]["9"][0]["Nome modelo"] == "iPhone 11"
    leitura = ponte.montar_leitura(client, cache=novo, hoje=date(2026, 12, 16))
    assert leitura["os"][0]["aparelho"] == "iPhone 11"
    assert calls.count("/v1/pessoa/buscarItensPessoa") == 1, "nem depois de reabrir a ponte"


def test_senha_sai_do_cache_quando_a_os_deixa_de_ser_aberta():
    # Revisão do PR #4: OS cancelada, excluída ou sem serviço não guarda a senha no cache.
    hoje = date.today().isoformat()
    servico = [_it("troca de tela", 1, "500", "Serviço de assistência")]
    capa = [_it("Capa", 0, "60", "ACESSORIOS")]
    aparelho = lambda senha: {"Nome modelo": "iPhone 13", "senha": senha}  # noqa: E731
    detalhes = {
        30029400: _detalhe_html(servico, aparelho=aparelho("1111")),
        30029401: _detalhe_html(capa, aparelho=aparelho("2222")),  # venda sem serviço: não é OS
        30029402: _detalhe_html(capa, aparelho=aparelho("3333")),  # orçamento sem serviço
    }
    pages = {"": ([
        _mov_p(29400, status=0, valor="500.00"),
        _mov_p(29401, status=1, valor="60.00", venda=f"{hoje} 10:00:00"),
        _mov_p(29402, status=0, valor="60.00"),
    ], None)}
    cache: dict = {}
    client = _client(_simpllis(pages, detalhes))
    leitura = ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert {o["numero"]: o.get("dispositivo") for o in leitura["os"]}["29400"][-1]["valor"] == "1111"
    texto = json.dumps(cache)
    assert "1111" in texto, "a OS aberta guarda a senha"
    assert "2222" not in texto and "3333" not in texto, "o que não é OS aberta não guarda"
    # A OS aberta foi excluída no Simpllis: a senha sai do cache na leitura seguinte.
    pages[""] = ([_mov_p(29400, status=0, valor="500.00", ativo=0)], None)
    ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert "1111" not in json.dumps(cache)


def test_arquivo_do_cache_nunca_guarda_senha():
    # Revisão do PR #4: a leitura que falha no meio ainda grava o cache; a senha fica só na memória.
    servico = [_it("troca de tela", 1, "500", "Serviço de assistência")]
    pages = {"": ([_mov_p(29500, status=0, valor="500.00"), _mov_p(29501, pessoa=8, status=0)], None)}
    detalhes = {
        30029500: _detalhe_html(servico, aparelho={"Nome modelo": "iPhone 13", "senha": "1111"}),
        30029501: _detalhe_html(servico),  # sem aparelho na OS: o do cliente, com a senha
    }
    devices = {8: _devs((1, {"1": "iPhone 14", "8": "2468"}))}
    calls: list = []
    client = _client(_simpllis(pages, detalhes, devices=devices, calls=calls))
    cache: dict = {}
    ponte.montar_leitura(client, cache=cache, hoje=date(2026, 12, 16))
    assert "1111" in json.dumps(cache) and "2468" in json.dumps(cache), "na memória, a senha fica"
    ponte.salvar_cache(cache)
    arquivo = ponte.arquivo_cache().read_text(encoding="utf-8")
    assert "1111" not in arquivo and "2468" not in arquivo
    assert "1111" in json.dumps(cache), "gravar o arquivo não mexe no que está na memória"
    # A ponte reaberta lê de novo o detalhe das OS abertas, uma vez, e volta a mandar a senha.
    novo = ponte.carregar_cache()
    antes = calls.count("/v1/movimento/operacoesComMercadoriasDetalhe")
    leitura = ponte.montar_leitura(client, cache=novo, hoje=date(2026, 12, 16))
    assert calls.count("/v1/movimento/operacoesComMercadoriasDetalhe") == antes + 1
    por_numero = {o["numero"]: o for o in leitura["os"]}
    assert por_numero["29500"]["dispositivo"][-1] == {"nome": "senha", "valor": "1111"}
    assert por_numero["29501"]["dispositivo"][-1] == {"nome": "senha", "valor": "2468"}
