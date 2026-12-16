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


def _lista_handler(pages, seen=None):
    def handler(req):
        assert req.method == "POST" and req.url.path == "/v2/movimento/lista"
        body = json.loads(req.content or b"{}")
        if seen is not None:
            seen.append(body)
        key = req.url.params.get("cursor", "")
        rows, nxt = pages[key]
        return httpx.Response(200, json={"data": {"data": rows, "next_page_url":
                                                  f"https://simpllis.app/v2/movimento/lista?cursor={nxt}" if nxt else None},
                                         "hasMorePages": bool(nxt)})
    return handler


def test_os_abertas_pagina_e_filtra():
    seen = []
    pages = {"": ([_mov(29094), _mov(29095, status=1)], "c2"),
             "c2": ([_mov(29090, obs="Valor do aparelho a vista: ..."), _mov(29080, valor="240.00"),
                     _mov(29070, ativo=0)], None)}
    items = ordens.listar(_client(_lista_handler(pages, seen)), abertas=True, dias=30)
    assert [o.numero for o in items] == ["29094", "29080"]
    assert items[1].valor == 240.0 and items[0].status == "orcamento" and items[0].defeito == "tela quebrada"
    assert items[0].link == "https://simpllis.app/app/vendas/30029094/editar"
    assert seen[0]["tipo"] == "-1" and len(seen) == 2 and seen[0] == seen[1]


def test_vendas_resumo_do_dia():
    from cli_anything.simpllis.core import movimentos

    hoje = datetime.now(DEFAULT_TZ).strftime("%Y-%m-%d")
    pages = {"": ([_mov(1, status=1, valor="100.00", venda=f"{hoje} 10:00:00"),
                   _mov(2, status=1, valor="50.00", venda=f"{hoje} 11:00:00", ativo=0),
                   _mov(3, status=1, valor="200.00", venda=f"{hoje} 12:00:00"),
                   _mov(4, status=1, valor="999.00", venda="2020-01-01 12:00:00")], None)}
    seen = []
    r = vendas.resumo_dia(_client(_lista_handler(pages, seen)))
    assert r["total"] == 300.0 and r["quantidade"] == 2 and r["ignoradas"] == 1
    assert seen[0]["tipo"] == movimentos.TIPOS["vendas"]
    assert seen[0]["dataInicial"] == seen[0]["dataFinal"] == datetime.now(DEFAULT_TZ).strftime("%d/%m/%Y")


DETALHE_HTML = """<script> window.idMovimento = '30791047';
  adicionaItemCarrinho({"id_movimento_item":1,"nome":"troca de bateria","valor":"240.0000000000",
    "nome_item_grupo":"Servi\u00e7o de assist\u00eancia","vendedor_dados":"{}"});
  adicionaItemCarrinho({"id_movimento_item":2,"nome":"pel\u00edcula","nome_item_grupo":"Acess\u00f3rios"});
</script>
<input type="hidden" id="observacaoMovimento" name="observacao_movimento"
       value="bateria estufada &amp; delay">
<input type="hidden" id="dataEntregaMovimento" name="data_entrega_movimento" value="2026-12-18 17:00:00">
<input type="hidden" id="ordemServicoPessoaItem" name="ordem_servico_pessoa_item"
       value="{&quot;Nome modelo&quot;:&quot;iPhone 11&quot;,&quot;Cor&quot;:&quot;preto&quot;}">
"""


def test_parse_detalhe_itens_e_aparelho():
    from cli_anything.simpllis.core import movimentos

    det = movimentos.parse_detalhe(DETALHE_HTML)
    assert [i["nome"] for i in det["itens"]] == ["troca de bateria", "película"]
    assert det["observacao"] == "bateria estufada & delay" and det["data_entrega"] == "2026-12-18 17:00:00"
    assert movimentos.nome_aparelho(det["aparelho"]) == "iPhone 11 preto"
    assert movimentos.tem_servico_assistencia(det["itens"])
    assert movimentos.parse_detalhe("")["itens"] == []


def test_os_show_busca_por_numero_e_detalha():
    def handler(req):
        if req.url.path == "/v2/movimento/lista":
            assert json.loads(req.content)["palavra"] == "29093"
            return httpx.Response(200, json={"data": {"data": [_mov(18376, status=1), _mov(29093)]},
                                             "hasMorePages": False})
        assert req.url.path == "/v1/movimento/operacoesComMercadoriasDetalhe"
        assert json.loads(req.content) == {"tipo": "venda", "id": 30029093}
        return httpx.Response(200, text=DETALHE_HTML, headers={"content-type": "text/html"})

    os_ = ordens.obter(_client(handler), "#29093")
    assert os_.numero == "29093" and os_.servicos == ["troca de bateria", "película"]
    assert os_.aparelho == "iPhone 11 preto" and os_.assistencia is True
    assert os_.prazo.hour == 17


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
