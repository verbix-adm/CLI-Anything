#!/usr/bin/env python3
"""cli-anything-simpllis — agent-usable CLI for the Simpllis ERP (no public API).

Built with the CLI-Anything methodology: the real Simpllis web app is driven
by a browser at login/discovery time, and its internal JSON API is replayed
over HTTP for fast reads. Every command supports ``--json``.
"""

from __future__ import annotations

import json
import shlex
import sys
from datetime import date, datetime
from typing import Any

import click

from .core import discovery, ordens, ponte, vendas
from .core.models import DEFAULT_TZ
from .utils import config, endpoints as endpoints_mod, session as session_mod
from .utils.simpllis_backend import AuthRequired, SimpllisClient, SimpllisError

VERSION = "1.0.0"
_state: dict[str, Any] = {"json": False, "headed": False}


def _out(data: Any, human: str | None = None) -> None:
    if _state["json"]:
        click.echo(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    elif human is not None:
        click.echo(human)
    else:
        click.echo(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _fail(msg: str, code: int = 1) -> None:
    if _state["json"]:
        click.echo(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
    else:
        click.echo(f"Erro: {msg}", err=True)
    raise SystemExit(code)


def _client() -> SimpllisClient:
    return SimpllisClient(headless=not _state["headed"])


@click.group(invoke_without_command=True)
@click.option("--json", "use_json", is_flag=True, help="Saída em JSON (para agentes/scripts).")
@click.option("--headed", is_flag=True, help="Mostra o navegador (login/discover).")
@click.version_option(VERSION, prog_name="cli-anything-simpllis")
@click.pass_context
def cli(ctx: click.Context, use_json: bool, headed: bool) -> None:
    """Simpllis ERP via linha de comando (ordens de serviço, vendas, descoberta da API interna)."""
    _state["json"] = use_json
    _state["headed"] = headed
    if ctx.invoked_subcommand is None:
        ctx.invoke(repl)


# ── auth ──────────────────────────────────────────────────────────────
@cli.group()
def auth() -> None:
    """Login e sessão."""


@auth.command("login")
@click.option("--email", envvar="SIMPLLIS_EMAIL", help="Login (ou SIMPLLIS_EMAIL).")
@click.option("--password", envvar="SIMPLLIS_PASSWORD", help="Senha (ou SIMPLLIS_PASSWORD).")
def auth_login(email: str | None, password: str | None) -> None:
    """Entra no Simpllis e guarda a sessão para as próximas chamadas."""
    client = _client()
    try:
        snap = client.login(email, password)
    except Exception as exc:  # noqa: BLE001 - surface any login failure
        _fail(str(exc))
    info = {"ok": True, "landing_url": snap.get("landing_url"), "api_hosts": snap.get("api_hosts"),
            "auth_headers": sorted((snap.get("headers") or {}).keys()), "cookies": len(snap.get("cookies") or [])}
    _out(info, f"✓ Logado. Página inicial: {info['landing_url']}\n  hosts de API: {info['api_hosts']}\n"
               f"  headers de auth: {info['auth_headers']}  cookies: {info['cookies']}")


@auth.command("status")
def auth_status() -> None:
    """Mostra a sessão salva."""
    sess = session_mod.load()
    if not sess:
        _out({"logged_in": False}, "Sem sessão salva. Rode: cli-anything-simpllis auth login")
        return
    age_min = (datetime.now().timestamp() - float(sess.get("created_at") or 0)) / 60
    info = {"logged_in": True, "base_url": sess.get("base_url"), "age_minutes": round(age_min, 1),
            "auth_headers": sorted((sess.get("headers") or {}).keys()), "cookies": len(sess.get("cookies") or []),
            "api_hosts": sess.get("api_hosts")}
    _out(info, "\n".join(f"  {k}: {v}" for k, v in info.items()))


@auth.command("import-cookies")
@click.argument("cookie", required=False)
@click.option("--file", "cookie_file", type=click.Path(exists=True, dir_okay=False),
              help="Arquivo com o cabeçalho Cookie copiado do navegador.")
@click.option("--check/--no-check", default=True, show_default=True,
              help="Confere a sessão chamando o Simpllis logo depois de importar.")
def auth_import_cookies(cookie: str | None, cookie_file: str | None, check: bool) -> None:
    """Usa a sessão de um navegador já logado (cole o cabeçalho Cookie, ou '-' para ler da entrada).

    Útil porque o login do Simpllis tem reCAPTCHA: uma pessoa entra no Chrome,
    copia o Cookie em DevTools → Network → Request Headers e importa aqui.
    """
    if cookie_file:
        with open(cookie_file, encoding="utf-8") as f:
            raw_text = f.read()
    elif cookie in (None, "-"):
        raw_text = sys.stdin.read()
    else:
        raw_text = cookie
    cookies = session_mod.parse_cookie_header(raw_text)
    if not cookies:
        _fail("Nenhum cookie encontrado. Cole o valor da linha 'Cookie:' inteiro.")
    sess = session_mod.session_from_cookies(cookies, config.base_url())
    session_mod.save(sess)
    session_mod._locked_save_json(config.storage_state_file(), session_mod.storage_state_from_session(sess), indent=2)
    info: dict[str, Any] = {"ok": True, "cookies": sorted(cookies), "checked": False}
    if check:
        client = SimpllisClient(auto_login=False)
        try:
            data = client.get(config.base_url().rstrip("/") + "/v1/login/empresas")
            info.update(checked=True, valid=True, sample=data if isinstance(data, (dict, list)) else str(data)[:300])
        except AuthRequired as exc:
            info.update(checked=True, valid=False, error=str(exc))
        except SimpllisError as exc:
            info.update(checked=True, valid=None, error=str(exc))
        finally:
            client.close()
    human = f"✓ {len(cookies)} cookies importados: {', '.join(sorted(cookies))}"
    if info.get("checked"):
        human += {True: "\n  Sessão válida ✓", False: f"\n  Sessão recusada: {info.get('error')}",
                  None: f"\n  Não deu para conferir: {info.get('error')}"}[info.get("valid")]
    _out(info, human)


@auth.command("logout")
def auth_logout() -> None:
    """Apaga a sessão salva."""
    session_mod.clear()
    _out({"ok": True}, "Sessão apagada.")


# ── discovery ─────────────────────────────────────────────────────────
@cli.command("discover")
@click.option("--path", "paths", multiple=True, help="Página a visitar (repetível). Padrão: '/'.")
@click.option("--crawl/--no-crawl", default=True, help="Segue os links do menu automaticamente.")
@click.option("--max-pages", default=30, show_default=True)
@click.option("--login/--no-login", "do_login", default=False, help="Faz login antes (grava o tráfego do login).")
def discover(paths: tuple[str, ...], crawl: bool, max_pages: int, do_login: bool) -> None:
    """Navega pelo Simpllis gravando as chamadas da API interna (XHR/fetch)."""
    from .utils import browser_backend

    recorder = browser_backend.TrafficRecorder()
    try:
        if do_login or not config.storage_state_file().exists():
            _client().login(recorder=recorder)
        result = browser_backend.crawl(list(paths) or ["/"], crawl_nav=crawl, max_pages=max_pages,
                                       headless=not _state["headed"], recorder=recorder)
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))
    folder = config.discovery_dir() / datetime.now().strftime("%Y%m%d-%H%M%S")
    files = discovery.write_capture(folder, result)
    _out(files, f"✓ {files['records']} chamadas, {files['endpoints']} endpoints.\n  Resumo: {files['markdown']}")


@cli.command("raw")
@click.argument("method")
@click.argument("path")
@click.option("--param", "-p", multiple=True, help="Query string k=v (repetível).")
@click.option("--data", "data", help="Corpo JSON.")
def raw(method: str, path: str, param: tuple[str, ...], data: str | None) -> None:
    """Chamada direta à API interna com a sessão salva (para explorar endpoints)."""
    params = dict(p.split("=", 1) for p in param if "=" in p)
    try:
        body = json.loads(data) if data else None
        result = _client().request(method, path, params=params or None, json_body=body)
    except (SimpllisError, ValueError) as exc:
        _fail(str(exc))
    _state["json"] = True
    _out(result)


@cli.command("scrape")
@click.argument("path")
def scrape(path: str) -> None:
    """Lê as tabelas HTML de uma página (fallback quando não há JSON)."""
    from .utils import browser_backend

    try:
        tables = browser_backend.scrape_tables(path, headless=not _state["headed"])
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc))
    _state["json"] = True
    _out(tables)


