"""Unit tests for cli-anything-simpllis (no network, no browser)."""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest

from cli_anything.simpllis.core import discovery, ordens, vendas
from cli_anything.simpllis.core.models import (
    DEFAULT_TZ, normalize_ordem, normalize_venda, parse_datetime, parse_money, pick,
)
from cli_anything.simpllis.utils import browser_backend, endpoints, session
from cli_anything.simpllis.utils.simpllis_backend import AuthRequired, SimpllisClient, get_path


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPLLIS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SIMPLLIS_EMAIL", raising=False)
    monkeypatch.delenv("SIMPLLIS_PASSWORD", raising=False)
    yield


# ── parsing ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw,expected", [
    ("16/12/2026", (2026, 12, 16, 0, 0)),
    ("16/12/2026 14:35", (2026, 12, 16, 14, 35)),
    ("2026-12-16T14:35:00", (2026, 12, 16, 14, 35)),
    ("2026-12-16 14:35:00", (2026, 12, 16, 14, 35)),
])
def test_parse_datetime_formats(raw, expected):
    dt = parse_datetime(raw)
    assert (dt.year, dt.month, dt.day, dt.hour, dt.minute) == expected
    assert dt.tzinfo is not None


def test_parse_datetime_utc_and_epoch():
    dt = parse_datetime("2026-12-16T18:00:00Z")
    assert dt.utcoffset().total_seconds() == 0
    assert parse_datetime(1765900800000).year == 2025
    assert parse_datetime(None) is None and parse_datetime("") is None and parse_datetime("lixo") is None


@pytest.mark.parametrize("raw,expected", [
    ("R$ 1.234,56", 1234.56), ("1234.56", 1234.56), ("1,234.56", 1234.56), (99, 99.0), ("", None), (None, None),
])
def test_parse_money(raw, expected):
    assert parse_money(raw) == expected


def test_pick_dotted_and_fallback():
    rec = {"cliente": {"nome": "Ana"}, "itens": [{"nome": "iPhone"}], "status": ""}
    assert pick(rec, ["cliente_nome", "cliente.nome"]) == "Ana"
    assert pick(rec, ["itens.0.nome"]) == "iPhone"
    assert pick(rec, ["status", "situacao"]) is None


def test_get_path_lists():
    assert get_path({"a": [{"b": 1}, {"b": 2}]}, "a.1.b") == 2
    assert get_path({"a": []}, "a.5") is None
    assert get_path([1, 2], "") == [1, 2]


# ── normalisation ─────────────────────────────────────────────────────
def test_normalize_ordem_with_default_fields():
    fields = endpoints.DEFAULTS["fields"]["ordem"]
    rec = {
        "id": 77, "numero": 5121, "cliente": {"nome": "Andressa Costa", "celular": "(67) 99999-0000"},
        "equipamento": {"nome": "iPhone 13"}, "defeito": "Tela", "status": {"nome": "Em andamento"},
        "data_entrada": "15/12/2026 10:00", "data_previsao": "17/12/2026", "valor_total": "R$ 450,00",
    }
    o = normalize_ordem(rec, fields, link_template="/os/{id}", base_url="https://simpllis.app")
    assert o.numero == "5121" and o.id == "77"
    assert o.cliente == "Andressa Costa" and o.telefone == "(67) 99999-0000"
    assert o.aparelho == "iPhone 13" and o.status == "Em andamento"
    assert o.entrada.hour == 10 and o.prazo.day == 17
    assert o.valor == 450.0
    assert o.link == "https://simpllis.app/os/77"
    d = o.to_dict()
    assert "raw" not in d and d["entrada"].startswith("2026-12-15T10:00")


def test_normalize_venda_cancelada():
    fields = endpoints.DEFAULTS["fields"]["venda"]
    v = normalize_venda({"id": 1, "total": "100,50", "data": "16/12/2026 09:00", "cancelada": 0}, fields)
    assert v.valor == 100.5 and not v.cancelada
    assert normalize_venda({"id": 2, "total": 1, "cancelada": True}, fields).cancelada


