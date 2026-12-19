"""Fotos das OS: Preço Certo → Simpllis (no network, no browser)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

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


def _simpllis_fotos(subidas: list, respostas=None, removidas=None, venda=None, lista_falha=None):
    """Mock of the Simpllis photo calls, as the "Imagens da venda" window does them.

    ``venda`` (movimento → photos) is what ``fotosMovimento`` lists; an upload adds to it. Each item
    of ``respostas`` answers one upload: an ``httpx.Response`` (the photo is not kept), ``"perdida"``
    (kept, then the answer times out), ``"perdida500"`` (kept, then HTTP 500), ``"lenta"`` (times
    out before Simpllis keeps it; the test puts it in the sale later) or ``"caiu"`` (the connection
    drops before Simpllis gets it). ``lista_falha`` (a list of booleans, one per listing)
    makes a listing fail.
    """
    respostas = list(respostas or [])
    venda = venda if venda is not None else {}
    lista_falha = lista_falha if lista_falha is not None else []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == fotos.FOTOS_PATH:
            assert req.method == "GET"
            if lista_falha and lista_falha.pop(0):
                raise httpx.ReadTimeout("sem resposta", request=req)
            mov = req.url.params["id_movimento"]
            return httpx.Response(200, json={"fotos": list(venda.get(mov, [])), "usado_bytes": 0,
                                             "limite_bytes": 10485760})
        if req.url.path == fotos.INSERE_PATH:
            ctype = req.headers["content-type"]
            assert ctype.startswith("multipart/form-data"), ctype
            corpo = req.content
            assert b'name="id_movimento"' in corpo and b'name="file"; filename="os-' in corpo
            assert JPEG in corpo
            movimento = corpo.split(b'name="id_movimento"\r\n\r\n')[1].split(b"\r\n")[0].decode()
            subidas.append(movimento)
            resposta = respostas.pop(0) if respostas else None
            if resposta == "caiu":
                raise httpx.ConnectError("caiu", request=req)
            if resposta == "lenta":
                raise httpx.ReadTimeout("sem resposta", request=req)
            if isinstance(resposta, httpx.Response):
                return resposta
            foto = {"foto": f"f{len(subidas)}.jpg", "tamanho": len(JPEG)}
            venda.setdefault(movimento, []).append(foto)
            if resposta == "perdida":
                raise httpx.ReadTimeout("sem resposta", request=req)
            if resposta == "perdida500":
                return httpx.Response(500, text="erro")
            return httpx.Response(200, json=foto)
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


def _rodar(pc, simpllis, diario=None, **kw):
    return fotos.ciclo(URL, SEGREDO, _client(simpllis), fotos.carregar_diario() if diario is None else diario,
                       transport=httpx.MockTransport(pc), download=httpx.MockTransport(pc), **kw)


def test_diario_cortado_no_meio_nao_sobe_a_foto_duas_vezes():
    """A save of ``ponte-fotos.json`` cut halfway (written in place on Windows, then a power cut)
    used to load as an empty journal, and the photo went to the sale again. The journal falls back
    to its previous good copy, ``.bak``."""
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []}, status_post=503)
    subidas: list = []
    venda: dict = {}
    with pytest.raises(Exception):
        _rodar(pc, _simpllis_fotos(subidas, venda=venda))
    assert ID1 in fotos.carregar_diario()
    texto = fotos.arquivo_diario().read_text(encoding="utf-8")
    fotos.arquivo_diario().write_text(texto[: len(texto) // 2], encoding="utf-8")
    assert ID1 in fotos.carregar_diario()
    pc.status_post = 200
    _rodar(pc, _simpllis_fotos(subidas, venda=venda))
    assert subidas == ["30029093"], "subiu uma vez só"
    assert pc.resultados == [{"id": ID1, "resultado": "enviada", "movimento": "30029093", "foto": "f1.jpg"}]
    assert fotos.carregar_diario() == {}


@pytest.mark.parametrize("perda", ["perdida", "perdida500"])
def test_resposta_do_simpllis_perdida_adota_a_foto_que_entrou(perda):
    # A foto entrou na venda, mas a resposta do Simpllis se perdeu: a ponte confere a venda e não
    # sobe de novo. A foto que já estava lá (outra, do vendedor) não confunde.
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []})
    subidas: list = []
    venda = {"30029093": [{"foto": "do-vendedor.jpg", "tamanho": len(JPEG)}]}
    conta = _rodar(pc, _simpllis_fotos(subidas, [perda], venda=venda))
    assert conta["enviadas"] == 1 and subidas == ["30029093"]
    assert pc.resultados == [{"id": ID1, "resultado": "enviada", "movimento": "30029093", "foto": "f1.jpg"}]
    assert fotos.carregar_diario() == {}


def test_sem_resposta_nem_para_conferir_espera_sem_subir_de_novo():
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []})
    subidas: list = []
    venda: dict = {}
    # Lista antes (ok), a subida perde a resposta e a conferência também fica sem resposta.
    simpllis = _simpllis_fotos(subidas, ["perdida"], venda=venda, lista_falha=[False, True])
    conta = _rodar(pc, simpllis)
    assert conta["erros"] == 1
    assert "confiro no Simpllis antes de mandar de novo" in pc.resultados[0]["erro"]
    assert "antes" in fotos.carregar_diario()[ID1], "fica no diário para conferir"
    # No minuto seguinte o Preço Certo pede a mesma foto: a ponte confere, acha e não sobe de novo.
    pc.resultados.clear()
    conta = _rodar(pc, simpllis)
    assert subidas == ["30029093"], "subiu uma vez só"
    assert pc.resultados == [{"id": ID1, "resultado": "enviada", "movimento": "30029093", "foto": "f1.jpg"}]
    assert fotos.carregar_diario() == {}


def test_conexao_caiu_antes_do_simpllis_vai_de_novo():
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []})
    subidas: list = []
    venda: dict = {}
    simpllis = _simpllis_fotos(subidas, ["caiu"], venda=venda)
    assert _rodar(pc, simpllis)["erros"] == 1
    assert fotos.carregar_diario() == {}, "não entrou: nada a conferir"
    pc.resultados.clear()
    assert _rodar(pc, simpllis)["enviadas"] == 1
    assert subidas == ["30029093", "30029093"] and venda["30029093"] == [{"foto": "f2.jpg", "tamanho": len(JPEG)}]


def test_subida_lenta_que_aparece_depois_nao_sobe_de_novo():
    # A subida fica sem resposta e a venda ainda não mostra a foto (o Simpllis está terminando de
    # gravar): a ponte não esquece; no minuto seguinte a foto aparece e é adotada.
    agora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []})
    subidas: list = []
    venda: dict = {}
    simpllis = _simpllis_fotos(subidas, ["lenta"], venda=venda)
    conta = _rodar(pc, simpllis, agora=agora)
    assert conta["erros"] == 1 and "confiro no Simpllis antes de mandar de novo" in pc.resultados[0]["erro"]
    assert "antes" in fotos.carregar_diario()[ID1]
    pc.resultados.clear()
    _rodar(pc, simpllis, agora=agora + timedelta(minutes=1))
    assert subidas == ["30029093"] and pc.resultados == [], "ainda não apareceu: espera, sem subir de novo"
    venda["30029093"] = [{"foto": "lenta.jpg", "tamanho": len(JPEG)}]
    _rodar(pc, simpllis, agora=agora + timedelta(minutes=2))
    assert subidas == ["30029093"], "subiu uma vez só"
    assert pc.resultados == [{"id": ID1, "resultado": "enviada", "movimento": "30029093", "foto": "lenta.jpg"}]
    assert fotos.carregar_diario() == {}


def test_outra_foto_da_mesma_venda_espera_a_duvida():
    # Enquanto a primeira foto da OS está para conferir, a segunda não vai: ela pareceria a primeira.
    agora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    pc = PrecoCerto({"enviar": [_foto(ID1), _foto(ID2), _foto(ID3, movimento="30029100", numero="29100")],
                     "remover": []})
    subidas: list = []
    venda: dict = {}
    simpllis = _simpllis_fotos(subidas, ["lenta"], venda=venda)
    _rodar(pc, simpllis, agora=agora)
    assert subidas == ["30029093", "30029100"], "a outra OS não espera"
    venda["30029093"] = [{"foto": "lenta.jpg", "tamanho": len(JPEG)}]
    pc.lote = {"enviar": [_foto(ID1), _foto(ID2)], "remover": []}
    pc.resultados.clear()
    _rodar(pc, simpllis, agora=agora + timedelta(minutes=1))
    assert subidas == ["30029093", "30029100", "30029093"]
    assert sorted((r["id"], r["foto"]) for r in pc.resultados) == [(ID1, "lenta.jpg"), (ID2, "f3.jpg")]


def test_sem_aparecer_por_dez_minutos_vai_de_novo():
    agora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    duvida = {"movimento": "30029093", "antes": [], "bytes": len(JPEG),
              "desde": (agora - timedelta(minutes=3)).isoformat()}
    fotos.salvar_diario({ID1: duvida})
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []})
    subidas: list = []
    venda: dict = {}
    _rodar(pc, _simpllis_fotos(subidas, venda=venda), agora=agora)
    assert subidas == [] and fotos.carregar_diario() == {ID1: duvida}, "3 minutos: ainda espera"
    _rodar(pc, _simpllis_fotos(subidas, venda=venda), agora=agora + timedelta(minutes=8))
    assert subidas == ["30029093"], "11 minutos sem aparecer: vai de novo"
    assert pc.resultados == [{"id": ID1, "resultado": "enviada", "movimento": "30029093", "foto": "f1.jpg"}]


def test_dez_minutos_contam_da_subida_e_nao_do_comeco_da_volta(monkeypatch):
    # Com o Simpllis lento, a subida desta foto começou 6 minutos depois do começo da volta: a
    # espera conta dela, não do começo da volta.
    agora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    relogio = iter([1000.0, 1000.0 + 6 * 60])
    monkeypatch.setattr(fotos.time, "monotonic", lambda: next(relogio))
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []})
    subidas: list = []
    venda: dict = {}
    _rodar(pc, _simpllis_fotos(subidas, ["lenta"], venda=venda), agora=agora)
    assert fotos.carregar_diario()[ID1]["desde"] == (agora + timedelta(minutes=6)).isoformat()
    monkeypatch.setattr(fotos.time, "monotonic", lambda: 0.0)
    _rodar(pc, _simpllis_fotos(subidas, venda=venda), agora=agora + timedelta(minutes=12))
    assert subidas == ["30029093"], "6 minutos depois da subida: ainda espera"
    _rodar(pc, _simpllis_fotos(subidas, venda=venda), agora=agora + timedelta(minutes=17))
    assert subidas == ["30029093", "30029093"], "11 minutos depois da subida: vai de novo"


def test_lista_das_fotos_fora_do_ar_nao_sobe_sem_conferir():
    pc = PrecoCerto({"enviar": [_foto(ID1)], "remover": []})
    subidas: list = []
    conta = _rodar(pc, _simpllis_fotos(subidas, lista_falha=[True]))
    assert conta["erros"] == 1 and subidas == [], "sem a lista de antes, nem sobe"
    assert fotos.carregar_diario() == {}


def test_duvida_antiga_ou_sem_saber_qual_vai_de_novo():
    agora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    antiga = {"movimento": "30029093", "antes": [], "bytes": len(JPEG), "desde": "2026-12-15T12:00:00+00:00"}
    nova = {"movimento": "30029100", "antes": [], "bytes": len(JPEG), "desde": "2026-12-18T11:59:00+00:00"}
    fotos.salvar_diario({ID1: antiga, ID2: nova})
    pc = PrecoCerto({"enviar": [], "remover": []})
    # Sem resposta da lista: a de 3 dias é esquecida; a de agora continua esperando.
    _rodar(pc, _simpllis_fotos([], lista_falha=[True, True]), agora=agora)
    assert fotos.carregar_diario() == {ID2: nova}
    # Duas fotos novas do mesmo tamanho na venda: não dá para saber qual é; a ponte esquece e loga.
    logs: list = []
    venda = {"30029100": [{"foto": "a.jpg", "tamanho": len(JPEG)}, {"foto": "b.jpg", "tamanho": len(JPEG)}]}
    _rodar(pc, _simpllis_fotos([], venda=venda), agora=agora, log=logs.append)
    assert fotos.carregar_diario() == {} and pc.resultados == []
    assert "não sei qual é esta" in logs[0]


def test_achar_nova_pelo_nome_e_tamanho():
    lista = [{"foto": "velha.jpg", "tamanho": 10}, {"foto": "outra.jpg", "tamanho": 99}, {"foto": "nova.jpg", "tamanho": 10}]
    assert fotos.achar_nova(lista, ["velha.jpg"], 10) == "nova.jpg"
    # Só há nova uma foto de outro tamanho: pode ser de alguém no Simpllis; não é tomada pela nossa.
    assert fotos.achar_nova(lista, ["velha.jpg", "nova.jpg"], 10) is None
    assert fotos.achar_nova([{"foto": "sem-tamanho.jpg"}], [], 10) == "sem-tamanho.jpg"
    with pytest.raises(fotos.Duvida):
        fotos.achar_nova(lista, [], 10)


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
        "enviar": [_foto(ID1), _foto(ID2), _foto(ID3, movimento="30029100", url=LINK + "quebrada.jpg")],
        "remover": [{"id": "44444444-2222-4333-8444-555555555555", "movimento": "30029093", "foto": "f1.jpg"}],
    })
    subidas: list = []
    removidas: list = []
    conta = fotos.ciclo(URL, SEGREDO, _client(_simpllis_fotos(subidas, [cheio, quebrado], removidas)), {},
                        transport=httpx.MockTransport(pc), download=httpx.MockTransport(pc))
    assert conta == {"enviadas": 0, "sem_espaco": 1, "erros": 2, "removidas": 1}
    por_id = {r["id"]: r for r in pc.resultados}
    assert por_id[ID1] == {"id": ID1, "resultado": "sem_espaco"}
    assert por_id[ID2] == {"id": ID2, "resultado": "erro",
                           "erro": "Simpllis respondeu 500; confiro no Simpllis antes de mandar de novo"}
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
        return pondo(req) if req.url.path in (fotos.INSERE_PATH, fotos.REMOVE_PATH, fotos.FOTOS_PATH) \
            else lendo(req)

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
