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

Only lines the bridge itself wrote count as the block: after the header, a
line is ours when its start ("17/12 14:32 Pedro: ") is the start of a comment
Preço Certo sent (the live ones in ``bloco``, the deleted ones in
``conhecidas``) or of one in the journal. A line the seller typed below the
block in the same shape is the seller's and stays. The seller's text is never
re-sent when it has characters a save could cut (``<``, ``>``, emoji), and the
notes are read back after the save and must be exactly what was sent.

Someone saving the OS in Simpllis from a page opened before the comments
arrived writes the old notes back. A local journal (``ponte-comentarios.json``)
keeps the block last written on each OS (and the starts of every line written
there); when the reading shows the block missing or different, the bridge puts
it back (at most once every 30 minutes per OS). The contract is documented in
Preço Certo ``docs/ASSISTENCIA.md``.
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
DIARIO_PREFIXOS = 200
# A save could cut the seller's text at these (an HTML filter, or a 3-byte UTF-8 column): the
# bridge then leaves the notes alone and the comments stay in Preço Certo.
ARRISCADO = re.compile(r"[<>\U00010000-\U0010FFFF]")


def url_comentarios(url_ponte: str) -> str:
    """``…/api/assistencia/ponte`` → ``…/api/assistencia/ponte/comentarios``."""
    return url_ponte.rstrip("/") + "/comentarios"


# ── the block inside the notes ──────────────────────────────────────────
def _linhas(texto: str) -> list[str]:
    return texto.replace("\r\n", "\n").replace("\r", "\n").split("\n") if texto else []


def prefixo(linha: str) -> str | None:
    """The start of a comment line ("17/12 14:32 Pedro: "), or None when it is not shaped like one."""
    m = LINHA.match(html.unescape(linha))
    return m.group(0) if m else None


def prefixos(*textos: str) -> set[str]:
    """The starts of every comment line in these texts (blocks or single lines)."""
    return {p for t in textos for linha in _linhas(t) if (p := prefixo(linha))}


def _separar(obs: str, conhecidos: set[str] | None = None
             ) -> tuple[list[str], list[list[str]], int | None]:
    """The notes without any block, the blocks found, and where the first one was.

    After the header, a line belongs to the block when it is shaped like a comment line and, with
    ``conhecidos``, starts like one the bridge wrote. ``None`` (only for showing the seller's text,
    never for writing) takes every line shaped like one.
    """
    linhas = _linhas(obs)
    fora: list[str] = []
    blocos: list[list[str]] = []
    onde: int | None = None
    i = 0
    while i < len(linhas):
        if linhas[i].strip() == CABECALHO:
            j = i + 1
            while j < len(linhas):
                p = prefixo(linhas[j])
                if p is None or (conhecidos is not None and p not in conhecidos):
                    break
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


def bloco_de(obs: str, conhecidos: set[str] | None = None) -> str:
    """The block(s) found in the notes, as text (two blocks never match a single one)."""
    return "\n".join("\n".join(b) for b in _separar(obs, conhecidos)[1])


def sem_bloco(obs: str, conhecidos: set[str] | None = None) -> str:
    """The notes without the block: what the seller wrote (Preço Certo shows it as ``defeito``)."""
    fora, blocos, _ = _separar(obs, conhecidos)
    if not blocos:
        return obs
    return "\n".join(_sem_brancos_no_fim(fora)).strip()


def trocar_bloco(obs: str, bloco: str, conhecidos: set[str]) -> str:
    """The notes with ``bloco`` in place of the old one (at the end when there was none).

    An empty ``bloco`` takes the block out. Text outside the block is kept as it was (line breaks
    become ``\\r\\n``, as the Simpllis page saves them). ``conhecidos``: the starts of the lines the
    bridge may have written there (see ``_separar``).
    """
    fora, blocos, onde = _separar(obs, conhecidos)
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
def ler_observacao(client: SimpllisClient, movimento: str, tem_texto: bool = False) -> str:
    """The notes of the OS right now, from its edit screen.

    Refuses when the screen did not bring the notes field, or brought it empty while the notes are
    known to have text (this minute's reading, or what Preço Certo last read): writing on top of a
    misread would erase what the seller wrote.
    """
    det = mov.detalhe(client, movimento)
    if not det.get("tem_observacao"):
        raise SimpllisError("não achei as observações da OS no Simpllis")
    obs = str(det.get("observacao") or "")
    if not obs.strip() and tem_texto:
        raise SimpllisError("as observações vieram vazias; tento de novo")
    return obs


