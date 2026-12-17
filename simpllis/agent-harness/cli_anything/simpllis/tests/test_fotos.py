"""Fotos das OS: Preço Certo → Simpllis (no network, no browser)."""

from __future__ import annotations

import json

import httpx
import pytest

from cli_anything.simpllis.core import fotos, ponte
from cli_anything.simpllis.tests.test_core import _client, _simpllis
from cli_anything.simpllis.tests.test_ponte import SEGREDO, URL, _cenario

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 5000 + b"\xff\xd9"
ID1 = "11111111-2222-4333-8444-555555555555"
ID2 = "22222222-2222-4333-8444-555555555555"
ID3 = "33333333-2222-4333-8444-555555555555"
LINK = "https://loja.supabase.co/storage/v1/object/sign/assistencia/os/29093/"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPLLIS_HOME", str(tmp_path / "home"))
    yield


class PrecoCerto:
    """Mock of Preço Certo (photos route) and of the Storage links."""

    def __init__(self, lote, status_get=200, status_post=200):
        self.lote, self.status_get, self.status_post = lote, status_get, status_post
        self.resultados: list = []
        self.downloads: list = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if str(req.url).startswith(LINK):
            self.downloads.append(str(req.url))
            if "quebrada" in str(req.url):
                return httpx.Response(200, content=b"<html>")
            return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        assert str(req.url) == URL + "/fotos"
        assert req.headers["authorization"] == "Bearer " + SEGREDO
        if req.method == "GET":
            return httpx.Response(self.status_get, json=self.lote)
        if self.status_post == 200:
            self.resultados.extend(json.loads(req.content)["resultados"])
        return httpx.Response(self.status_post, json={"ok": True})


def _foto(fid, movimento="30029093", numero="29093", url=None):
    return {"id": fid, "numero": numero, "movimento": movimento, "url": url or LINK + fid + ".jpg?token=t",
            "bytes": len(JPEG)}


def _simpllis_fotos(subidas: list, respostas=None, removidas=None):
    """Mock of the two Simpllis photo calls, as the "Imagens da venda" window does them."""
    respostas = list(respostas or [])

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == fotos.INSERE_PATH:
            ctype = req.headers["content-type"]
            assert ctype.startswith("multipart/form-data"), ctype
            corpo = req.content
            assert b'name="id_movimento"' in corpo and b'name="file"; filename="os-' in corpo
            assert JPEG in corpo
            movimento = corpo.split(b'name="id_movimento"\r\n\r\n')[1].split(b"\r\n")[0].decode()
            subidas.append(movimento)
            if respostas:
                return respostas.pop(0)
            return httpx.Response(200, json={"foto": f"f{len(subidas)}.jpg", "tamanho": len(JPEG)})
        if req.url.path == fotos.REMOVE_PATH:
            assert req.headers["content-type"].startswith("application/x-www-form-urlencoded")
            (removidas if removidas is not None else []).append(req.content.decode())
            return httpx.Response(200, json={"ok": True})
        raise AssertionError(req.url.path)

    return handler


def test_poe_no_simpllis_e_conta_ao_preco_certo():
    pc = PrecoCerto({"enviar": [_foto(ID1), _foto(ID2, movimento="30029100", numero="29100")], "remover": []})
    subidas: list = []
    diario: dict = {}
    conta = fotos.ciclo(URL, SEGREDO, _client(_simpllis_fotos(subidas)), diario, transport=httpx.MockTransport(pc),
                        download=httpx.MockTransport(pc))
    assert conta == {"enviadas": 2, "sem_espaco": 0, "erros": 0, "removidas": 0}
    assert subidas == ["30029093", "30029100"]
    assert sorted(pc.resultados, key=lambda r: r["id"]) == [
        {"id": ID1, "resultado": "enviada", "movimento": "30029093", "foto": "f1.jpg"},
        {"id": ID2, "resultado": "enviada", "movimento": "30029100", "foto": "f2.jpg"},
    ]
    assert diario == {} and fotos.carregar_diario() == {}, "o Preço Certo soube: o diário esvazia"


def test_resposta_perdida_nao_sobe_a_foto_duas_vezes():
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []}, status_post=503)
    subidas: list = []
    diario = fotos.carregar_diario()
    with pytest.raises(Exception):
        fotos.ciclo(URL, SEGREDO, _client(_simpllis_fotos(subidas)), diario, transport=httpx.MockTransport(pc),
                    download=httpx.MockTransport(pc))
    assert fotos.carregar_diario() == {ID1: {"movimento": "30029093", "foto": "f1.jpg"}}
    # No minuto seguinte o Preço Certo ainda pede a mesma foto: a ponte só conta de novo.
    pc.status_post = 200
    diario = fotos.carregar_diario()
    conta = fotos.ciclo(URL, SEGREDO, _client(_simpllis_fotos(subidas)), diario, transport=httpx.MockTransport(pc),
                        download=httpx.MockTransport(pc))
    assert subidas == ["30029093"], "subiu uma vez só"
    assert conta["enviadas"] == 0
    assert pc.resultados == [{"id": ID1, "resultado": "enviada", "movimento": "30029093", "foto": "f1.jpg"}]
    assert fotos.carregar_diario() == {}


