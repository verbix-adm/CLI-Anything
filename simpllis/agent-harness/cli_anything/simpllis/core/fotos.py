"""Fotos das OS: Preço Certo → Simpllis (imagens da venda).

The technician takes the photo on the Preço Certo Bancada (owner's request,
17/12/2026). Every minute, after sending the reading, the bridge asks Preço
Certo which photos to put into Simpllis (``GET /api/assistencia/ponte/fotos``,
same key as the reading), downloads each one, uploads it to the OS like the
Simpllis page does ("Imagens da venda": ``insereFotoMovimento``, one at a
time) and tells Preço Certo what happened (``POST`` on the same route). It
also removes from Simpllis the photos deleted in Preço Certo
(``removeFotoMovimento``). These are the only things the bridge writes in
Simpllis.

A local journal (``ponte-fotos.json``) remembers each photo already uploaded
until Preço Certo hears about it, so a lost answer never uploads it twice.
Before each upload the journal also keeps the names of the photos the sale
already had: when Simpllis gives no clear answer (timeout, a 5xx, an answer
without the photo name), the bridge lists the sale again (``fotosMovimento``)
and adopts the one new photo of the same size instead of uploading it again. A
slow upload can show up later, so it keeps looking for ten minutes before
uploading that photo again (at once only when the upload never reached
Simpllis); meanwhile no other photo goes to that sale, so the new photos there
stay telling.
The contract is documented in Preço Certo ``docs/ASSISTENCIA.md``.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from ..utils import config
from ..utils.session import _load_json_or_backup, _locked_save_json
from ..utils.simpllis_backend import AuthRequired, SimpllisClient, SimpllisError, SimpllisHTTPError

INSERE_PATH = "/v1/movimento/insereFotoMovimento"
REMOVE_PATH = "/v1/movimento/removeFotoMovimento"
FOTOS_PATH = "/v1/movimento/fotosMovimento"
# A photo whose upload could not be checked for this long is given up (it goes again if still asked).
DUVIDA_DIAS = 2
# An upload without a clear answer that is not in the sale yet may still be on its way: it goes again
# only after this long without showing up.
DUVIDA_ESPERA = timedelta(minutes=10)
# Preço Certo only keeps photos already shrunk by the phone (≤ 2.5 MB); the bucket refuses > 5 MB.
MAX_BYTES = 5_242_880
MAX_RESULTADOS = 50


def url_fotos(url_ponte: str) -> str:
    """``…/api/assistencia/ponte`` → ``…/api/assistencia/ponte/fotos``."""
    return url_ponte.rstrip("/") + "/fotos"


def arquivo_diario() -> Path:
    return config.home() / "ponte-fotos.json"


def _entrada_valida(v: Any) -> bool:
    """``{movimento, foto}``: in Simpllis, Preço Certo still to hear it. ``{movimento, antes, bytes,
    desde}``: uploaded without a clear answer, to be checked against the sale's photos."""
    if not isinstance(v, dict) or not isinstance(v.get("movimento"), str):
        return False
    if isinstance(v.get("foto"), str):
        return True
    return (isinstance(v.get("antes"), list) and all(isinstance(n, str) for n in v["antes"])
            and isinstance(v.get("bytes"), int) and isinstance(v.get("desde"), str))


def carregar_diario() -> dict[str, dict[str, Any]]:
    try:
        dados = _load_json_or_backup(arquivo_diario())
    except (OSError, ValueError):
        return {}
    if not isinstance(dados, dict):
        return {}
    return {str(k): v for k, v in dados.items() if _entrada_valida(v)}


def salvar_diario(diario: dict[str, dict[str, Any]]) -> None:
    _locked_save_json(arquivo_diario(), diario, backup=True)


def _confirmada(d: dict[str, Any]) -> bool:
    return isinstance(d.get("foto"), str)


def _url_segura(url: str) -> bool:
    return url.startswith("https://") or url.startswith("http://127.0.0.1") or url.startswith("http://localhost")


# ── Preço Certo ─────────────────────────────────────────────────────────
def pedir(url_ponte: str, segredo: str, transport: httpx.BaseTransport | None = None) -> dict[str, Any] | None:
    """What to do now. ``None`` when Preço Certo has no photos route (older version) or the bridge is off."""
    with httpx.Client(transport=transport, timeout=30.0) as http:
        resp = http.get(url_fotos(url_ponte), headers={"Authorization": "Bearer " + segredo})
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise SimpllisError(f"Preço Certo respondeu {resp.status_code} às fotos.")
    dados = resp.json()
    return dados if isinstance(dados, dict) else None