def gravar(client: SimpllisClient, movimento: str, bloco: str, conhecidos: set[str],
           tem_texto: bool = False) -> bool:
    """Put ``bloco`` in the notes of the OS; True when the notes had to change.

    ``conhecidos``: starts of lines the bridge may have written there before (the new block's are
    added here). Saves like the Simpllis page (form ``id_movimento`` + ``obs_movimento``) and reads
    the notes back: they must be exactly what was sent.
    """
    if not bloco_valido(bloco):
        raise SimpllisError("comentários fora do formato")
    conhecidos = conhecidos | prefixos(bloco)
    atual = ler_observacao(client, movimento, tem_texto)
    novo = trocar_bloco(atual, bloco, conhecidos)
    if normal(novo) == normal(atual):
        return False
    if ARRISCADO.search(sem_bloco(atual, conhecidos)):
        raise SimpllisError("as observações do vendedor têm < > ou emoji; não mexi para não cortar o texto")
    client.request("POST", OBS_PATH, data={"id_movimento": movimento, "obs_movimento": novo})
    lido = ler_observacao(client, movimento, True)
    if normal(lido) != normal(novo):
        raise SimpllisError("o Simpllis não guardou as observações como mandei")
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


def conhecidos_do_diario(d: dict[str, Any] | None) -> set[str]:
    """Starts of the lines the bridge wrote on this OS (the journal's block and the older ones)."""
    if not d:
        return set()
    antigos = d.get("prefixos")
    return prefixos(str(d.get("bloco") or "")) | (
        {str(x) for x in antigos} if isinstance(antigos, list) else set())


def _anotar(diario: dict[str, dict[str, Any]], movimento: str, numero: str, bloco: str,
            conhecidos: set[str], agora: float) -> None:
    """The block now on the OS. An empty one stays noted too: a save that brings back an old block
    is then cleaned up."""
    todos = sorted(conhecidos | conhecidos_do_diario(diario.get(movimento)))[-DIARIO_PREFIXOS:]
    diario[movimento] = {"numero": numero, "bloco": bloco, "prefixos": todos, "em": agora}


def _podar(diario: dict[str, dict[str, Any]], agora: float) -> None:
    for movimento in [m for m, d in diario.items()
                      if agora - float(d.get("em") or 0) > DIARIO_DIAS * 86_400]:
        diario.pop(movimento, None)


def recolocar(client: SimpllisClient, observacoes: dict[str, str], diario: dict[str, dict[str, Any]],
              vistas: set[str], agora: float, log: Callable[[str], None]) -> int:
    """Put back blocks that a save in Simpllis erased (seen in this minute's reading).

    ``vistas``: movimentos Preço Certo sent in this round (written or not): their block is the one
    Preço Certo has now, not the journal's.
    """
    recolocadas = 0
    tentadas = 0
    for movimento, d in list(diario.items()):
        if tentadas >= CURAS_POR_VEZ:
            break
        if movimento in vistas or movimento not in observacoes:
            continue
        conhecidos = conhecidos_do_diario(d)
        if normal(bloco_de(observacoes[movimento], conhecidos)) == normal(d["bloco"]):
            continue
        if agora - float(d.get("conferida") or 0) < CURA_ESPERA_S:
            continue
        d["conferida"] = agora
        tentadas += 1
        try:
            if gravar(client, movimento, d["bloco"], conhecidos, bool(observacoes[movimento].strip())):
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
    vistas: set[str] = set()
    try:
        for item in lote.get("os") or []:
            numero, movimento = str(item.get("numero") or ""), str(item.get("movimento") or "")
            bloco = item.get("bloco")
            ids = [str(x) for x in item.get("ids") or []]
            removidos = [str(x) for x in item.get("removidos") or []]
            if not numero or not movimento.isdigit() or not isinstance(bloco, str):
                continue
            vistas.add(movimento)
            base = {"numero": numero, "ids": ids, "removidos": removidos}
            # Lines Preço Certo may have had written here (deleted comments) and the journal's.
            conhecidos = prefixos(*[str(x) for x in item.get("conhecidas") or []]) | conhecidos_do_diario(
                diario.get(movimento))
            tem_texto = bool(item.get("observacao")) or bool((observacoes.get(movimento) or "").strip())
            try:
                gravar(client, movimento, bloco, conhecidos, tem_texto)
            except AuthRequired:
                raise
            except (httpx.HTTPError, SimpllisError) as exc:
                resultados.append({**base, "resultado": "erro", "erro": _erro(exc)})
                conta["erros"] += 1
                continue
            resultados.append({**base, "resultado": "gravada", "movimento": movimento})
            conta["gravadas"] += 1
            _anotar(diario, movimento, numero, bloco, conhecidos | prefixos(bloco), agora())
            salvar(diario)
        conta["recolocadas"] = recolocar(client, observacoes, diario, vistas, agora(), log)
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