def test_foto_apagada_no_meio_volta_para_ser_tirada():
    # A foto subiu, a resposta se perdeu e, enquanto isso, foi apagada no Preço Certo (não vem mais).
    fotos.salvar_diario({ID3: {"movimento": "30029093", "foto": "f9.jpg"}})
    pc = PrecoCerto({"enviar": [], "remover": []})
    fotos.ciclo(URL, SEGREDO, _client(_simpllis_fotos([])), fotos.carregar_diario(),
                transport=httpx.MockTransport(pc))
    assert pc.resultados == [{"id": ID3, "resultado": "enviada", "movimento": "30029093", "foto": "f9.jpg"}]


def test_sem_espaco_erro_e_remocao():
    cheio = httpx.Response(422, json={"motivo": "limite_tamanho", "usado_bytes": 10485000})
    quebrado = httpx.Response(500, text="erro")
    pc = PrecoCerto({
        "enviar": [_foto(ID1), _foto(ID2), _foto(ID3, url=LINK + "quebrada.jpg")],
        "remover": [{"id": "44444444-2222-4333-8444-555555555555", "movimento": "30029093", "foto": "f1.jpg"}],
    })
    subidas: list = []
    removidas: list = []
    conta = fotos.ciclo(URL, SEGREDO, _client(_simpllis_fotos(subidas, [cheio, quebrado], removidas)), {},
                        transport=httpx.MockTransport(pc), download=httpx.MockTransport(pc))
    assert conta == {"enviadas": 0, "sem_espaco": 1, "erros": 2, "removidas": 1}
    por_id = {r["id"]: r for r in pc.resultados}
    assert por_id[ID1] == {"id": ID1, "resultado": "sem_espaco"}
    assert por_id[ID2] == {"id": ID2, "resultado": "erro", "erro": "Simpllis respondeu 500"}
    assert por_id[ID3]["resultado"] == "erro" and "não é uma foto" in por_id[ID3]["erro"]
    assert subidas == ["30029093", "30029093"], "o que não é foto nem vai ao Simpllis"
    assert removidas == ["id_movimento=30029093&foto=f1.jpg"]
    assert por_id["44444444-2222-4333-8444-555555555555"]["resultado"] == "removida"


def test_link_fora_do_preco_certo_e_movimento_estranho_sao_ignorados():
    pc = PrecoCerto({"enviar": [_foto(ID1, url="http://outro.site/x.jpg"), _foto(ID2, movimento="../1")],
                     "remover": []})
    subidas: list = []
    fotos.ciclo(URL, SEGREDO, _client(_simpllis_fotos(subidas)), {}, transport=httpx.MockTransport(pc),
                download=httpx.MockTransport(pc))
    assert subidas == [] and pc.downloads == []
    assert [r["resultado"] for r in pc.resultados] == ["erro"]


def test_preco_certo_sem_fotos_nao_atrapalha():
    pc = PrecoCerto({}, status_get=404)
    assert fotos.ciclo(URL, SEGREDO, _client(_simpllis_fotos([])), {}, transport=httpx.MockTransport(pc)) == {
        "enviadas": 0, "sem_espaco": 0, "erros": 0, "removidas": 0}


def test_nome_da_foto_nas_respostas_do_simpllis():
    assert fotos._nome_da_foto({"foto": "a.jpg", "tamanho": 1}) == "a.jpg"
    assert fotos._nome_da_foto([{"foto": "b.jpg"}]) == "b.jpg"
    assert fotos._nome_da_foto({"retorno": {"foto": "c.jpg"}}) == "c.jpg"
    with pytest.raises(Exception):
        fotos._nome_da_foto({"ok": True})


def test_ciclo_da_ponte_leva_as_fotos_depois_da_leitura():
    pages, detalhes = _cenario()
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []})
    leituras: list = []
    subidas: list = []
    lendo = _simpllis(pages, detalhes)
    pondo = _simpllis_fotos(subidas)

    def simpllis(req):
        return pondo(req) if "Foto" in req.url.path else lendo(req)

    def preco_certo(req):
        if req.url.path.endswith("/api/assistencia/ponte"):
            leituras.append(json.loads(req.content))
            return httpx.Response(200, json={"ok": True})
        if req.url.path.endswith("/comentarios"):
            return httpx.Response(404, json={"error": "x"})
        return pc(req)

    logs: list = []
    estado = ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=logs.append,
                         client_factory=lambda: _client(simpllis), transport=httpx.MockTransport(preco_certo))
    assert estado == "ok"
    assert len(leituras) == 1 and subidas == ["30029093"]
    assert pc.resultados[0]["resultado"] == "enviada"
    assert "1 foto(s) postas no Simpllis" in logs[-1]


def test_falha_nas_fotos_nao_estraga_a_leitura():
    pages, detalhes = _cenario()

    def preco_certo(req):
        if req.url.path.endswith("/fotos"):
            return httpx.Response(503, json={"error": "x"})
        return httpx.Response(200, json={"ok": True})

    logs: list = []
    assert ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=logs.append,
                       client_factory=lambda: _client(_simpllis(pages, detalhes)),
                       transport=httpx.MockTransport(preco_certo)) == "ok"
    assert "Fotos: não consegui falar com o Preço Certo" in logs[-1]