# ── endpoints map ─────────────────────────────────────────────────────
@cli.group("endpoints")
def endpoints_group() -> None:
    """Mapa de endpoints da API interna."""


@endpoints_group.command("show")
def endpoints_show() -> None:
    _state["json"] = True
    _out(endpoints_mod.load())


@endpoints_group.command("set")
@click.argument("key")
@click.argument("value")
def endpoints_set(key: str, value: str) -> None:
    """Define um valor (KEY com pontos, VALUE em JSON ou texto). Ex.: ordens_list.path /api/os"""
    try:
        parsed: Any = json.loads(value)
    except ValueError:
        parsed = value
    path = endpoints_mod.save_user(endpoints_mod.set_dotted({}, key, parsed))
    _out({"ok": True, "file": str(path), key: parsed}, f"✓ {key} = {parsed!r}  ({path})")


# ── ordens de serviço ─────────────────────────────────────────────────
@cli.group("os")
def os_group() -> None:
    """Ordens de serviço."""


@os_group.command("list")
@click.option("--abertas", is_flag=True, help="Só OS em aberto (orçamentos de assistência).")
@click.option("--dias", default=30, show_default=True, help="Janela de busca, em dias.")
@click.option("--limit", "limite", type=int, default=None)
@click.option("--raw", "include_raw", is_flag=True, help="Inclui o registro bruto do Simpllis.")
def os_list(abertas: bool, dias: int, limite: int | None, include_raw: bool) -> None:
    """Lista OS: orçamentos e vendas com serviço (orçamento = aberta, venda = paga e entregue)."""
    try:
        items = ordens.listar(_client(), abertas=abertas, dias=dias, limite=limite)
    except (SimpllisError, AuthRequired) as exc:
        _fail(str(exc))
    data = [o.to_dict(include_raw) for o in items]
    lines = [f"{o.numero:>7}  {o.status[:10]:<10} R$ {o.valor or 0:>8.2f}  {o.aparelho[:20]:<20} "
             f"{o.cliente[:24]:<24} {', '.join(o.servicos)[:40]}"
             .replace("\n", " ").replace("\r", " ") for o in items]
    _out(data, "\n".join(lines) or "(nenhuma OS)")


