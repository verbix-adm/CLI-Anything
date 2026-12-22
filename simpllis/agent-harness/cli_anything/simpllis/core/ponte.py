"""Ponte do Simpllis → Preço Certo.

Runs on the store PC. Every minute it reads the service orders (OS) from
Simpllis with the session of whoever logged in there, and POSTs them to the
Preço Certo app (``/api/assistencia/ponte``), authorised by the key the admin
generated in Preço Certo (Operação → Ponte do Simpllis). It never changes the
OS in Simpllis; the only things it writes there come from the Preço Certo
Bancada (owner's requests of 17/12/2026): the OS photos (``core/fotos.py``) and
the technician's comments, as a block of their own inside the OS notes
(``core/comentarios.py``).

Contract (``simpllis.assistencia.v1``) is documented in Preço Certo
``docs/ASSISTENCIA.md`` and validated by ``parsePonte`` (``lib/assistencia.ts``).

When Simpllis asks for a login (the login page has reCAPTCHA, so a person must
do it), the bridge tells Preço Certo (``situacao: "login"``) and, when allowed,
opens a browser window on the store PC for someone to log in. The Simpllis login
lasts 24 h: every reading says when it was made and when it runs out
(``loginDesde``/``loginVence``), so the TV and the Bancada warn before it does,
and when the technician taps "Entrar no Simpllis" on the Bancada, Preço Certo
answers the next reading with ``entrar`` and the bridge opens the login window
while it keeps reading with the login that still works (owner's request of
18/12/2026: "fosse bem fácil de fazer pela tela da bancada. clicar um botão e já ir").
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from ..utils import config
from ..utils import session as sessao
from ..utils.session import _locked_save_json
from ..utils.simpllis_backend import AuthRequired, SimpllisClient, SimpllisError
from . import comentarios, fotos
from . import movimentos as mov
from . import ordens
from .models import DEFAULT_TZ, parse_datetime

FORMATO = "simpllis.assistencia.v1"
PREFIXO_CHAVE = "pcs1."
JANELA_DIAS = 30
INTERVALO_S = 60
# Same caps as Preço Certo (lib/assistencia.ts): never let one odd OS reject the whole reading.
LIMITES = {"cliente": 160, "telefone": 40, "aparelho": 160, "defeito": 1000, "vendedor": 120,
           "item_nome": 200, "item_grupo": 120, "dispositivo_nome": 60, "dispositivo_valor": 300}
MAX_ITENS = 80
MAX_DISPOSITIVO = 40


class PonteErro(RuntimeError):
    """Something the person at the store PC must fix (message is in Portuguese)."""


@dataclass
class Chave:
    url: str
    segredo: str


# ── chave ───────────────────────────────────────────────────────────────
def ler_chave(texto: str) -> Chave:
    """Decode the key copied from Preço Certo: ``pcs1.`` + base64url({"u": url, "k": secret})."""
    texto = (texto or "").strip()
    if not texto.startswith(PREFIXO_CHAVE):
        raise PonteErro("Essa não é a chave da ponte. Copie de novo em Operação → Ponte do Simpllis.")
    corpo = texto[len(PREFIXO_CHAVE):]
    try:
        dados = json.loads(base64.urlsafe_b64decode(corpo + "=" * (-len(corpo) % 4)).decode("utf-8"))
        url, segredo = str(dados["u"]), str(dados["k"])
    except (ValueError, KeyError, TypeError) as exc:
        raise PonteErro("A chave veio cortada. Copie de novo em Operação → Ponte do Simpllis.") from exc
    seguro = url.startswith("https://") or url.startswith("http://127.0.0.1") or url.startswith(
        "http://localhost")
    if not seguro or len(segredo) < 32:
        raise PonteErro("A chave veio cortada. Copie de novo em Operação → Ponte do Simpllis.")
    return Chave(url=url, segredo=segredo)


def arquivo_chave() -> Path:
    return config.home() / "ponte.json"


def arquivo_cache() -> Path:
    return config.home() / "ponte-cache.json"


def salvar_chave(chave: Chave) -> None:
    _locked_save_json(arquivo_chave(), {"url": chave.url, "segredo": chave.segredo}, indent=2)
    try:
        arquivo_chave().chmod(0o600)
    except OSError:  # pragma: no cover - Windows
        pass


def carregar_chave() -> Chave:
    try:
        dados = json.loads(arquivo_chave().read_text(encoding="utf-8"))
        return Chave(url=dados["url"], segredo=dados["segredo"])
    except (OSError, ValueError, KeyError) as exc:
        raise PonteErro("A ponte ainda não tem a chave. Rode: cli-anything-simpllis ponte ligar <chave>") from exc


def carregar_cache() -> dict[str, Any]:
    try:
        dados = json.loads(arquivo_cache().read_text(encoding="utf-8"))
        return dados if isinstance(dados, dict) else {}
    except (OSError, ValueError):
        return {}


def salvar_cache(cache: dict[str, Any]) -> None:
    """Saves the cache without any device passcode: they stay only in memory while the bridge runs,
    even when a reading fails half-way. The open OS details go to the file without ``dispositivo``,
    so a restarted bridge reads them again once; the customers' devices are not saved at all."""
    _locked_save_json(arquivo_cache(), _sem_senhas(cache))