# ── endpoint map ──────────────────────────────────────────────────────
def test_endpoints_user_override_deep_merges(tmp_path):
    f = tmp_path / "ep.json"
    endpoints.save_user({"ordens_list": {"path": "/api/os"}}, f)
    endpoints.save_user(endpoints.set_dotted({}, "ordens_list.items_path", "data"), f)
    merged = endpoints.load(f)
    assert merged["ordens_list"]["path"] == "/api/os"
    assert merged["ordens_list"]["items_path"] == "data"
    assert merged["ordens_list"]["method"] == "GET"  # default kept
    assert endpoints.is_configured(merged, "ordens_list")
    assert not endpoints.is_configured(merged, "vendas_list")


# ── session ───────────────────────────────────────────────────────────
def test_session_roundtrip_and_xsrf():
    session.save({"cookies": [{"name": "XSRF-TOKEN", "value": "abc%3D", "domain": "simpllis.app"}],
                  "headers": {"Authorization": "Bearer t"}})
    s = session.load()
    h = session.request_headers(s)
    assert h["Authorization"] == "Bearer t"
    assert h["X-XSRF-TOKEN"] == "abc="
    session.clear()
    assert session.load() is None


def test_scrub_removes_passwords():
    assert browser_backend._scrub({"email": "a", "password": "x", "nested": {"senha": "y"}}) == {
        "email": "a", "password": "***", "nested": {"senha": "***"}}
    assert "segredo" not in browser_backend._scrub_text("email=a&senha=segredo")


def test_guess_token_from_storage():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.abcdefghijk"
    assert browser_backend._guess_token({"local": {"auth_token": jwt}, "session": {}}) == f"Bearer {jwt}"
    assert browser_backend._guess_token({"local": {"x": "nada"}, "session": {}}) is None


# ── HTTP client ───────────────────────────────────────────────────────
def _client(handler, sess=None, eps=None, auto_login=False):
    eps = eps or endpoints.load()
    return SimpllisClient(base_url="https://simpllis.app", endpoints=eps,
                          sess=sess if sess is not None else {"cookies": [{"name": "sid", "value": "1",
                                                                            "domain": "simpllis.app"}],
                                                               "headers": {"Authorization": "Bearer abc"}},
                          auto_login=auto_login, transport=httpx.MockTransport(handler))


def test_request_replays_auth_and_cookies():
    seen = {}

    def handler(req: httpx.Request):
        seen["auth"] = req.headers.get("authorization")
        seen["cookie"] = req.headers.get("cookie")
        return httpx.Response(200, json={"ok": True})

    assert _client(handler).get("/api/x") == {"ok": True}
    assert seen["auth"] == "Bearer abc"
    assert "sid=1" in seen["cookie"]


def test_expired_session_raises_without_autologin():
    c = _client(lambda req: httpx.Response(401, json={"message": "Unauthenticated"}))
    with pytest.raises(AuthRequired):
        c.get("/api/x")


def test_expired_session_relogs_once(monkeypatch):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if req.headers.get("authorization") == "Bearer novo":
            return httpx.Response(200, json={"ok": 1})
        return httpx.Response(401)

    c = _client(handler, auto_login=True)

    def fake_login(*a, **k):
        c.session = {"cookies": [], "headers": {"Authorization": "Bearer novo"}}
        return c.session

    monkeypatch.setattr(c, "login", fake_login)
    assert c.get("/api/x") == {"ok": 1}
    assert calls["n"] == 2


def test_redirect_to_login_page_is_auth_failure():
    def handler(req):
        if req.url.path == "/auth/login":
            return httpx.Response(200, text="<form><input type='password'></form>", headers={"content-type": "text/html"})
        return httpx.Response(302, headers={"location": "https://simpllis.app/auth/login"})

    with pytest.raises(AuthRequired):
        _client(handler).get("/api/x")


def test_fetch_list_paginates():
    eps = endpoints.load()
    entry = dict(eps["ordens_list"], path="/api/os", items_path="data", page_param="page", per_page=2,
                 per_page_param="per_page")
    pages = {"1": [{"numero": 1}, {"numero": 2}], "2": [{"numero": 3}]}

    def handler(req):
        return httpx.Response(200, json={"data": pages[req.url.params["page"]]})

    items = _client(handler, eps=eps).fetch_list(entry)
    assert [i["numero"] for i in items] == [1, 2, 3]