@os_group.command("show")
@click.argument("numero")
@click.option("--raw", "include_raw", is_flag=True)
def os_show(numero: str, include_raw: bool) -> None:
    """Mostra uma OS pelo número (código do Simpllis)."""
    try:
        item = ordens.obter(_client(), numero)
    except (SimpllisError, AuthRequired) as exc:
        _fail(str(exc))
    if item is None:
        _fail(f"OS {numero} não encontrada")
    data = item.to_dict(include_raw)
    _out(data, "\n".join(f"  {k}: {v}" for k, v in data.items()))


# ── vendas ────────────────────────────────────────────────────────────
@cli.group("vendas")
def vendas_group() -> None:
    """Vendas."""


@vendas_group.command("resumo")
@click.option("--dia", type=click.DateTime(["%Y-%m-%d", "%d/%m/%Y"]), default=None, help="Padrão: hoje.")
def vendas_resumo(dia: datetime | None) -> None:
    d: date = dia.date() if dia else datetime.now(DEFAULT_TZ).date()
    try:
        data = vendas.resumo_dia(_client(), d)
    except (SimpllisError, AuthRequired) as exc:
        _fail(str(exc))
    human = (f"{data['dia']}: R$ {data['total']:.2f} em {data['quantidade']} vendas "
             f"(ticket médio R$ {data['ticket_medio']:.2f})")
    if "assistencia" in data:
        a = data["assistencia"]
        human += f"\n  assistência paga hoje: R$ {a['total']:.2f} em {a['quantidade']} OS"
    _out(data, human)


# ── ponte (Preço Certo) ───────────────────────────────────────────────
@cli.group("ponte")
def ponte_group() -> None:
    """Ponte do Simpllis → Preço Certo (roda no computador da loja)."""


@ponte_group.command("ligar")
@click.argument("chave", required=False)
@click.option("--conferir/--sem-conferir", default=True, help="Pergunta ao Preço Certo se a chave vale.")
def ponte_ligar(chave: str | None, conferir: bool) -> None:
    """Guarda a chave gerada no Preço Certo (Operação → Ponte do Simpllis)."""
    if not chave:
        chave = click.prompt("Cole a chave da ponte (Preço Certo → Operação → Ponte do Simpllis)",
                             hide_input=False)
    try:
        lida = ponte.ler_chave(chave)
        if conferir:
            ponte.conferir(lida)
    except ponte.PonteErro as exc:
        _fail(str(exc))
    except Exception as exc:  # noqa: BLE001 - network
        _fail(f"Não consegui falar com o Preço Certo ({exc}). Confira a internet e tente de novo.")
    ponte.salvar_chave(lida)
    host = lida.url.split("/")[2]
    _out({"ok": True, "url": lida.url}, f"Chave guardada. A ponte manda as OS para {host}.")


@ponte_group.command("status")
def ponte_status() -> None:
    """Mostra para onde a ponte manda e se a chave vale."""
    try:
        lida = ponte.carregar_chave()
        ponte.conferir(lida)
    except ponte.PonteErro as exc:
        _fail(str(exc))
    except Exception as exc:  # noqa: BLE001 - network
        _fail(f"Não consegui falar com o Preço Certo ({exc}).")
    _out({"ok": True, "url": lida.url}, f"Chave vale. A ponte manda as OS para {lida.url.split('/')[2]}.")


