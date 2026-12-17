"""Comentários do técnico: Preço Certo → observações da OS no Simpllis.

The technician writes a comment on the Preço Certo Bancada (owner's request,
17/12/2026: "isso daí ir direto lá pro Simpllis. Lá na aba de observações").
Every minute, after the reading and the photos, the bridge asks Preço Certo
which OS have comments that changed (``GET /api/assistencia/ponte/comentarios``,
same key as the reading). For each one it reads the current notes of the OS
(``observacaoMovimento`` on the edit screen), swaps only its own block
(``CABECALHO`` and one line per comment, at the end of the notes) and saves
the notes like the Simpllis page does when someone edits them on a saved
quote or sale (``atualizaObsMovimento``). Everything else in the notes stays
exactly as the seller wrote it. Then it tells Preço Certo (``POST`` on the
same route).

The notes print on the customer's quote and OS copy; Preço Certo shows that
warning to the technician.

Someone saving the OS in Simpllis from a page opened before the comments
arrived writes the old notes back. A local journal (``ponte-comentarios.json``)
keeps the block last written on each OS; when the reading shows the block
missing or different, the bridge puts it back (at most once every 30 minutes
per OS). The contract is documented in Preço Certo ``docs/ASSISTENCIA.md``.
"""

from __future__ import annotations

import html
import json
import re
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from ..utils import config
from ..utils.session import _locked_save_json
from ..utils.simpllis_backend import AuthRequired, SimpllisClient, SimpllisError, SimpllisHTTPError
from . import movimentos as mov

OBS_PATH = "/v1/movimento/atualizaObsMovimento"
# Same as Preço Certo (lib/assistencia-comentarios.ts): the block's first line and the shape of each
# comment line ("17/12 14:32 Pedro: troquei a tela"). Changing one requires changing the other.
CABECALHO = "Comentários do técnico:"
LINHA = re.compile(r"^\d{2}/\d{2} \d{2}:\d{2} [^:\r\n]{1,60}: ")
# The notes keep the Windows line breaks the Simpllis page uses.
QUEBRA = "\r\n"
MAX_RESULTADOS = 50
CURA_ESPERA_S = 30 * 60
CURAS_POR_VEZ = 3
DIARIO_DIAS = 45


def url_comentarios(url_ponte: str) -> str:
    """``…/api/assistencia/ponte`` → ``…/api/assistencia/ponte/comentarios``."""
    return url_ponte.rstrip("/") + "/comentarios"


# ── the block inside the notes ──────────────────────────────────────────
def _linhas(texto: str) -> list[str]:
    return texto.replace("\r\n", "\n").replace("\r", "\n").split("\n") if texto else []


def _separar(obs: str) -> tuple[list[str], list[list[str]], int | None]:
    """The notes without any block, the blocks found, and where the first one was."""
    linhas = _linhas(obs)
    fora: list[str] = []
    blocos: list[list[str]] = []
    onde: int | None = None
    i = 0
    while i < len(linhas):
        if linhas[i].strip() == CABECALHO:
            j = i + 1
            while j < len(linhas) and LINHA.match(linhas[j]):
                j += 1
            if onde is None:
                onde = len(fora)
            blocos.append(linhas[i:j])
            i = j
            continue
        fora.append(linhas[i])
        i += 1
    return fora, blocos, onde


def _sem_brancos_no_fim(linhas: list[str]) -> list[str]:
    fim = len(linhas)
    while fim and not linhas[fim - 1].strip():
        fim -= 1
    return linhas[:fim]


def bloco_de(obs: str) -> str:
    """The block(s) found in the notes, as text (two blocks never match a single one)."""
    return "\n".join("\n".join(b) for b in _separar(obs)[1])


def sem_bloco(obs: str) -> str:
    """The notes without the block: what the seller wrote (Preço Certo shows it as ``defeito``)."""
    fora, blocos, _ = _separar(obs)
    if not blocos:
        return obs
    return "\n".join(_sem_brancos_no_fim(fora)).strip()


def trocar_bloco(obs: str, bloco: str) -> str:
    """The notes with ``bloco`` in place of the old one (at the end when there was none).

    An empty ``bloco`` takes the block out. Text outside the block is kept as it was (line breaks
    become ``\\r\\n``, as the Simpllis page saves them).
    """
    fora, blocos, onde = _separar(obs)
    novas = _linhas(bloco.strip()) if bloco.strip() else []
    if not blocos and not novas:
        return obs
    if novas and onde is not None:
        linhas = fora[:onde] + novas + fora[onde:]
    elif novas:
        base = _sem_brancos_no_fim(fora)
        linhas = base + ([""] if base else []) + novas
    else:
        # Block taken out: the blank line that separated it goes too, unless text follows it.
        assert onde is not None
        antes, depois = fora[:onde], fora[onde:]
        linhas = antes + depois if any(x.strip() for x in depois) else _sem_brancos_no_fim(antes)
    return QUEBRA.join(linhas)