def contar(url_ponte: str, segredo: str, resultados: list[dict[str, Any]],
           transport: httpx.BaseTransport | None = None) -> None:
    for i in range(0, len(resultados), MAX_RESULTADOS):
        with httpx.Client(transport=transport, timeout=30.0) as http:
            resp = http.post(url_fotos(url_ponte), json={"resultados": resultados[i:i + MAX_RESULTADOS]},
                             headers={"Authorization": "Bearer " + segredo})
        if resp.status_code != 200:
            raise SimpllisError(f"Preço Certo respondeu {resp.status_code} ao resultado das fotos.")


def baixar(url: str, transport: httpx.BaseTransport | None = None) -> bytes:
    """The photo (JPEG) from the short-lived link Preço Certo gave."""
    if not _url_segura(url):
        raise SimpllisError("link da foto fora do Preço Certo")
    with httpx.Client(transport=transport, timeout=60.0) as http:
        with http.stream("GET", url) as resp:
            if resp.status_code != 200:
                raise SimpllisError(f"não baixou a foto (HTTP {resp.status_code})")
            partes: list[bytes] = []
            total = 0
            for parte in resp.iter_bytes():
                total += len(parte)
                if total > MAX_BYTES:
                    raise SimpllisError("foto grande demais")
                partes.append(parte)
    conteudo = b"".join(partes)
    if conteudo[:3] != b"\xff\xd8\xff":
        raise SimpllisError("o arquivo baixado não é uma foto")
    return conteudo


# ── Simpllis ────────────────────────────────────────────────────────────
def _nome_da_foto(resposta: Any) -> str:
    """Simpllis answers the photo it saved (an object, or a one-item list) with its ``foto`` name."""
    if isinstance(resposta, list) and resposta:
        resposta = resposta[0]
    if isinstance(resposta, dict) and isinstance(resposta.get("retorno"), (dict, list)):
        return _nome_da_foto(resposta["retorno"])
    nome = resposta.get("foto") if isinstance(resposta, dict) else None
    if not isinstance(nome, str) or not nome.strip():
        raise SimpllisError("o Simpllis não disse o nome da foto")
    return nome.strip()


def por_no_simpllis(client: SimpllisClient, movimento: str, nome_arquivo: str, conteudo: bytes) -> str:
    """Upload like the "Imagens da venda" window (multipart ``id_movimento`` + ``file``)."""
    resposta = client.request("POST", INSERE_PATH, data={"id_movimento": movimento},
                              files={"file": (nome_arquivo, conteudo, "image/jpeg")})
    return _nome_da_foto(resposta)


class Duvida(SimpllisError):
    """The sale got more than one new photo that could be this one: no way to tell which."""


def fotos_da_venda(client: SimpllisClient, movimento: str) -> list[dict[str, Any]]:
    """The sale's photos, like the "Imagens da venda" window lists them (``foto`` name, ``tamanho``)."""
    dados = client.request("GET", FOTOS_PATH, params={"id_movimento": movimento})
    lista = dados.get("fotos") if isinstance(dados, dict) else None
    if not isinstance(lista, list):
        raise SimpllisError("o Simpllis não mostrou as fotos da venda")
    return [f for f in lista if isinstance(f, dict) and isinstance(f.get("foto"), str) and f["foto"].strip()]


def _tamanho(f: dict[str, Any]) -> int | None:
    try:
        return int(f.get("tamanho"))
    except (TypeError, ValueError):
        return None


def achar_nova(lista: list[dict[str, Any]], antes: list[str], tamanho: int) -> str | None:
    """The photo that appeared in the sale after ``antes`` with this size (Simpllis counts the file
    size), ``None`` when none did. Raises ``Duvida`` when more than one could be it.

    A new photo of another size is never taken for ours (it may be one someone put in from the
    Simpllis page, which a later delete in Preço Certo would then remove): at worst ours goes twice."""
    ja = set(antes)
    candidatas = [f["foto"].strip() for f in lista
                  if f["foto"].strip() not in ja and _tamanho(f) in (tamanho, None)]
    if len(candidatas) > 1:
        raise Duvida("apareceu mais de uma foto nova na venda; não sei qual é esta")
    return candidatas[0] if candidatas else None


def conferir(client: SimpllisClient, d: dict[str, Any]) -> str | None:
    """After an upload without a clear answer: the photo's name in the sale, ``None`` when it is not there."""
    return achar_nova(fotos_da_venda(client, d["movimento"]), d["antes"], d["bytes"])