# ── Simpllis movimentos (real endpoint shapes, mocked) ─────────────────
def _mov(codigo, status=0, valor="0.0000000000", obs="tela quebrada", ativo=1, venda="2026-12-16 10:00:00",
         cadastro="2026-12-16T14:00:00.000000Z"):
    return {"id_movimento": 30000000 + codigo, "codigo_movimento": codigo, "status": status, "ativo": ativo,
            "valor": valor, "observacao": obs, "data_hora_venda": venda, "data_hora_cadastro": cadastro,
            "data_hora_registro": cadastro, "pessoa": f"Cliente {codigo}", "vendedor_nome": "Geral Loja 1",
            "pessoa_dados": {"nome": f"Cliente {codigo}", "telefone": "(67) 9 9999-0000"}}


def _item(nome, tipo=1, valor="100.0000000000"):
    return {"id_movimento_item": 1, "nome": nome, "tipo": tipo, "valor": valor, "valor_final": valor}


def _detalhe_html(itens, aparelho=None, entrega=""):
    calls = "\n".join(f"adicionaItemCarrinho({json.dumps(i)});" for i in itens)
    dev = json.dumps(aparelho or {}).replace('"', "&quot;") if aparelho else ""
    return (f"<script>{calls}</script>"
            f'<input type="hidden" id="dataEntregaMovimento" name="data_entrega_movimento" value="{entrega}">'
            f'<input type="hidden" id="ordemServicoPessoaItem" name="ordem_servico_pessoa_item" value="{dev}">')


def _simpllis(pages, detalhes, seen=None, devices=None, fones=None, calls=None):
    """Mock of the Simpllis endpoints used by core/movimentos.py."""
    def handler(req):
        body = json.loads(req.content or b"{}")
        if calls is not None:
            calls.append(req.url.path)
        if req.url.path == "/v2/movimento/lista":
            if seen is not None:
                seen.append(body)
            rows, nxt = pages[req.url.params.get("cursor", "")]
            return httpx.Response(200, json={"data": {"data": rows, "next_page_url":
                                                      f"https://simpllis.app/v2/movimento/lista?cursor={nxt}" if nxt else None},
                                             "hasMorePages": bool(nxt)})
        if req.url.path == "/v1/movimento/operacoesComMercadoriasDetalhe":
            return httpx.Response(200, text=detalhes[body["id"]], headers={"content-type": "text/html"})
        if req.url.path == "/v1/pessoa/buscarItensPessoa":
            return httpx.Response(200, json=(devices or {}).get(body["id_pessoa"], {}))
        if req.url.path == "/v1/pessoa/buscaPessoaDados":
            return httpx.Response(200, json=[{"celulares": json.dumps([{"number": (fones or {}).get(body["id_pessoa"], "")}])}])
        raise AssertionError(req.url.path)
    return handler


def _mov_p(codigo, pessoa=7, **kw):
    r = _mov(codigo, **kw)
    r["id_pessoa"] = pessoa
    r["pessoa_dados"] = {"nome": r["pessoa"]}
    return r


def test_os_sao_movimentos_com_servico():
    seen = []
    pages = {"": ([_mov_p(29094), _mov_p(29095, status=1)], "c2"),
             "c2": ([_mov_p(29080, valor="240.00"), _mov_p(29070, ativo=0), _mov_p(29060)], None)}
    detalhes = {30029094: _detalhe_html([_item("avaliacao e orçamento", valor="0")]),
                30029095: _detalhe_html([_item("troca de tela")]),
                30029080: _detalhe_html([_item("bateria", valor="240"), _item("película", tipo=0, valor="40")],
                                        aparelho={"Nome modelo": "iPhone 11", "Cor": "preto", "senha": "1234"}),
                30029060: _detalhe_html([_item("cabo", tipo=0)])}
    devices = {7: {"itens": {"1114": {"nome_tipo": "dispositivo", "atributos": {"1": "Nome modelo", "4": "Cor", "8": "senha"},
                                      "itens": {"1": {"1": "iPhone 8", "4": "branco", "8": "0000", "ativo": 1},
                                                "2": {"1": "iPhone 12", "4": "desligado", "8": "1111", "ativo": 1}}}}}}
    cache: dict = {}
    calls: list = []
    client = _client(_simpllis(pages, detalhes, seen, devices, {7: "67999990000"}, calls))
    abertas = ordens.listar(client, abertas=True, dias=30, cache=cache)
    assert [o.numero for o in abertas] == ["29094", "29080"]
    a, b = abertas
    assert a.aparelho == "iPhone 12" and a.telefone == "67999990000" and a.servicos == ["avaliacao e orçamento"]
    assert b.aparelho == "iPhone 11 preto" and b.valor_servicos == 240.0 and b.valor == 240.0
    assert seen[0]["tipo"] == "-1" and len(seen) == 2 and seen[0] == seen[1]
    assert a.link == "https://simpllis.app/app/vendas/30029094/editar"
    # cache: a second pass opens nothing new
    n = len([c for c in calls if c != "/v2/movimento/lista"])
    ordens.listar(client, abertas=True, dias=30, cache=cache)
    assert len([c for c in calls if c != "/v2/movimento/lista"]) == n
    todas = ordens.listar(_client(_simpllis(pages, detalhes, devices=devices)), dias=30)
    assert [o.numero for o in todas] == ["29094", "29095", "29080"] and todas[1].status == "venda"