def normal(texto: str) -> str:
    """For comparing notes: entities, line breaks and spaces at line ends do not count."""
    return "\n".join(linha.rstrip() for linha in _linhas(html.unescape(texto or ""))).strip()


def bloco_valido(bloco: str) -> bool:
    """The block Preço Certo sent: empty, or the header and one well-formed line per comment."""
    if not bloco.strip():
        return True
    linhas = _linhas(bloco.strip())
    return linhas[0] == CABECALHO and len(linhas) > 1 and all(LINHA.match(x) for x in linhas[1:])


# ── Simpllis ────────────────────────────────────────────────────────────
def ler_observacao(client: SimpllisClient, movimento: str, da_leitura: str | None = None) -> str:
    """The notes of the OS right now, from its edit screen.

    Refuses when the screen did not bring the notes field, or brought it empty while the reading
    of this minute had text: writing on top of a misread would erase what the seller wrote.
    """
    det = mov.detalhe(client, movimento)
    if not det.get("tem_observacao"):
        raise SimpllisError("não achei as observações da OS no Simpllis")
    obs = str(det.get("observacao") or "")
    if not obs.strip() and (da_leitura or "").strip():
        raise SimpllisError("as observações vieram vazias; tento de novo")
    return obs


def gravar(client: SimpllisClient, movimento: str, bloco: str, da_leitura: str | None = None) -> bool:
    """Put ``bloco`` in the notes of the OS; True when the notes had to change.

    Saves like the Simpllis page (form ``id_movimento`` + ``obs_movimento``) and reads the notes
    back to confirm the block is there.
    """
    if not bloco_valido(bloco):
        raise SimpllisError("comentários fora do formato")
    atual = ler_observacao(client, movimento, da_leitura)
    novo = trocar_bloco(atual, bloco)
    if normal(novo) == normal(atual):
        return False
    client.request("POST", OBS_PATH, data={"id_movimento": movimento, "obs_movimento": novo})
    lido = ler_observacao(client, movimento)
    if normal(bloco_de(lido)) != normal(bloco):
        raise SimpllisError("o Simpllis não guardou os comentários nas observações")
    return True


def _erro(exc: Exception) -> str:
    if isinstance(exc, SimpllisHTTPError):
        return f"Simpllis respondeu {exc.status}"
    return " ".join(str(exc).split())[:200] or exc.__class__.__name__


# ── Preço Certo ─────────────────────────────────────────────────────────
def pedir(url_ponte: str, segredo: str, transport: httpx.BaseTransport | None = None) -> dict[str, Any] | None:
    """What to write now. ``None`` when Preço Certo has no comments route (older version)."""
    with httpx.Client(transport=transport, timeout=30.0) as http:
        resp = http.get(url_comentarios(url_ponte), headers={"Authorization": "Bearer " + segredo})
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise SimpllisError(f"Preço Certo respondeu {resp.status_code} aos comentários.")
    dados = resp.json()
    return dados if isinstance(dados, dict) else None


def contar(url_ponte: str, segredo: str, resultados: list[dict[str, Any]],
           transport: httpx.BaseTransport | None = None) -> None:
    for i in range(0, len(resultados), MAX_RESULTADOS):
        with httpx.Client(transport=transport, timeout=30.0) as http:
            resp = http.post(url_comentarios(url_ponte), json={"resultados": resultados[i:i + MAX_RESULTADOS]},
                             headers={"Authorization": "Bearer " + segredo})
        if resp.status_code != 200:
            raise SimpllisError(f"Preço Certo respondeu {resp.status_code} ao resultado dos comentários.")


# ── journal ─────────────────────────────────────────────────────────────
def arquivo_diario() -> Path:
    return config.home() / "ponte-comentarios.json"