def _idade(d: dict[str, Any], agora: datetime) -> timedelta | None:
    """How long ago the upload without a clear answer started (``None``: unreadable, treat as old)."""
    try:
        desde = datetime.fromisoformat(d["desde"])
    except (KeyError, TypeError, ValueError):
        return None
    if desde.tzinfo is None:
        desde = desde.replace(tzinfo=timezone.utc)
    return agora - desde


def _vencida(d: dict[str, Any], agora: datetime) -> bool:
    idade = _idade(d, agora)
    return idade is None or idade > timedelta(days=DUVIDA_DIAS)


def _esperou(d: dict[str, Any], agora: datetime) -> bool:
    idade = _idade(d, agora)
    return idade is None or idade >= DUVIDA_ESPERA


def _nao_chegou(exc: Exception) -> bool:
    """The upload surely did not leave a photo on the way: it never connected, or Simpllis answered
    (without the name) after saving, so the sale already shows it if it was saved."""
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    return isinstance(exc, SimpllisError) and not isinstance(exc, SimpllisHTTPError)


def tirar_do_simpllis(client: SimpllisClient, movimento: str, foto: str) -> None:
    """Remove like the page does (form ``id_movimento`` + ``foto``)."""
    client.request("POST", REMOVE_PATH, data={"id_movimento": movimento, "foto": foto})


def sem_espaco(exc: SimpllisHTTPError) -> bool:
    return exc.status == 422 and isinstance(exc.body, dict) and exc.body.get("motivo") == "limite_tamanho"


def _erro(exc: Exception) -> str:
    if isinstance(exc, SimpllisHTTPError):
        return f"Simpllis respondeu {exc.status}"
    return " ".join(str(exc).split())[:200] or exc.__class__.__name__


# ── ciclo ───────────────────────────────────────────────────────────────
def _rever_duvidas(client: SimpllisClient, diario: dict[str, dict[str, Any]], agora: datetime,
                   log: Callable[[str], None], salvar: Callable[[dict], None]) -> None:
    """Photos of earlier rounds uploaded without a clear answer: look at their sale. Found, it is
    reported as put in; still not there after ``DUVIDA_ESPERA``, it goes again if Preço Certo still
    asks; no answer, it waits."""
    for fid, d in list(diario.items()):
        if _confirmada(d):
            continue
        try:
            foto = conferir(client, d)
        except AuthRequired:
            raise
        except Duvida as exc:
            # Waiting does not help: more photos only make more candidates.
            log(f"Foto {fid[:8]}: {exc}; ela vai de novo.")
            diario.pop(fid, None)
            salvar(diario)
            continue
        except (httpx.HTTPError, SimpllisError):
            if _vencida(d, agora):
                diario.pop(fid, None)
                salvar(diario)
            continue
        if foto is None:
            if not _esperou(d, agora):
                continue  # a slow upload may still show up
            diario.pop(fid, None)
        else:
            diario[fid] = {"movimento": d["movimento"], "foto": foto}
        salvar(diario)