@ponte_group.command("entrar")
def ponte_entrar() -> None:
    """Abre o Simpllis no navegador para uma pessoa entrar (o login tem "Não sou um robô")."""
    from .utils import browser_backend

    click.echo("Entre no Simpllis na janela que vai abrir, com o login da assistência (marque "
               "“Não sou um robô” e toque em Entrar). Ela fecha sozinha.")
    try:
        # Sempre a tela de login (nunca um login que ficou no navegador), e só a empresa da loja vale.
        snap = browser_backend.entrar_manual(renovar=True, salvar=False)
    except Exception as exc:  # noqa: BLE001 - window closed, browser missing
        _fail(f"O login não terminou ({exc}).")
    problema = ponte._problema_do_login(snap, estrito=False)
    if problema:
        _fail(problema + ". Rode de novo.")
    try:
        session_mod.save(snap)
    except OSError as exc:
        _fail(f"Não consegui guardar o login ({exc}). Rode de novo.")
    _out({"ok": True}, "Login guardado.")


@ponte_group.command("rodar")
@click.option("--intervalo", type=float, default=ponte.INTERVALO_S, show_default=True, help="Segundos.")
@click.option("--uma-vez", is_flag=True, help="Uma leitura só (para testar).")
@click.option("--sem-navegador", is_flag=True, help="Não abre o navegador quando o Simpllis pedir login.")
def ponte_rodar(intervalo: float, uma_vez: bool, sem_navegador: bool) -> None:
    """Lê o Simpllis e manda as OS ao Preço Certo a cada minuto (Ctrl+C para parar)."""
    try:
        ponte.rodar(intervalo=intervalo, abrir_navegador=not sem_navegador, uma_vez=uma_vez,
                    log=lambda msg: click.echo(msg))
    except ponte.PonteErro as exc:
        _fail(str(exc))
    except KeyboardInterrupt:
        click.echo("Ponte parada.")


@ponte_group.command("parar")
def ponte_parar() -> None:
    """Fecha a ponte que está rodando neste computador (o instalador usa antes de abrir a nova)."""
    rodando = ponte.parar(log=lambda msg: None if _state["json"] else click.echo(msg))
    if _state["json"]:
        _out({"ok": True, "rodando": rodando})
    elif not rodando:
        click.echo("Nenhuma ponte rodando.")


@ponte_group.command("leitura")
@click.option("--dias", type=int, default=ponte.JANELA_DIAS, show_default=True)
def ponte_leitura(dias: int) -> None:
    """Mostra a leitura que seria mandada (sem mandar)."""
    try:
        data = ponte.montar_leitura(SimpllisClient(auto_login=False), cache=ponte.carregar_cache(), dias=dias)
    except (SimpllisError, AuthRequired) as exc:
        _fail(str(exc))
    os_ = [o for o in data["os"] if ponte.e_os(o)]
    abertas = sum(1 for o in os_ if o["status"] == "orcamento")
    _out(data, f"{len(os_)} OS desde {data['desde']} ({abertas} abertas).")


# ── REPL ──────────────────────────────────────────────────────────────
@cli.command("repl")
def repl() -> None:
    """Modo interativo."""
    from .utils.repl_skin import ReplSkin

    skin = ReplSkin("simpllis", version=VERSION)
    skin.print_banner()
    pt = skin.create_prompt_session()
    skin.help({
        "auth login|status|logout": "sessão",
        "discover [--path P]": "grava as chamadas da API interna",
        "auth import-cookies": "usa a sessão de um navegador logado",
        "os list [--abertas] [--dias N] | os show N": "ordens de serviço",
        "vendas resumo [--dia AAAA-MM-DD]": "total vendido",
        "ponte ligar|status|entrar|rodar|parar|leitura": "ponte para o Preço Certo",
        "raw GET /caminho": "chamada direta",
        "endpoints show|set": "mapa de endpoints",
        "exit": "sair",
    })
    while True:
        try:
            line = skin.get_input(pt, project_name="simpllis")
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line in ("exit", "quit", "sair"):
            break
        try:
            cli.main(args=shlex.split(line), standalone_mode=False)
        except SystemExit:
            pass
        except Exception as exc:  # noqa: BLE001
            skin.error(str(exc))
    skin.print_goodbye()


def main() -> None:
    cli(prog_name="cli-anything-simpllis")


if __name__ == "__main__":
    sys.exit(main())