def carregar_diario() -> dict[str, dict[str, Any]]:
    try:
        dados = json.loads(arquivo_diario().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(dados, dict):
        return {}
    return {str(k): v for k, v in dados.items()
            if isinstance(v, dict) and isinstance(v.get("bloco"), str) and isinstance(v.get("numero"), str)}


def salvar_diario(diario: dict[str, dict[str, Any]]) -> None:
    _locked_save_json(arquivo_diario(), diario)


def _anotar(diario: dict[str, dict[str, Any]], movimento: str, numero: str, bloco: str, agora: float) -> None:
    if bloco.strip():
        diario[movimento] = {"numero": numero, "bloco": bloco, "em": agora}
    else:
        diario.pop(movimento, None)


def _podar(diario: dict[str, dict[str, Any]], agora: float) -> None:
    for movimento in [m for m, d in diario.items()
                      if agora - float(d.get("em") or 0) > DIARIO_DIAS * 86_400]:
        diario.pop(movimento, None)


def recolocar(client: SimpllisClient, observacoes: dict[str, str], diario: dict[str, dict[str, Any]],
              feitas: set[str], agora: float, log: Callable[[str], None]) -> int:
    """Put back blocks that a save in Simpllis erased (seen in this minute's reading)."""
    recolocadas = 0
    tentadas = 0
    for movimento, d in list(diario.items()):
        if tentadas >= CURAS_POR_VEZ:
            break
        if movimento in feitas or movimento not in observacoes:
            continue
        if normal(bloco_de(observacoes[movimento])) == normal(d["bloco"]):
            continue
        if agora - float(d.get("conferida") or 0) < CURA_ESPERA_S:
            continue
        d["conferida"] = agora
        tentadas += 1
        try:
            if gravar(client, movimento, d["bloco"], observacoes[movimento]):
                recolocadas += 1
                log(f"Comentários da OS {d['numero']} recolocados nas observações (a OS foi salva por cima).")
        except AuthRequired:
            raise
        except (httpx.HTTPError, SimpllisError) as exc:
            log(f"Não consegui recolocar os comentários da OS {d['numero']} ({_erro(exc)}).")
    return recolocadas


# ── ciclo ───────────────────────────────────────────────────────────────
def ciclo(url_ponte: str, segredo: str, client: SimpllisClient, observacoes: dict[str, str] | None,
          diario: dict[str, dict[str, Any]], *, transport: httpx.BaseTransport | None = None,
          log: Callable[[str], None] = print, salvar: Callable[[dict], None] = salvar_diario,
          agora: Callable[[], float] = time.time) -> dict[str, int]:
    """One round of comments. ``observacoes``: the notes of each movimento in this minute's reading.

    Returns how many OS were written, failed and put back. Stops at a Simpllis login (the reading
    cycle deals with it) after telling Preço Certo what was already done. Raises
    ``httpx.HTTPError``/``SimpllisError`` when Preço Certo cannot be reached.
    """
    observacoes = observacoes or {}
    lote = pedir(url_ponte, segredo, transport)
    conta = {"gravadas": 0, "erros": 0, "recolocadas": 0}
    if lote is None:
        return conta
    resultados: list[dict[str, Any]] = []
    feitas: set[str] = set()
    try:
        for item in lote.get("os") or []:
            numero, movimento = str(item.get("numero") or ""), str(item.get("movimento") or "")
            bloco = item.get("bloco")
            ids = [str(x) for x in item.get("ids") or []]
            removidos = [str(x) for x in item.get("removidos") or []]
            if not numero or not movimento.isdigit() or not isinstance(bloco, str):
                continue
            base = {"numero": numero, "ids": ids, "removidos": removidos}
            try:
                gravar(client, movimento, bloco, observacoes.get(movimento))
            except AuthRequired:
                raise
            except (httpx.HTTPError, SimpllisError) as exc:
                resultados.append({**base, "resultado": "erro", "erro": _erro(exc)})
                conta["erros"] += 1
                continue
            resultados.append({**base, "resultado": "gravada", "movimento": movimento})
            conta["gravadas"] += 1
            feitas.add(movimento)
            _anotar(diario, movimento, numero, bloco, agora())
            salvar(diario)
        conta["recolocadas"] = recolocar(client, observacoes, diario, feitas, agora(), log)
    except AuthRequired:
        log("O Simpllis pediu login no meio dos comentários; eles seguem depois do login.")
    _podar(diario, agora())
    salvar(diario)
    if resultados:
        contar(url_ponte, segredo, resultados, transport)
    return conta


def resumo(conta: dict[str, int]) -> str:
    partes = []
    if conta["gravadas"]:
        partes.append(f"{conta['gravadas']} OS com as observações atualizadas no Simpllis")
    if conta["recolocadas"]:
        partes.append(f"{conta['recolocadas']} recolocada(s)")
    if conta["erros"]:
        partes.append(f"{conta['erros']} com erro (tento de novo)")
    return "; ".join(partes)