def ciclo(url_ponte: str, segredo: str, client: SimpllisClient, diario: dict[str, dict[str, Any]], *,
          transport: httpx.BaseTransport | None = None, download: httpx.BaseTransport | None = None,
          log: Callable[[str], None] = print, salvar: Callable[[dict], None] = salvar_diario,
          agora: datetime | None = None) -> dict[str, int]:
    """One round of photos. Returns how many were put in, refused, failed and removed.

    Stops at a Simpllis login (the reading cycle deals with it) after telling Preço Certo what was
    already done. Raises ``httpx.HTTPError``/``SimpllisError`` when Preço Certo cannot be reached.
    """
    lote = pedir(url_ponte, segredo, transport)
    conta = {"enviadas": 0, "sem_espaco": 0, "erros": 0, "removidas": 0}
    if lote is None:
        return conta
    agora = agora or datetime.now(timezone.utc)
    inicio = time.monotonic()
    resultados: list[dict[str, Any]] = []

    def erro(fid: str, texto: str) -> None:
        resultados.append({"id": fid, "resultado": "erro", "erro": texto})
        conta["erros"] += 1

    try:
        _rever_duvidas(client, diario, agora, log, salvar)
        for f in lote.get("enviar") or []:
            fid, movimento = str(f.get("id") or ""), str(f.get("movimento") or "")
            if not fid or not movimento.isdigit():
                continue
            # In Simpllis (Preço Certo just did not hear it), or still to be checked there.
            if fid in diario:
                continue
            # Another photo of this sale is still to be checked: this one would look like it.
            if any(not _confirmada(d) and d["movimento"] == movimento for d in diario.values()):
                continue
            try:
                conteudo = baixar(str(f.get("url") or ""), download)
                antes = [x["foto"].strip() for x in fotos_da_venda(client, movimento)]
            except AuthRequired:
                raise
            except (httpx.HTTPError, SimpllisError) as exc:
                erro(fid, _erro(exc))
                continue
            # Written before the upload: whatever happens next, a second upload first looks at the sale.
            # ``desde`` is this upload's time (a slow round may have started minutes ago): the ten
            # minutes of waiting count from it.
            desde = agora + timedelta(seconds=max(0.0, time.monotonic() - inicio))
            diario[fid] = {"movimento": movimento, "antes": antes, "bytes": len(conteudo),
                           "desde": desde.isoformat()}
            salvar(diario)
            nome = f"os-{f.get('numero') or movimento}-{fid[:8]}.jpg"
            try:
                foto = por_no_simpllis(client, movimento, nome, conteudo)
            except AuthRequired:
                raise
            except SimpllisHTTPError as exc:
                if exc.status >= 500:
                    foto = _depois_da_duvida(client, diario, fid, exc, erro, salvar)
                    if foto is None:
                        continue
                else:
                    diario.pop(fid, None)
                    salvar(diario)
                    if sem_espaco(exc):
                        resultados.append({"id": fid, "resultado": "sem_espaco"})
                        conta["sem_espaco"] += 1
                    else:
                        erro(fid, _erro(exc))
                    continue
            except (httpx.HTTPError, SimpllisError) as exc:
                foto = _depois_da_duvida(client, diario, fid, exc, erro, salvar)
                if foto is None:
                    continue
            diario[fid] = {"movimento": movimento, "foto": foto}
            salvar(diario)
            conta["enviadas"] += 1
        for r in lote.get("remover") or []:
            rid, movimento, foto = str(r.get("id") or ""), str(r.get("movimento") or ""), str(r.get("foto") or "")
            if not rid or not movimento.isdigit() or not foto:
                continue
            try:
                tirar_do_simpllis(client, movimento, foto)
            except AuthRequired:
                raise
            except (httpx.HTTPError, SimpllisError) as exc:
                resultados.append({"id": rid, "resultado": "erro", "erro": _erro(exc)})
                conta["erros"] += 1
                continue
            resultados.append({"id": rid, "resultado": "removida"})
            conta["removidas"] += 1
    except AuthRequired:
        log("O Simpllis pediu login no meio das fotos; elas seguem depois do login.")
    # Every photo in the journal known to be in Simpllis goes again: repeating is harmless for Preço
    # Certo, and a photo deleted there while it was being uploaded comes back to be removed from Simpllis.
    reportadas = [fid for fid, d in diario.items() if _confirmada(d)]
    enviadas = [{"id": fid, "resultado": "enviada", "movimento": diario[fid]["movimento"],
                 "foto": diario[fid]["foto"]} for fid in reportadas]
    if enviadas or resultados:
        contar(url_ponte, segredo, enviadas + resultados, transport)
        for fid in reportadas:
            diario.pop(fid, None)
        salvar(diario)
    return conta


def _depois_da_duvida(client: SimpllisClient, diario: dict[str, dict[str, Any]], fid: str, exc: Exception,
                      erro: Callable[[str, str], None], salvar: Callable[[dict], None]) -> str | None:
    """The upload got no clear answer: the photo's name when the sale has it now. Otherwise ``None``
    after counting the error: not there and the upload surely did not reach Simpllis (or answered
    after saving), the journal forgets it (it goes again); otherwise it stays to be checked in the
    next rounds (no second upload meanwhile, see ``_rever_duvidas``)."""
    try:
        foto = conferir(client, diario[fid])
    except AuthRequired:
        raise
    except Duvida as duvida:
        foto = None
        exc = duvida
    except (httpx.HTTPError, SimpllisError):
        erro(fid, _erro(exc) + "; confiro no Simpllis antes de mandar de novo")
        return None
    if foto is None:
        if isinstance(exc, Duvida) or _nao_chegou(exc):
            diario.pop(fid, None)
            salvar(diario)
            erro(fid, _erro(exc))
        else:
            erro(fid, _erro(exc) + "; confiro no Simpllis antes de mandar de novo")
    return foto


def resumo(conta: dict[str, int]) -> str:
    partes = []
    if conta["enviadas"]:
        partes.append(f"{conta['enviadas']} foto(s) postas no Simpllis")
    if conta["removidas"]:
        partes.append(f"{conta['removidas']} tirada(s) do Simpllis")
    if conta["sem_espaco"]:
        partes.append(f"{conta['sem_espaco']} sem espaço na venda do Simpllis")
    if conta["erros"]:
        partes.append(f"{conta['erros']} com erro (tento de novo)")
    return "; ".join(partes)