def test_dispositivos_ignora_senha_e_inativos():
    from cli_anything.simpllis.core import movimentos

    data = {"itens": json.dumps({"1114": {"nome_tipo": "dispositivo",
                                          "atributos": {"1": "Nome modelo", "3": "IMEI/SN", "8": "senha"},
                                          "itens": {"1": {"1": "iPhone 8", "3": "x", "8": " ab  cd ", "ativo": 1},
                                                    "3": {"1": "iPhone 15", "8": "9", "ativo": 0}}}})}
    devs = movimentos.parse_dispositivos(data)
    assert devs == [{"tipo": "dispositivo", "Nome modelo": "iPhone 8", "IMEI/SN": "x"}]
    assert movimentos.parse_dispositivos(data, com_senha=True) == [
        {"tipo": "dispositivo", "Nome modelo": "iPhone 8", "IMEI/SN": "x", "senha": " ab  cd "}]
    assert movimentos.parse_dispositivos({}) == [] and movimentos.parse_dispositivos("x") == []
    assert movimentos.parse_telefone([{"celulares": None, "whatsapp": "6799"}]) == "6799"


def test_vendas_resumo_separa_assistencia():
    hoje = datetime.now(DEFAULT_TZ).strftime("%Y-%m-%d")
    pages = {"": ([_mov_p(1, status=1, valor="100.00", venda=f"{hoje} 10:00:00"),
                   _mov_p(2, status=1, valor="50.00", venda=f"{hoje} 11:00:00", ativo=0),
                   _mov_p(3, status=1, valor="300.00", venda=f"{hoje} 12:00:00"),
                   _mov_p(4, status=1, valor="999.00", venda="2020-01-01 12:00:00")], None)}
    detalhes = {30000001: _detalhe_html([_item("cabo", tipo=0, valor="100")]),
                30000003: _detalhe_html([_item("tela", valor="260"), _item("película", tipo=0, valor="40")])}
    seen = []
    r = vendas.resumo_dia(_client(_simpllis(pages, detalhes, seen)))
    assert r["total"] == 400.0 and r["quantidade"] == 2 and r["ignoradas"] == 1
    assert r["assistencia"]["total"] == 300.0 and r["assistencia"]["valor_servicos"] == 260.0
    assert r["assistencia"]["quantidade"] == 1 and r["assistencia"]["os"][0]["numero"] == "3"
    assert seen[0]["tipo"] == "1"
    assert seen[0]["dataInicial"] == seen[0]["dataFinal"] == datetime.now(DEFAULT_TZ).strftime("%d/%m/%Y")


def test_os_show_busca_por_numero():
    pages = {"": ([_mov_p(18376, status=1), _mov_p(29093, valor="240.00")], None)}
    detalhes = {30029093: _detalhe_html([_item("troca de bateria", valor="240")], entrega="2026-12-18 17:00:00",
                                        aparelho={"Nome modelo": "iPhone 11", "Cor": "preto"})}
    seen = []
    os_ = ordens.obter(_client(_simpllis(pages, detalhes, seen)), "#29093")
    assert seen[0]["palavra"] == "29093"
    assert os_.numero == "29093" and os_.servicos == ["troca de bateria"] and os_.aparelho == "iPhone 11 preto"
    assert os_.prazo.hour == 17 and os_.assistencia is True


