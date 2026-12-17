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
The contract is documented in Preço Certo ``docs/ASSISTENCIA.md``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import httpx

from ..utils import config
from ..utils.session import _locked_save_json
from ..utils.simpllis_backend import AuthRequired, SimpllisClient, SimpllisError, SimpllisHTTPError

INSERE_PATH = "/v1/movimento/insereFotoMovimento"
REMOVE_PATH = "/v1/movimento/removeFotoMovimento"
# Preço Certo only keeps photos already shrunk by the phone (≤ 2.5 MB); the bucket refuses > 5 MB.
MAX_BYTES = 5_242_880
MAX_RESULTADOS = 50


def url_fotos(url_ponte: str) -> str:
    """``…/api/assistencia/ponte`` → ``…/api/assistencia/ponte/fotos``."""
    return url_ponte.rstrip("/") + "/fotos"


def arquivo_diario() -> Path:
    return config.home() / "ponte-fotos.json"


def carregar_diario() -> dict[str, dict[str, str]]:
    try:
        dados = json.loads(arquivo_diario().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(dados, dict):
        return {}
    return {str(k): v for k, v in dados.items()
            if isinstance(v, dict) and isinstance(v.get("movimento"), str) and isinstance(v.get("foto"), str)}


def salvar_diario(diario: dict[str, dict[str, str]]) -> None:
    _locked_save_json(arquivo_diario(), diario)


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
def ciclo(url_ponte: str, segredo: str, client: SimpllisClient, diario: dict[str, dict[str, str]], *,
          transport: httpx.BaseTransport | None = None, download: httpx.BaseTransport | None = None,
          log: Callable[[str], None] = print, salvar: Callable[[dict], None] = salvar_diario) -> dict[str, int]:
    """One round of photos. Returns how many were put in, refused, failed and removed.

    Stops at a Simpllis login (the reading cycle deals with it) after telling Preço Certo what was
    already done. Raises ``httpx.HTTPError``/``SimpllisError`` when Preço Certo cannot be reached.
    """
    lote = pedir(url_ponte, segredo, transport)
    conta = {"enviadas": 0, "sem_espaco": 0, "erros": 0, "removidas": 0}
    if lote is None:
        return conta
    resultados: list[dict[str, Any]] = []
    try:
        for f in lote.get("enviar") or []:
            fid, movimento = str(f.get("id") or ""), str(f.get("movimento") or "")
            if not fid or not movimento.isdigit():
                continue
            if fid in diario:  # already in Simpllis: Preço Certo just did not hear it
                continue
            try:
                conteudo = baixar(str(f.get("url") or ""), download)
                nome = f"os-{f.get('numero') or movimento}-{fid[:8]}.jpg"
                foto = por_no_simpllis(client, movimento, nome, conteudo)
            except AuthRequired:
                raise
            except SimpllisHTTPError as exc:
                if sem_espaco(exc):
                    resultados.append({"id": fid, "resultado": "sem_espaco"})
                    conta["sem_espaco"] += 1
                else:
                    resultados.append({"id": fid, "resultado": "erro", "erro": _erro(exc)})
                    conta["erros"] += 1
                continue
            except (httpx.HTTPError, SimpllisError) as exc:
                resultados.append({"id": fid, "resultado": "erro", "erro": _erro(exc)})
                conta["erros"] += 1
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
    # Everything in the journal goes again: repeating is harmless for Preço Certo, and a photo
    # deleted there while it was being uploaded comes back to be removed from Simpllis.
    reportadas = list(diario)
    enviadas = [{"id": fid, "resultado": "enviada", "movimento": d["movimento"], "foto": d["foto"]}
                for fid, d in diario.items()]
    if enviadas or resultados:
        contar(url_ponte, segredo, enviadas + resultados, transport)
        for fid in reportadas:
            diario.pop(fid, None)
        salvar(diario)
    return conta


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