def _sem_senhas(cache: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in cache.items() if k != "dispositivos"}
    movs = cache.get("mov")
    if isinstance(movs, dict):
        out["mov"] = {}
        for chave, item in movs.items():
            det = item.get("detalhe") if isinstance(item, dict) else None
            if isinstance(det, dict) and det.get("dispositivo"):
                item = {**item, "detalhe": {k: v for k, v in det.items() if k != "dispositivo"}}
            out["mov"][chave] = item
    return out


# ── leitura ─────────────────────────────────────────────────────────────
def _corta(valor: Any, limite: int) -> str:
    return " ".join(str(valor or "").split())[:limite]


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _valor(item: dict[str, Any]) -> float:
    try:
        return round(float(item.get("valor_final") or item.get("valor") or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _quantidade(item: dict[str, Any]) -> float:
    """How many of the item the OS has (a lojista OS brings 3 phones on one service line)."""
    try:
        q = round(float(item.get("quantidade") or 1), 3)
    except (TypeError, ValueError):
        return 1.0
    return q if 0 < q <= 10_000 else 1.0


def _item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "nome": _corta(item.get("nome"), LIMITES["item_nome"]),
        "tipo": "servico" if mov.e_servico(item) else "produto",
        "grupo": _corta(item.get("nome_item_grupo"), LIMITES["item_grupo"]),
        "valor": _valor(item),
        "quantidade": _quantidade(item),
    }


def os_da_leitura(client: SimpllisClient, record: dict[str, Any], det: dict[str, Any],
                  cache: dict[str, Any], conhecidos: set[str] | None = None,
                  inteiras: str = "") -> dict[str, Any]:
    """One OS in the bridge format. Only an open OS (a quote) carries ``dispositivo``, the device
    fields with the passcode, for the "i" in Preço Certo's Bancada (owner's choice, 22/12/2026).

    ``conhecidos``: starts of the comment lines the bridge wrote on this OS (its journal), so a line
    the seller typed in the same shape stays in ``defeito``; ``inteiras``, the comment lines it knows
    in full (``comentarios.inteiras_do_diario``), so what the seller wrote on one of the bridge's
    lines stays too.
    """
    os_ = ordens.montar(client, record, det, cache)
    status = mov.status_nome(record)
    try:
        valor = round(float(os_.valor or 0), 2)
    except (TypeError, ValueError):
        valor = 0.0
    out = {
        "id": str(record.get("id_movimento")),
        "numero": str(record.get("codigo_movimento")),
        "status": status,
        "entrada": _iso(os_.entrada),
        "pagaEm": _iso(os_.concluida_em) if status == "venda" else None,
        "prazo": _iso(os_.prazo),
        "atualizadaEm": _iso(os_.atualizada_em),
        "valor": valor,
        "cliente": _corta(os_.cliente, LIMITES["cliente"]),
        "telefone": _corta(os_.telefone, LIMITES["telefone"]),
        "aparelho": _corta(os_.aparelho, LIMITES["aparelho"]),
        # The technician's comments already live in Preço Certo: only what the seller wrote.
        "defeito": _corta(comentarios.sem_bloco(os_.defeito or "", conhecidos, inteiras), LIMITES["defeito"]),
        "vendedor": _corta(record.get("vendedor_nome"), LIMITES["vendedor"]),
        "itens": [_item(i) for i in (det.get("itens") or [])][:MAX_ITENS],
    }
    if status == "orcamento":
        disp = [{"nome": _corta(a.get("nome"), LIMITES["dispositivo_nome"]),
                 "valor": str(a.get("valor") or "")[:LIMITES["dispositivo_valor"]]}
                for a in ordens.dispositivo(client, record, det, cache)][:MAX_DISPOSITIVO]
        if disp:
            out["dispositivo"] = disp
    return out


def nao_e_os(record: dict[str, Any]) -> dict[str, Any]:
    """A movimento that is not an OS (no service, or deleted in Simpllis), with no customer data.

    Preço Certo marks it out if it was an OS before (e.g. an old OS paid today and then undone);
    if it never was, nothing is stored.
    """
    entrada = parse_datetime(record.get("data_hora_cadastro"))
    return {
        "id": str(record.get("id_movimento")),
        "numero": str(record.get("codigo_movimento")),
        "status": "venda" if mov.status_nome(record) == "venda" else "orcamento",
        "entrada": _iso(entrada),
        "valor": 0,
        "itens": [],
    }


def e_os(item_da_leitura: dict[str, Any]) -> bool:
    return any(i["tipo"] == "servico" for i in item_da_leitura["itens"])


def _agora() -> datetime:
    return datetime.now(DEFAULT_TZ)


def montar_leitura(client: SimpllisClient, cache: dict[str, Any] | None = None, dias: int = JANELA_DIAS,
                   hoje: date | None = None, observacoes: dict[str, str] | None = None,
                   diario_comentarios: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Every OS of the last ``dias`` days (open and paid) plus the ones paid today.

    Raises ``AuthRequired`` when Simpllis asks for a login. Each movimento's
    detail is fetched once and kept in ``cache`` until Simpllis reports a change.
    ``observacoes`` (when given) gets the notes of each OS, as Simpllis has them
    now, for the comments (``core/comentarios.py``); they never go to Preço Certo.
    ``diario_comentarios``: the comments journal (which lines in the notes the bridge wrote).
    """
    cache = cache if cache is not None else {}
    hoje = hoje or _agora().date()
    desde = hoje - timedelta(days=dias)
    registros = mov.listar(client, desde, hoje, tipo="tudo")
    # A venda paga hoje de um orçamento antigo também entra (o Simpllis a lista pela data da venda,
    # mas a lista de vendas do dia garante).
    registros += mov.listar(client, hoje, hoje, tipo="vendas")
    vistos: dict[str, dict[str, Any]] = {}
    abertas: set[str] = set()  # open OS: the only ones whose device passcode stays in the cache
    clientes: set[str] = set()
    for r in registros:
        chave = str(r.get("id_movimento"))
        if chave in vistos:
            continue
        if not mov.ativo(r) or mov.status_nome(r) not in ("orcamento", "venda"):
            vistos[chave] = nao_e_os(r)
            continue
        det = ordens.detalhe_cacheado(client, r, cache)
        if not mov.tem_servico(det.get("itens") or []):
            vistos[chave] = nao_e_os(r)
            continue
        if mov.status_nome(r) == "orcamento":
            abertas.add(chave)
            if r.get("id_pessoa"):
                clientes.add(str(r.get("id_pessoa")))
        d = (diario_comentarios or {}).get(chave)
        vistos[chave] = os_da_leitura(client, r, det, cache,
                                      comentarios.conhecidos_do_diario(d) if d else None,
                                      comentarios.inteiras_do_diario(d))
        if observacoes is not None:
            observacoes[chave] = str(r.get("observacao") or "")
    _poda_cache(cache, {str(r.get("id_movimento")) for r in registros}, abertas, clientes)
    return {
        "formato": FORMATO,
        "situacao": "ok",
        "geradoEm": datetime.now(timezone.utc).isoformat(),
        "desde": desde.isoformat(),
        "os": list(vistos.values()),
    }


def _poda_cache(cache: dict[str, Any], vivos: set[str], abertas: set[str] | None = None,
                clientes_abertos: set[str] | None = None) -> None:
    """Forget details of movimentos that left the window (keeps the cache file small). The device
    passcode stays only on open OS: paid, deleted, cancelled or without a service, it is dropped
    from the cached detail, and so are the passcodes of customers with no open OS (their devices
    stay in ``pessoa``, without passcodes, to name the device without asking Simpllis again)."""
    movs = cache.get("mov")
    if isinstance(movs, dict):
        for chave in [k for k in movs if k not in vivos]:
            movs.pop(chave, None)
        for chave, item in movs.items():
            det = item.get("detalhe") if isinstance(item, dict) else None
            if abertas is not None and chave not in abertas and isinstance(det, dict) and det.get("dispositivo"):
                det["dispositivo"] = []
    devs = cache.get("dispositivos")
    if clientes_abertos is not None and isinstance(devs, dict):
        for pid in [p for p in devs if p not in clientes_abertos]:
            devs.pop(pid, None)


def aviso(situacao: str) -> dict[str, Any]:
    return {"formato": FORMATO, "situacao": situacao, "geradoEm": datetime.now(timezone.utc).isoformat()}


# ── envio ───────────────────────────────────────────────────────────────
def _resposta(resp: httpx.Response) -> dict[str, Any]:
    if resp.status_code == 200:
        try:
            return resp.json()
        except ValueError:
            return {"ok": True}
    if resp.status_code == 401:
        raise PonteErro("A chave da ponte não vale mais. Gere outra no Preço Certo (Operação → Ponte do "
                        "Simpllis) e rode: cli-anything-simpllis ponte ligar <chave>")
    if resp.status_code == 404:
        raise PonteErro("A ponte está desligada no Preço Certo (Operação → Ponte do Simpllis).")
    if resp.status_code == 400:
        raise PonteErro("O Preço Certo recusou a leitura (formato). Atualize a ponte.")
    raise SimpllisError(f"Preço Certo respondeu {resp.status_code}.")


def enviar(chave: Chave, corpo: dict[str, Any], transport: httpx.BaseTransport | None = None,
           timeout: float = 30.0) -> dict[str, Any]:
    with httpx.Client(transport=transport, timeout=timeout) as http:
        resp = http.post(chave.url, json=corpo, headers={"Authorization": "Bearer " + chave.segredo})
    return _resposta(resp)


def conferir(chave: Chave, transport: httpx.BaseTransport | None = None) -> None:
    """GET with the key: Preço Certo says if it is valid (nothing is written)."""
    with httpx.Client(transport=transport, timeout=20.0) as http:
        resp = http.get(chave.url, headers={"Authorization": "Bearer " + chave.segredo})
    _resposta(resp)


# ── ciclo ───────────────────────────────────────────────────────────────
class _Batimento(threading.Thread):
    """While someone logs into Simpllis, keep telling Preço Certo "login" every minute."""

    def __init__(self, chave: Chave, intervalo: float, transport: httpx.BaseTransport | None = None):
        super().__init__(daemon=True)
        self.chave, self.intervalo, self.transport = chave, intervalo, transport
        self.parar = threading.Event()

    def run(self) -> None:
        while not self.parar.wait(self.intervalo):
            try:
                enviar(self.chave, aviso("login"), transport=self.transport)
            except Exception:  # noqa: BLE001 - best effort heartbeat
                pass


def ciclo(chave: Chave, cache: dict[str, Any], *, entrar: Callable[[], Any] | None = None,
          pedir_login: Callable[[str], bool] | None = None,
          log: Callable[[str], None] = print, intervalo: float = INTERVALO_S,
          client_factory: Callable[[], SimpllisClient] | None = None,
          transport: httpx.BaseTransport | None = None) -> str:
    """One round: read Simpllis and send. Returns "ok", "login" or "erro".

    ``entrar`` opens the browser for a person to log in (blocks until done).
    ``pedir_login`` gets the Bancada's "Entrar no Simpllis" (``entrar`` in Preço Certo's answer)
    and opens the login window without blocking; True when it opened one.
    Raises ``PonteErro`` when the key no longer works or the bridge is off.
    """
    client = (client_factory or (lambda: SimpllisClient(auto_login=False)))()
    try:
        return _ciclo(client, chave, cache, entrar=entrar, pedir_login=pedir_login, log=log,
                      intervalo=intervalo, transport=transport)
    finally:
        client.close()


def _ciclo(client: SimpllisClient, chave: Chave, cache: dict[str, Any], *, entrar: Callable[[], Any] | None,
           pedir_login: Callable[[str], bool] | None, log: Callable[[str], None], intervalo: float,
           transport: httpx.BaseTransport | None) -> str:
    hora = _agora().strftime("%H:%M")
    observacoes: dict[str, str] = {}
    diario = comentarios.carregar_diario()
    try:
        outra = sessao.empresa(getattr(client, "session", None))
        if outra is not None and outra != config.empresa():
            # Never read another store's OS: a login from elsewhere counts as no login.
            log(f"{hora} O login guardado é de outra empresa ({outra}).")
            raise AuthRequired("login de outra empresa")
        leitura = montar_leitura(client, cache=cache, observacoes=observacoes, diario_comentarios=diario)
    except AuthRequired:
        try:
            enviar(chave, aviso("login"), transport=transport)
        except (httpx.HTTPError, SimpllisError):
            pass  # Preço Certo out for now: the login window opens all the same
        if entrar is None:
            log(f"{hora} O Simpllis pediu login. Entre no Simpllis neste computador.")
            return "login"
        log(f"{hora} O Simpllis pediu login. Entre no Simpllis na janela do navegador que abriu.")
        batimento = _Batimento(chave, intervalo, transport)
        batimento.start()
        try:
            if entrar() is not False:
                log(_agora().strftime("%H:%M") + " Login feito. Voltando a ler o Simpllis.")
        except Exception as exc:  # noqa: BLE001 - window closed, browser missing…
            log(f"{hora} O login não terminou ({exc}). Tento de novo em instantes.")
        finally:
            batimento.parar.set()
            # An old "login" still on its way must not land after the next good reading (the TV
            # would show the login as gone for up to a minute).
            batimento.join(timeout=65.0)
        return "login"
    except (httpx.HTTPError, SimpllisError) as exc:
        log(f"{hora} Não consegui ler o Simpllis ({exc}).")
        try:
            enviar(chave, aviso("erro"), transport=transport)
        except (httpx.HTTPError, SimpllisError):
            pass
        return "erro"
    leitura["loginDesde"], leitura["loginVence"] = sessao.validade(getattr(client, "session", None))
    try:
        resposta = enviar(chave, leitura, transport=transport)
    except (httpx.HTTPError, SimpllisError) as exc:
        log(f"{hora} Li {len(leitura['os'])} OS, mas não consegui mandar ao Preço Certo ({exc}).")
        return "erro"
    os_ = [o for o in leitura["os"] if e_os(o)]
    abertas = sum(1 for o in os_ if o["status"] == "orcamento")
    log(f"{hora} {len(os_)} OS enviadas ao Preço Certo ({abertas} abertas).")
    pedido = resposta.get("entrar") if isinstance(resposta, dict) else None
    if pedido and isinstance(pedido, str) and pedir_login is not None and pedir_login(pedido):
        log(f"{hora} Pediram o login do Simpllis na Bancada: entre no Simpllis na janela do navegador "
            "que abriu, com o login da assistência (marque “Não sou um robô” e toque em Entrar).")
    _fotos(client, chave, log=log, transport=transport, hora=hora)
    _comentarios(client, chave, observacoes, diario, log=log, transport=transport, hora=hora)
    return "ok"


def _fotos(client: SimpllisClient, chave: Chave, *, log: Callable[[str], None],
           transport: httpx.BaseTransport | None, hora: str) -> None:
    """Photos taken on the Bancada go to Simpllis; a failure here never spoils the reading."""
    try:
        conta = fotos.ciclo(chave.url, chave.segredo, client, fotos.carregar_diario(), transport=transport,
                            download=transport, log=lambda m: log(f"{hora} {m}"))
    except (httpx.HTTPError, SimpllisError, ValueError) as exc:
        log(f"{hora} Fotos: não consegui falar com o Preço Certo ({exc}). Tento no próximo minuto.")
        return
    texto = fotos.resumo(conta)
    if texto:
        log(f"{hora} Fotos: {texto}.")


def _comentarios(client: SimpllisClient, chave: Chave, observacoes: dict[str, str],
                 diario: dict[str, dict[str, Any]], *, log: Callable[[str], None],
                 transport: httpx.BaseTransport | None, hora: str) -> None:
    """Comments written on the Bancada go to the OS notes; a failure here never spoils the reading."""
    try:
        conta = comentarios.ciclo(chave.url, chave.segredo, client, observacoes, diario,
                                  transport=transport, log=lambda m: log(f"{hora} {m}"))
    except (httpx.HTTPError, SimpllisError, ValueError) as exc:
        log(f"{hora} Comentários: não consegui falar com o Preço Certo ({exc}). Tento no próximo minuto.")
        return
    texto = comentarios.resumo(conta)
    if texto:
        log(f"{hora} Comentários: {texto}.")


# A window opened by a tap lives as long as the tap on Preço Certo (10 minutes): then a new tap
# opens a new one, in front, instead of a forgotten window (maybe behind the TV) taking every tap.
JANELA_DO_TOQUE_S = 600.0


def _problema_do_login(snap: dict[str, Any], *, estrito: bool = True) -> str | None:
    """Why the window's login can't replace the saved one (None: it can). Never a login in another
    company (the bridge would read another store's OS). With ``estrito`` (the saved login still
    works), only a new, valid login: made after the saved one and not run out, never a worse
    session over one that works; without it (the saved login is already dead), any other login."""
    if sessao.token(snap) is None:  # left the login page without logging in
        return "A janela do Simpllis fechou sem o login novo"
    agora = sessao.empresa(snap)
    if agora is not None and agora != config.empresa():
        return (f"O login foi feito em outra empresa ({agora}); a ponte lê a empresa {config.empresa()}: "
                "entre com o login da assistência")
    iat, exp = sessao.instantes(snap)
    try:
        atual = sessao.instantes(sessao.load())[0]
    except Exception:  # noqa: BLE001 - a broken session.json: the new login is better
        atual = None
    # The same token as the saved one (or older) is not a new login, whatever the PC clock says.
    if atual is not None and (iat is None or iat <= atual):
        return "A janela do Simpllis fechou sem o login novo"
    if estrito and (iat is None or exp is None or exp <= time.time()):
        return "A janela do Simpllis fechou sem o login novo"
    return None


class JanelaDeLogin:
    """The Simpllis login window on the store PC, one at a time.

    ``pedir`` opens it in the background when someone taps "Entrar no Simpllis" on the Bancada
    (once per tap, for up to 10 minutes; the reading goes on meanwhile with the login that still
    works). ``esperar`` is for when the login is gone and nothing can be read until someone logs
    in: it waits for the window already open, or opens one. The new login is saved between rounds
    (``aplicar``), never in the middle of one, so a round still running with the old login cannot
    write it back over the new one.
    """

    def __init__(self, abrir: Callable[..., dict[str, Any]], log: Callable[[str], None] = print):
        self._abrir = abrir
        self._log = log
        self._trava = threading.Lock()
        self._janela: threading.Thread | None = None
        self._ultimo_pedido: str | None = None
        # Taps that came while the window was open: answered by it if its login is good.
        self._junto: set[str] = set()
        # Taps answered by the login of the last window (Preço Certo may still send one until it
        # gets a reading with the new login).
        self._atendidos: set[str] = set()
        self._pronto: dict[str, Any] | None = None
        self.acordar = threading.Event()

    def aberta(self) -> bool:
        return self._janela is not None and self._janela.is_alive()

    def pedir(self, pedido: str) -> bool:
        with self._trava:
            if pedido == self._ultimo_pedido or pedido in self._atendidos:
                return False
            if self._pronto is not None:
                # A new login waits to be saved: this tap is answered (the reading that brought it
                # still had the old login).
                self._atendidos.add(pedido)
                return False
            if self.aberta():
                self._junto.add(pedido)
                return False
            # Preço Certo keeps only the last tap, so the older ones never come back.
            self._ultimo_pedido = pedido
            self._junto = set()
            self._atendidos = set()
            self._janela = threading.Thread(target=self._em_segundo_plano, daemon=True)
            self._janela.start()
            return True

    def _em_segundo_plano(self) -> None:
        hora = lambda: _agora().strftime("%H:%M ")  # noqa: E731
        inicio = time.monotonic()
        try:
            snap = self._abrir(renovar=True, salvar=False, timeout_ms=int(JANELA_DO_TOQUE_S * 1000))
        except Exception as exc:  # noqa: BLE001 - window closed, timed out, browser missing…
            if time.monotonic() - inicio >= JANELA_DO_TOQUE_S:
                self._log(hora() + "A janela do Simpllis ficou 10 minutos sem login e fechou. Para tentar "
                          "de novo, toque em Entrar no Simpllis na Bancada.")
            else:
                self._log(hora() + f"A janela do Simpllis fechou sem login ({exc}). Para tentar de novo, "
                          "espere um minuto e toque em Entrar no Simpllis na Bancada.")
            return
        problema = _problema_do_login(snap)
        if problema:
            self._log(hora() + problema + "; sigo com o login de antes. Para tentar de novo, espere um "
                      "minuto e toque em Entrar no Simpllis na Bancada.")
            return
        with self._trava:
            self._pronto = snap
            self._atendidos |= self._junto
            self._junto = set()
        self.acordar.set()

    def aplicar(self) -> bool:
        """Saves the login made in the window, if there is a new one (between rounds). A failed
        save keeps it for the next round."""
        with self._trava:
            snap = self._pronto
        if snap is None:
            return False
        sessao.save(snap)
        with self._trava:
            if self._pronto is snap:
                self._pronto = None
        self._log(_agora().strftime("%H:%M ") + "Login do Simpllis renovado. Voltando a ler o Simpllis.")
        return True

    def esperar(self) -> bool:
        """True when a new login is saved (False: the window's login was refused)."""
        janela = self._janela
        while janela is not None and janela.is_alive():
            janela.join(1.0)  # in slices: Ctrl+C on Windows can't break a wait without a timeout
        if self.aplicar():
            return True
        # The saved login no longer works: the window logs the profile out of Simpllis too, so a
        # dead cookie there can't pass for a login; any login in the store's company will do.
        snap = self._abrir(renovar=True, salvar=False)
        problema = _problema_do_login(snap, estrito=False)
        if problema:
            self._log(_agora().strftime("%H:%M ") + problema + ".")
            return False
        with self._trava:
            self._pronto = snap
        return self.aplicar()

    def dormir(self, segundos: float) -> None:
        """Waits for the next round; a login just made wakes it up sooner."""
        fim = time.monotonic() + segundos
        while (falta := fim - time.monotonic()) > 0:
            if self.acordar.wait(min(1.0, falta)):  # in slices, for Ctrl+C on Windows
                self.acordar.clear()
                return


TRAVA_ESPERA_S = 30.0


def arquivo_trava() -> Path:
    return config.home() / "ponte.lock"


def arquivo_pid() -> Path:
    """The running bridge's process and the one that started it (the Startup window), for
    ``parar``."""
    return config.home() / "ponte.pid"


def _travar(caminho: Path):
    """Takes the one-bridge-per-computer lock; returns the open file (held while it stays open,
    released by the system when the process ends) or None when another bridge holds it.

    Two bridges at once would each send the same photo to Simpllis (the journal in ``fotos.py``
    has no lock on Windows), and the installer used to open a new window without closing the old.
    """
    arquivo = open(caminho, "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            arquivo.seek(0)
            msvcrt.locking(arquivo.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(arquivo.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        arquivo.close()
        return None
    return arquivo


def rodar(*, intervalo: float = INTERVALO_S, abrir_navegador: bool = True, uma_vez: bool = False,
          log: Callable[[str], None] = print) -> None:
    """The bridge loop (Ctrl+C to stop). Only one runs per computer: a second one waits."""
    chave = carregar_chave()
    cache = carregar_cache()
    caminho = arquivo_trava()
    trava = _travar(caminho)
    if trava is None:
        if uma_vez:
            raise PonteErro("Outra ponte já está rodando neste computador; feche ela antes.")
        log("Outra ponte já está rodando neste computador; espero ela fechar (para trocar agora, "
            "feche a janela dela ou reinicie o computador).")
        while trava is None:
            time.sleep(TRAVA_ESPERA_S)
            trava = _travar(caminho)
    try:
        try:
            arquivo_pid().write_text(f"{os.getpid()} {os.getppid()}\n", encoding="ascii")
        except OSError:
            pass
        _rodar(chave, cache, intervalo=intervalo, abrir_navegador=abrir_navegador, uma_vez=uma_vez,
               log=log)
    finally:
        try:
            arquivo_pid().unlink()
        except OSError:
            pass
        trava.close()


def _matar(pid: int, pai: int) -> None:
    """Closes the bridge's process tree and, when it is a command window (the Startup loop), the
    window that would open it again."""
    if os.name == "nt":
        import subprocess

        subprocess.run(["taskkill", "/F", "/T", "/FI", f"PID eq {pai}", "/FI", "IMAGENAME eq cmd.exe"],
                       capture_output=True, check=False)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
    else:
        import signal

        os.kill(pid, signal.SIGTERM)


def parar(*, espera_s: float = 15.0, log: Callable[[str], None] = print) -> bool:
    """Closes the bridge running on this computer (the installer runs this before opening the new
    one). False when none was running. Only touches the processes named in ``ponte.pid`` while the
    lock is held (so a file left by a bridge that died is never used)."""
    caminho = arquivo_trava()
    trava = _travar(caminho)
    if trava is not None:
        trava.close()
        return False
    try:
        pid, pai = (int(x) for x in arquivo_pid().read_text(encoding="ascii").split()[:2])
    except (OSError, ValueError):
        log("Outra ponte está rodando, mas não sei qual: feche a janela dela.")
        return True
    proprios = {os.getpid(), os.getppid()}
    if pid in proprios:
        return True
    _matar(pid, 0 if pai in proprios else pai)
    fim = time.monotonic() + espera_s
    while time.monotonic() < fim:
        time.sleep(0.5)
        trava = _travar(caminho)
        if trava is not None:
            trava.close()
            log("A ponte antiga foi fechada.")
            return True
    log("A ponte antiga não fechou; feche a janela dela ou reinicie o computador.")
    return True


def _rodar(chave, cache, *, intervalo: float, abrir_navegador: bool, uma_vez: bool,
           log: Callable[[str], None]) -> None:
    janela = None
    if abrir_navegador:
        from ..utils import browser_backend

        janela = JanelaDeLogin(browser_backend.entrar_manual, log=log)

    log("Ponte do Simpllis ligada. Deixe esta janela aberta (pode minimizar).")
    while True:
        inicio = time.monotonic()
        # A key changed with "ponte ligar" (or by the installer) counts from the next round.
        try:
            chave = carregar_chave()
        except PonteErro:
            pass
        if janela is not None:
            try:
                janela.aplicar()
            except Exception as exc:  # noqa: BLE001 - the login waits for the next round
                log(_agora().strftime("%H:%M ") + f"Não consegui gravar o login novo ({exc}); "
                    "tento na próxima volta.")
        try:
            ciclo(chave, cache, entrar=janela.esperar if janela else None,
                  pedir_login=janela.pedir if janela and not uma_vez else None, log=log, intervalo=intervalo)
        except PonteErro as exc:
            log(_agora().strftime("%H:%M ") + str(exc))
        except (httpx.HTTPError, SimpllisError) as exc:
            log(_agora().strftime("%H:%M ") + f"Sem conexão com o Preço Certo ({exc}).")
        except Exception as exc:  # noqa: BLE001 - the bridge never stops by itself
            log(_agora().strftime("%H:%M ") + f"Erro inesperado ({exc!r}). Tento de novo em instantes.")
        try:
            salvar_cache(cache)
        except OSError as exc:  # a locked file on Windows: the cache is only a shortcut
            log(_agora().strftime("%H:%M ") + f"Não consegui gravar o cache da ponte ({exc}).")
        if uma_vez:
            return
        espera = max(5.0, intervalo - (time.monotonic() - inicio))
        if janela is not None:
            janela.dormir(espera)
        else:
            time.sleep(espera)