DETALHE_HTML = """<script> window.idMovimento = '30791047';
  adicionaItemCarrinho({"id_movimento_item":1,"nome":"troca de bateria","valor":"240.0000000000","tipo":1,
    "nome_item_grupo":"Servi\u00e7o de assist\u00eancia","vendedor_dados":"{}"});
  adicionaItemCarrinho({"id_movimento_item":2,"nome":"pel\u00edcula","tipo":0,"nome_item_grupo":"Acess\u00f3rios"});
</script>
<input type="hidden" id="observacaoMovimento" name="observacao_movimento"
       value="bateria estufada &amp; delay">
<input type="hidden" id="dataEntregaMovimento" name="data_entrega_movimento" value="2026-12-18 17:00:00">
<input type="hidden" id="ordemServicoPessoaItem" name="ordem_servico_pessoa_item"
       value="{&quot;Nome modelo&quot;:&quot;iPhone 11&quot;,&quot;Cor&quot;:&quot;preto&quot;,&quot;senha&quot;:&quot;1&quot;}">
"""


def test_parse_detalhe_itens_e_aparelho():
    from cli_anything.simpllis.core import movimentos

    det = movimentos.parse_detalhe(DETALHE_HTML)
    assert [i["nome"] for i in det["itens"]] == ["troca de bateria", "película"]
    assert det["observacao"] == "bateria estufada & delay" and det["data_entrega"] == "2026-12-18 17:00:00"
    assert det["aparelho"] == {"Nome modelo": "iPhone 11", "Cor": "preto"}
    # Para o “i” da Bancada (dono, 22/12/2026), todos os dados do dispositivo, com a senha.
    assert det["dispositivo"] == [{"nome": "Nome modelo", "valor": "iPhone 11"}, {"nome": "Cor", "valor": "preto"},
                                  {"nome": "senha", "valor": "1"}]
    assert movimentos.nome_aparelho(det["aparelho"]) == "iPhone 11 preto"
    assert movimentos.tem_servico(det["itens"]) and movimentos.valor_servicos(det["itens"]) == 240.0
    assert movimentos.parse_detalhe("")["itens"] == []


def test_imported_session_does_not_try_browser_login():
    def handler(req):
        return httpx.Response(401, json={"message": "Unauthenticated."})

    client = _client(handler, sess={"source": "import-cookies", "cookies": [{"name": "_bsid", "value": "x",
                                                                            "domain": "simpllis.app"}]},
                     auto_login=True)
    with pytest.raises(AuthRequired, match="import-cookies"):
        ordens.listar(client, abertas=True)


# ── discovery ─────────────────────────────────────────────────────────
def test_discovery_summary_groups_and_finds_lists(tmp_path):
    records = [
        {"method": "GET", "url": "https://api.simpllis.app/v1/os/123?page=1", "status": 200, "page": "/os",
         "json": {"data": [{"numero": 1, "status": "Aberta"}], "total": 1}},
        {"method": "GET", "url": "https://api.simpllis.app/v1/os/456?page=2", "status": 200, "page": "/os"},
        {"method": "GET", "url": "https://simpllis.app/app.js", "status": 200},
        {"method": "POST", "url": "https://api.simpllis.app/v1/login", "status": 200, "post_data": '{"senha":"***"}'},
    ]
    summary = discovery.summarize(records)
    keys = [g["endpoint"] for g in summary]
    assert "GET api.simpllis.app/v1/os/{id}" in keys
    assert not any("app.js" in k for k in keys)
    os_group = summary[keys.index("GET api.simpllis.app/v1/os/{id}")]
    assert os_group["count"] == 2 and os_group["query_params"] == ["page"]
    assert os_group["record_lists"][0]["items_path"] == "data"
    files = discovery.write_capture(tmp_path / "cap", {"records": records, "pages": [{"url": "/os", "title": "OS"}]})
    assert "v1/os/{id}" in open(files["markdown"], encoding="utf-8").read()
    assert len(open(files["requests"], encoding="utf-8").read().splitlines()) == 4


# ── CLI ───────────────────────────────────────────────────────────────
def test_cli_help_and_status_json():
    from click.testing import CliRunner

    from cli_anything.simpllis.simpllis_cli import cli

    runner = CliRunner()
    r = runner.invoke(cli, ["--help"])
    assert r.exit_code == 0 and "discover" in r.output
    r = runner.invoke(cli, ["--json", "auth", "status"])
    assert json.loads(r.output) == {"logged_in": False}
    r = runner.invoke(cli, ["--json", "endpoints", "set", "ordens_list.path", "/api/os"])
    assert r.exit_code == 0
    r = runner.invoke(cli, ["--json", "endpoints", "show"])
    assert json.loads(r.output)["ordens_list"]["path"] == "/api/os"


# ── cookie import (manual login in a real browser) ─────────────────────
def test_parse_cookie_header_variants():
    from cli_anything.simpllis.utils import session as s

    assert s.parse_cookie_header("a=1; b=x%3D2;") == {"a": "1", "b": "x%3D2"}
    assert s.parse_cookie_header("Cookie: XSRF-TOKEN=abc%3D; simpllis_session=zz") == {
        "XSRF-TOKEN": "abc%3D", "simpllis_session": "zz"}
    copied = ":authority: simpllis.app\naccept: */*\ncookie: k=v; t=a=b\nuser-agent: x"
    assert s.parse_cookie_header(copied) == {"k": "v", "t": "a=b"}
    assert s.parse_cookie_header("  'k=v'  ") == {"k": "v"}
    assert s.parse_cookie_header("nada aqui") == {}
    curl_b = ("curl 'https://simpllis.app/app/vendas/nova-venda' \\\n  -H 'accept: text/html' \\\n"
              "  -b 'XSRF-TOKEN=a%3D; simpllis_session=s1' \\\n  -H 'user-agent: Mozilla'")
    assert s.parse_cookie_header(curl_b) == {"XSRF-TOKEN": "a%3D", "simpllis_session": "s1"}
    curl_h = "curl 'https://simpllis.app/v1/x' -H 'accept: */*' -H $'cookie: k=v; j=w' --compressed"
    assert s.parse_cookie_header(curl_h) == {"k": "v", "j": "w"}
    assert s.parse_cookie_header("curl 'https://maps.googleapis.com/x' -H 'accept: */*'") == {}
    ui_copy = "accept\n*/*\ncookie\nXSRF-TOKEN=a%3D; sid=9\nuser-agent\nMozilla"
    assert s.parse_cookie_header(ui_copy) == {"XSRF-TOKEN": "a%3D", "sid": "9"}
    google_only = ("Request URL\nhttps://analytics.google.com/g/collect?v=2&tid=G-1\n"
                   "cache-control\npublic, max-age=31536000\n:authority\nanalytics.google.com")
    assert s.parse_cookie_header(google_only) == {}


def test_session_from_cookies_replays_xsrf_and_storage_state():
    from cli_anything.simpllis.utils import session as s

    sess = s.session_from_cookies({"XSRF-TOKEN": "abc%3D", "sid": "1"}, "https://simpllis.app/")
    assert sess["base_url"] == "https://simpllis.app"
    assert {c["domain"] for c in sess["cookies"]} == {"simpllis.app"}
    assert s.request_headers(sess) == {"X-XSRF-TOKEN": "abc="}
    state = s.storage_state_from_session(sess)
    assert len(state["cookies"]) == 2 and all(c["secure"] for c in state["cookies"])


def test_cli_import_cookies_saves_session(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from cli_anything.simpllis import simpllis_cli
    from cli_anything.simpllis.utils import session as s

    monkeypatch.setenv("SIMPLLIS_HOME", str(tmp_path))
    res = CliRunner().invoke(simpllis_cli.cli, ["--json", "auth", "import-cookies", "--no-check"],
                             input="Cookie: XSRF-TOKEN=t%3D; laravel_session=abc\n")
    assert res.exit_code == 0, res.output
    out = json.loads(res.output)
    assert out["ok"] and out["cookies"] == ["XSRF-TOKEN", "laravel_session"]
    assert (tmp_path / "storage_state.json").exists()
    assert s.load(tmp_path / "session.json")["source"] == "import-cookies"
