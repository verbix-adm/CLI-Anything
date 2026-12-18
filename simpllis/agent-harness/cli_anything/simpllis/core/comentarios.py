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

Only lines the bridge itself wrote count as the block: the header, and a line
whose start ("17/12 14:32 Pedro: ") is the start of a comment Preço Certo sent
(the live ones in ``bloco``, the deleted ones in ``conhecidas``) or of one in
the journal, wherever it is in the notes (a seller line typed between two of
them does not leave the rest behind). Every other line is the seller's and
stays, in its order; the block goes back where its header was. A line of the
bridge's the seller wrote on is theirs too: words typed after the whole comment
(no Enter at the end of the notes) stay, on their own line right after the
block when it is rewritten; a comment line changed some other way stays as it
is, and the comment is written again in the block. Comment lines the seller
joined to each other (a Backspace at the start of one) are each still the
bridge's; one joined onto a seller's line makes that line theirs. The journal
keeps the comment lines Preço Certo sent in full, so the reading decides the
same way the write does. The seller's
text is never re-sent when it has characters a save could cut (``<``, ``>``,
emoji), and the notes are read back after the save and must be exactly what
was sent.

Someone saving the OS in Simpllis from a page opened before the comments
arrived writes the old notes back. A local journal (``ponte-comentarios.json``)
keeps the block last written on each OS (and the starts of every line written
there); when the reading shows the block missing or different, the bridge tells
Preço Certo which of its lines are there now (``conferida``, at most once every
30 minutes per OS), and Preço Certo sends again what is missing, so the Bancada
always says where each comment is. A failed write also tells which lines the
notes had, and why it did not write when the reason does not pass by itself
(``motivo``: the seller's text has ``<``, ``>`` or emoji; or Simpllis changed
the seller's text on a save, after which the bridge stops writing on that OS
until someone edits its notes). The contract is documented in Preço Certo
``docs/ASSISTENCIA.md``.
"""

from __future__ import annotations

import html
import re
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from ..utils import config
from ..utils.session import _load_json_or_backup, _locked_save_json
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
CURAS_POR_VEZ = 10
# Preço Certo takes up to 200 line starts per result.
MAX_LINHAS = 200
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


def linhas_presentes(obs: str, conhecidos: set[str], vivas: str = "", inteiras: str = "",
                     exata: bool = False) -> list[str]:
    """The starts of the bridge's lines (``conhecidos``) that are in these notes now (which part of a
    line is the bridge's: ``_da_ponte``, with the comment lines known in full in ``vivas`` and
    ``inteiras``). A live comment (``vivas``) counts only when whole: one cut short (a save Simpllis
    cut by length) is not there for the customer, so it is sent again. Any other counts while
    anything of it is there: a deleted one still has to come out. ``exata``: the notes are the edit
    screen's (no HTML entities left to undo), so a live comment counts only when it is exactly as
    sent (one Simpllis escaped, ``&quot;`` for a quote, is not what the customer should get); the
    sales list's notes may come with entities, so they are compared once those are undone."""
    como = (lambda linha: linha.rstrip()) if exata else _inteira
    so_vivas = _cheias(vivas, como=como)
    cheias = _cheias(vivas, inteiras)
    presentes = set()
    for linha in _linhas(obs):
        for nossa in _da_ponte(linha, conhecidos, cheias)[0]:
            p = prefixo(nossa)
            if p and (p not in so_vivas or como(nossa) in so_vivas[p]):
                presentes.add(p)
    return sorted(presentes)[:MAX_LINHAS]


def _inteira(linha: str) -> str:
    return html.unescape(linha).rstrip()


def _cheias(*textos: str, como: Callable[[str], str] = _inteira) -> dict[str, set[str]]:
    """The comment lines known in full, by their start."""
    cheias: dict[str, set[str]] = {}
    for texto in textos:
        for linha in _linhas(texto):
            if p := prefixo(linha):
                cheias.setdefault(p, set()).add(como(linha))
    return cheias


def _da_ponte(linha: str, conhecidos: set[str], cheias: dict[str, set[str]]
              ) -> tuple[list[str], str | None]:
    """This line's parts that are the bridge's, in order, and its part that is the seller's (or None).

    The header, and a line that starts like one the bridge wrote, are the bridge's; but when the
    comment's full text is known (``cheias``), the seller may have written on it. Words after the
    whole comment (typed at the end of the notes, with no Enter) are the seller's; a line changed
    some other way is all the seller's (it stays, and the comment is written again in the block).
    A line that is the start of the comment (a save Simpllis cut short) is still the bridge's, once it
    has the whole start ("17/12 14:32 Pedro: "): a piece of the start, or of the header, could be
    the seller's ("17/12"), so it is left as theirs (a save cut there stops the OS). Comment
    lines the seller joined to each other or to the header (a Backspace at the start of one) are
    each still the bridge's; one joined onto a seller's line makes that line theirs.
    """
    partes: list[str] = []
    resto: str | None = linha
    while resto is not None:
        nossa, dele = _parte_da_ponte(resto.lstrip() if partes else resto, conhecidos, cheias)
        if nossa is None:
            break
        partes.append(nossa)
        resto = dele
    return partes, resto


def _parte_da_ponte(linha: str, conhecidos: set[str], cheias: dict[str, set[str]]
                    ) -> tuple[str | None, str | None]:
    """The bridge's part at the start of this line (header or one comment) and what follows it."""
    if linha.strip() == CABECALHO:
        return linha, None
    if linha.startswith(CABECALHO):
        return CABECALHO, linha[len(CABECALHO):]
    p = prefixo(linha)
    if p is None or p not in conhecidos:
        return None, linha
    inteiras = cheias.get(p)
    if not inteiras:
        return linha, None
    u = _inteira(linha)
    if any(f.startswith(u) for f in inteiras):
        return linha, None
    for f in sorted(inteiras, key=len, reverse=True):
        if u.startswith(f):
            # The longest raw piece: an entity Simpllis escaped also reads whole without its ``;``
            # ("6.1&quot" is '6.1"'), and that ``;`` is the comment's, not the seller's.
            for k in range(len(linha), len(f) - 1, -1):
                if html.unescape(linha[:k]) == f:
                    return linha[:k], linha[k:]
    return None, linha


def _separar(obs: str, conhecidos: set[str] | None = None, inteiras: str = ""
             ) -> tuple[list[str], list[list[str]], int | None]:
    """The notes without any block, the blocks found (runs of the bridge's lines), and where the
    first one was.

    With ``conhecidos``, the bridge's lines are the header and every line that starts like one the
    bridge wrote, wherever they are, less what the seller wrote on them (``_da_ponte``, with the
    comment lines known in full in ``inteiras``): that goes with the seller's text, right after
    the bridge's part. ``None`` (only for showing the seller's text, never for writing) takes the
    header and every line shaped like a comment right below it.
    """
    linhas = _linhas(obs)
    fora: list[str] = []
    blocos: list[list[str]] = []
    onde: int | None = None
    if conhecidos is not None:
        cheias = _cheias(inteiras)
        atual: list[str] | None = None
        for linha in linhas:
            nossas, dele = _da_ponte(linha, conhecidos, cheias)
            for nossa in nossas:
                if onde is None:
                    onde = len(fora)
                if atual is None:
                    atual = []
                    blocos.append(atual)
                atual.append(nossa)
            if dele is not None:
                fora.append(dele)
                atual = None
        return fora, blocos, onde
    i = 0
    while i < len(linhas):
        if linhas[i].strip() == CABECALHO:
            j = i + 1
            while j < len(linhas) and prefixo(linhas[j]) is not None:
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


def bloco_de(obs: str, conhecidos: set[str] | None = None, inteiras: str = "") -> str:
    """The block(s) found in the notes, as text (two runs never match a single block)."""
    return "\n\n".join("\n".join(b) for b in _separar(obs, conhecidos, inteiras)[1])


def sem_bloco(obs: str, conhecidos: set[str] | None = None, inteiras: str = "") -> str:
    """The notes without the block: what the seller wrote (Preço Certo shows it as ``defeito``)."""
    fora, blocos, _ = _separar(obs, conhecidos, inteiras)
    if not blocos:
        return obs
    return "\n".join(_sem_brancos_no_fim(fora)).strip()


def trocar_bloco(obs: str, bloco: str, conhecidos: set[str], inteiras: str = "") -> str:
    """The notes with ``bloco`` in place of the old one (at the end when there was none).

    An empty ``bloco`` takes the block out. Text outside the block is kept as it was (line breaks
    become ``\\r\\n``, as the Simpllis page saves them). ``conhecidos``: the starts of the lines the
    bridge may have written there; ``inteiras``, comment lines known in full besides ``bloco``'s
    (see ``_separar``).
    """
    fora, blocos, onde = _separar(obs, conhecidos, bloco + "\n" + inteiras)
    novas = _linhas(bloco.strip()) if bloco.strip() else []
    if not blocos and not novas:
        return obs
    if novas and onde is not None:
        depois = fora[onde:]
        linhas = fora[:onde] + novas + (depois if any(x.strip() for x in depois) else [])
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
    """For comparing notes: line breaks and spaces at line ends do not count. HTML entities do
    (the edit screen's value is already unescaped): a save that escaped ``&`` or ``"`` changed the
    seller's text."""
    return "\n".join(linha.rstrip() for linha in _linhas(texto or "")).strip()


def bloco_valido(bloco: str) -> bool:
    """The block Preço Certo sent: empty, or the header and one well-formed line per comment."""
    if not bloco.strip():
        return True
    linhas = _linhas(bloco.strip())
    return linhas[0] == CABECALHO and len(linhas) > 1 and all(LINHA.match(x) for x in linhas[1:])


# ── Simpllis ────────────────────────────────────────────────────────────
class TextoDoVendedor(SimpllisError):
    """The seller's text has characters a save could cut: the bridge leaves the notes alone."""

    motivo = "texto_do_vendedor"


class TextoMudou(SimpllisError):
    """Simpllis changed the seller's text on a save: the bridge stops writing on this OS until
    someone edits its notes (``texto``: the seller's text as it was left)."""

    motivo = "texto_mudou"

    def __init__(self, message: str, texto: str):
        super().__init__(message)
        self.texto = texto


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
           tem_texto: bool = False, mandou: Callable[[], None] | None = None,
           visto: dict[str, Any] | None = None, travada: str | None = None,
           sem_conferir: dict[str, Any] | None = None,
           vai: Callable[[dict[str, Any] | None], None] | None = None, inteiras: str = "") -> bool:
    """Put ``bloco`` in the notes of the OS; True when the notes had to change.

    ``conhecidos``: starts of lines the bridge may have written there before (the new block's are
    added here). Saves like the Simpllis page (form ``id_movimento`` + ``obs_movimento``) and reads
    the notes back: they must be exactly what was sent. ``mandou`` runs once Simpllis took the save,
    before the read-back (the block may be there even if the read-back fails). ``visto`` gets
    ``linhas``: the bridge's lines in the notes as last read (a line of ``bloco`` only when exactly
    as sent),
    only when that read shows them as they are (none after a save whose read-back failed: the save
    may or may not have gone). ``travada``:
    the seller's text left when Simpllis changed it on an earlier save; while the notes still have
    it, nothing is written and nothing counts as written, not even notes that already have the
    block (Preço Certo keeps telling the Bancada to check the notes until someone edits them).
    ``sem_conferir``: a save that was never read back (it may or may not have gone): ``vendedor``,
    the seller's text before it and the one it sent, and the block before it (``antes``) and the
    one it sent (``mandado``). A seller's text that is neither may be Simpllis's doing (a cut or an
    escape, which can also take the bridge's lines with it): the OS stops like ``travada``, unless
    the notes still have the block from before, not empty and not the one sent, and are not a cut
    of the notes sent (``enviado``): then the save did not go, and the change is someone else's. ``vai`` gets that, for the next reading, before each
    save (``visto["sem_conferir"]`` too, until the notes are read back), so any failure after it,
    even the process stopping, leaves it noted; ``vai(None)`` when Simpllis surely refused the save
    (login, or a 4xx answer). Otherwise notes already right need no write, so they count as written.
    ``inteiras``: other comment lines known in full (deleted ones, the journal's block), so what the
    seller wrote on one of them stays (``_da_ponte``).
    """
    if not bloco_valido(bloco):
        raise SimpllisError("comentários fora do formato")
    conhecidos = conhecidos | prefixos(bloco)
    if sem_conferir is not None:
        conhecidos |= prefixos(sem_conferir["antes"], sem_conferir["mandado"])
        # ``mandado`` was a block Preço Certo sent (whole comments); ``antes`` was read (maybe cut).
        inteiras = "\n".join([inteiras, sem_conferir["mandado"]])
    todas = "\n".join([bloco, inteiras])
    atual = ler_observacao(client, movimento, tem_texto)
    if visto is not None:
        visto["linhas"] = linhas_presentes(atual, conhecidos, bloco, inteiras, exata=True)
    novo = trocar_bloco(atual, bloco, conhecidos, inteiras)
    vendedor = normal(sem_bloco(atual, conhecidos, todas))
    if travada is not None and vendedor == travada:
        raise TextoMudou("o Simpllis mudou o texto do vendedor numa gravação; não gravo mais nesta OS "
                         "até alguém mexer nas observações", travada)
    if sem_conferir is not None and vendedor not in sem_conferir["vendedor"]:
        antes = sem_conferir["antes"]
        if not (antes and antes != sem_conferir["mandado"] and normal(bloco_de(atual, conhecidos, todas)) == antes
                and not sem_conferir["enviado"].startswith(normal(atual))):
            raise TextoMudou("o texto do vendedor mudou numa gravação que não consegui conferir; não "
                             "gravo mais nesta OS até alguém mexer nas observações", vendedor)
    if normal(novo) == normal(atual):
        return False
    if ARRISCADO.search(sem_bloco(atual, conhecidos, todas)):
        raise TextoDoVendedor("as observações do vendedor têm < > ou emoji; não mexi para não cortar o texto")
    indo = {"vendedor": [vendedor, normal(sem_bloco(novo, conhecidos, todas))],
            "antes": normal(bloco_de(atual, conhecidos, todas)),
            "mandado": normal(bloco_de(novo, conhecidos, todas)),
            "enviado": normal(novo)}
    if visto is not None:
        visto.pop("linhas", None)
        visto["sem_conferir"] = indo
    if vai:
        vai(indo)
    try:
        client.request("POST", OBS_PATH, data={"id_movimento": movimento, "obs_movimento": novo})
    except (AuthRequired, SimpllisHTTPError) as exc:
        # A login or a 4xx: Simpllis surely did not take it, so there is nothing to check later.
        if isinstance(exc, AuthRequired) or 400 <= exc.status < 500:
            if visto is not None:
                visto.pop("sem_conferir", None)
                visto["linhas"] = linhas_presentes(atual, conhecidos, bloco, inteiras, exata=True)
            if vai:
                vai(None)
        raise
    if mandou:
        mandou()
    # Empty notes are right when the block was all there was and it came out.
    lido = ler_observacao(client, movimento, bool(normal(novo)))
    if visto is not None:
        visto["linhas"] = linhas_presentes(lido, conhecidos, bloco, inteiras, exata=True)
        visto.pop("sem_conferir", None)
    if normal(lido) != normal(novo):
        vendedor = normal(sem_bloco(lido, conhecidos, todas))
        if vendedor != normal(sem_bloco(novo, conhecidos, todas)):
            # Writing again would change it once more (and a later round would take it as right).
            # A cut (of the seller's text, or inside the start of a comment line or the header,
            # leaving a piece the bridge cannot tell from the seller's text) stops it the same way.
            if normal(novo).startswith(normal(lido)):
                raise TextoMudou("o Simpllis cortou as observações ao gravar; parei de gravar nesta OS",
                                 vendedor)
            raise TextoMudou("o Simpllis mudou o texto do vendedor ao gravar; parei de gravar nesta OS",
                             vendedor)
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
        dados = _load_json_or_backup(arquivo_diario())
    except (OSError, ValueError):
        return {}
    if not isinstance(dados, dict):
        return {}
    return {str(k): v for k, v in dados.items()
            if isinstance(v, dict) and isinstance(v.get("bloco"), str) and isinstance(v.get("numero"), str)}


def salvar_diario(diario: dict[str, dict[str, Any]]) -> None:
    _locked_save_json(arquivo_diario(), diario, backup=True)


def conhecidos_do_diario(d: dict[str, Any] | None) -> set[str]:
    """Starts of the lines the bridge wrote on this OS (the journal's block and the older ones)."""
    if not d:
        return set()
    antigos = d.get("prefixos")
    return prefixos(str(d.get("bloco") or "")) | (
        {str(x) for x in antigos} if isinstance(antigos, list) else set())


def inteiras_do_diario(d: dict[str, Any] | None) -> str:
    """The comment lines the bridge knows in full on this OS (the journal's block and the others
    Preço Certo sent, deleted ones too): every reading decides what the seller wrote on one of them
    (``_da_ponte``) the same way the write did."""
    if not d:
        return ""
    outras = d.get("inteiras")
    return "\n".join([str(d.get("bloco") or ""),
                      *([x for x in outras if isinstance(x, str)] if isinstance(outras, list) else [])])


def _guardar_inteiras(d: dict[str, Any], texto: str) -> None:
    d["inteiras"] = sorted({linha for linha in _linhas(texto + "\n" + inteiras_do_diario(d))
                            if prefixo(linha)})[-DIARIO_PREFIXOS:]


def apagadas_do_diario(d: dict[str, Any] | None) -> list[str]:
    """The comment lines Preço Certo said were deleted on this OS (its ``conhecidas``)."""
    v = (d or {}).get("apagadas")
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _guardar_apagadas(d: dict[str, Any], conhecidas: list[str]) -> None:
    """Note the deleted comments Preço Certo sends: until their removal is written, the journal's
    block may still have them, and the reading must not take them for live ones (``conferir``)."""
    todas = sorted({*apagadas_do_diario(d), *(x for x in conhecidas if prefixo(x))})[-DIARIO_PREFIXOS:]
    if todas:
        d["apagadas"] = todas


def _anotar(diario: dict[str, dict[str, Any]], movimento: str, numero: str, bloco: str,
            conhecidos: set[str], agora: float, escreveu: bool = True, inteiras: str = "") -> None:
    """The block now on the OS (for an OS not yet in the journal, also the one a save is about to
    send: ``pendente`` then keeps the reading off it). An empty one stays noted too: a save that
    brings back an old block is then cleaned up. When Preço Certo was last told of a change (``conferida``) stays, so it
    hears at most every 30 minutes; ``escreveu=False`` (the notes were already right) also keeps
    ``travada``: only a write shows the seller's text took a save."""
    antes = diario.get(movimento) or {}
    todos = sorted(conhecidos | conhecidos_do_diario(antes))[-DIARIO_PREFIXOS:]
    d: dict[str, Any] = {"numero": numero, "bloco": bloco, "prefixos": todos, "em": agora}
    _guardar_inteiras(d, inteiras + "\n" + inteiras_do_diario(antes))
    _guardar_apagadas(d, apagadas_do_diario(antes))
    if antes.get("conferida"):
        d["conferida"] = antes["conferida"]
    if not escreveu and isinstance(antes.get("travada"), str):
        d["travada"] = antes["travada"]
    diario[movimento] = d


def _sem_conferir(d: dict[str, Any] | None) -> dict[str, Any] | None:
    """The journal's save never read back (``gravar``), when well formed."""
    v = (d or {}).get("sem_conferir")
    if (isinstance(v, dict) and isinstance(v.get("vendedor"), list)
            and all(isinstance(x, str) for x in v["vendedor"])
            and all(isinstance(v.get(k), str) for k in ("antes", "mandado", "enviado"))):
        return {"vendedor": list(v["vendedor"]), "antes": v["antes"], "mandado": v["mandado"],
                "enviado": v["enviado"]}
    return None


def _podar(diario: dict[str, dict[str, Any]], agora: float) -> None:
    for movimento in [m for m, d in diario.items()
                      if agora - float(d.get("em") or 0) > DIARIO_DIAS * 86_400]:
        diario.pop(movimento, None)


def conferir(observacoes: dict[str, str], diario: dict[str, dict[str, Any]], vistas: set[str],
             agora: float, log: Callable[[str], None]
             ) -> tuple[list[dict[str, Any]], list[tuple[str, float, str]]]:
    """Blocks a save in Simpllis erased or changed (seen in this minute's reading): one ``conferida``
    line per OS for Preço Certo, with the bridge's lines that are there now. Preço Certo then sends
    again what is missing (and takes out a deleted comment the old notes brought back), and the
    Bancada says so. At most once every 30 minutes per OS, and once per change: the same notes
    (a seller's line inside the block, every comment still there) are not told again.

    ``vistas``: movimentos Preço Certo sent in this round (written or not): their block is the one
    Preço Certo has now, not the journal's.

    Returns the lines and what to note in the journal once Preço Certo got them (``anotar_contadas``):
    a POST that fails leaves nothing noted, so the next round tells again.
    """
    linhas: list[dict[str, Any]] = []
    marcas: list[tuple[str, float, str]] = []
    for movimento, d in list(diario.items()):
        if len(linhas) >= CURAS_POR_VEZ:
            break
        # ``pendente``: the last write of Preço Certo's block failed (it knows; the journal's is
        # older). A ``travada`` OS is told too: an old page can still erase its block, and sending
        # it again brings back the reason.
        if movimento in vistas or movimento not in observacoes or d.get("pendente"):
            continue
        conhecidos = conhecidos_do_diario(d)
        inteiras = inteiras_do_diario(d)
        # The reading's notes come from the sales list (maybe with HTML entities): only a block
        # really missing or different counts; the write itself compares exactly.
        lido = html.unescape(bloco_de(observacoes[movimento], conhecidos, inteiras))
        if normal(lido) == normal(html.unescape(d["bloco"])) or normal(lido) == d.get("contado"):
            continue
        if agora - float(d.get("conferida") or 0) < CURA_ESPERA_S:
            continue
        marcas.append((movimento, agora, normal(lido)))
        # A comment Preço Certo deleted is not live, even while the journal's block still has it
        # (its removal not written yet): any piece of it there counts, so it still comes out.
        apagadas = {_inteira(x) for x in apagadas_do_diario(d)}
        vivas = "\n".join(x for x in _linhas(d["bloco"]) if _inteira(x) not in apagadas)
        linhas.append({"resultado": "conferida", "numero": d["numero"], "movimento": movimento,
                       "linhas": linhas_presentes(observacoes[movimento], conhecidos, vivas, inteiras)})
        log(f"Os comentários da OS {d['numero']} mudaram nas observações (a OS foi salva por cima); "
            "aviso o Preço Certo.")
    return linhas, marcas


def anotar_contadas(diario: dict[str, dict[str, Any]], marcas: list[tuple[str, float, str]]) -> None:
    """Preço Certo got these ``conferida`` lines: the next one waits 30 minutes, and the same notes
    are not told again."""
    for movimento, agora, contado in marcas:
        if movimento in diario:
            diario[movimento]["conferida"] = agora
            diario[movimento]["contado"] = contado


# ── ciclo ───────────────────────────────────────────────────────────────
def ciclo(url_ponte: str, segredo: str, client: SimpllisClient, observacoes: dict[str, str] | None,
          diario: dict[str, dict[str, Any]], *, transport: httpx.BaseTransport | None = None,
          log: Callable[[str], None] = print, salvar: Callable[[dict], None] = salvar_diario,
          agora: Callable[[], float] = time.time) -> dict[str, int]:
    """One round of comments. ``observacoes``: the notes of each movimento in this minute's reading.

    Returns how many OS were written, failed and found changed in the reading. Stops at a Simpllis
    login (the reading cycle deals with it) after telling Preço Certo what was already done. Raises
    ``httpx.HTTPError``/``SimpllisError`` when Preço Certo cannot be reached.
    """
    observacoes = observacoes or {}
    lote = pedir(url_ponte, segredo, transport)
    conta = {"gravadas": 0, "erros": 0, "conferidas": 0}
    if lote is None:
        return conta
    resultados: list[dict[str, Any]] = []
    vistas: set[str] = set()
    marcas: list[tuple[str, float, str]] = []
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
            conhecidas = [str(x) for x in item.get("conhecidas") or []]
            conhecidos = prefixos(*conhecidas) | conhecidos_do_diario(diario.get(movimento))
            # Comment lines known in full: what the seller wrote on one of them is theirs. The
            # journal keeps them, so the reading decides the same way.
            inteiras = "\n".join([*conhecidas, inteiras_do_diario(diario.get(movimento))])
            # Until their removal is written, the journal's block may still have deleted comments.
            if movimento in diario:
                _guardar_apagadas(diario[movimento], conhecidas)
            tem_texto = bool(item.get("observacao")) or bool((observacoes.get(movimento) or "").strip())
            visto: dict[str, Any] = {}

            def anotar(movimento: str = movimento, numero: str = numero, bloco: str = bloco,
                       conhecidos: set[str] = conhecidos, escreveu: bool = True,
                       visto: dict[str, Any] = visto, inteiras: str = inteiras,
                       conhecidas: list[str] = conhecidas) -> None:
                _anotar(diario, movimento, numero, bloco, conhecidos | prefixos(bloco), agora(),
                        escreveu, inteiras)
                _guardar_apagadas(diario[movimento], conhecidas)
                if "sem_conferir" in visto:
                    # The save went, not yet read back: the next reading still checks it.
                    diario[movimento].update(pendente=True, sem_conferir=visto["sem_conferir"])
                salvar(diario)

            criada: list[bool] = []

            def vai(indo: dict[str, Any] | None, movimento: str = movimento, numero: str = numero,
                    bloco: str = bloco, conhecidos: set[str] = conhecidos, criada: list[bool] = criada,
                    inteiras: str = inteiras, conhecidas: list[str] = conhecidas) -> None:
                if indo is None:
                    if criada:
                        # Simpllis surely refused the first save on this OS: nothing of it is there.
                        diario.pop(movimento, None)
                        salvar(diario)
                    elif movimento in diario:
                        diario[movimento].pop("sem_conferir", None)
                        salvar(diario)
                    return
                # The lines being sent may land even if the answer is lost: from now on they are
                # the bridge's, so they never go to Preço Certo as the seller's ``defeito``.
                todos = conhecidos | prefixos(bloco)
                if movimento not in diario:
                    criada.append(True)
                    _anotar(diario, movimento, numero, bloco, todos, agora(), inteiras=inteiras)
                    _guardar_apagadas(diario[movimento], conhecidas)
                else:
                    d = diario[movimento]
                    d["prefixos"] = sorted(todos | conhecidos_do_diario(d))[-DIARIO_PREFIXOS:]
                    _guardar_inteiras(d, bloco + "\n" + inteiras)
                diario[movimento].update(pendente=True, sem_conferir=indo, em=agora())
                salvar(diario)

            travada = (diario.get(movimento) or {}).get("travada")
            try:
                escreveu = gravar(client, movimento, bloco, conhecidos, tem_texto, mandou=anotar,
                                  visto=visto, travada=travada if isinstance(travada, str) else None,
                                  sem_conferir=_sem_conferir(diario.get(movimento)), vai=vai,
                                  inteiras=inteiras)
            except AuthRequired:
                raise
            except (httpx.HTTPError, SimpllisError, ValueError) as exc:
                # (``ValueError``: an answer that did not parse; the other OS go on.)
                erro: dict[str, Any] = {**base, "resultado": "erro", "erro": _erro(exc)}
                if getattr(exc, "motivo", None):
                    erro["motivo"] = exc.motivo
                if "linhas" in visto:
                    erro.update(movimento=movimento, linhas=visto["linhas"])
                resultados.append(erro)
                conta["erros"] += 1
                # Without ``linhas``, Preço Certo keeps this OS to send again, and its block is
                # newer than the journal's: the reading does not compare against the old one. With
                # them, Preço Certo follows what the bridge saw and may send nothing more, so the
                # reading keeps watching this OS (the journal has what the notes had then).
                # (A ``TextoMudou`` comes after a save, so the journal has this OS.) A save never
                # read back stays noted (``sem_conferir``, from before the save) for the next reading
                # to check; a reading of the notes (which checked it) takes it out. An OS still sent
                # to the bridge stays in the journal (``em``), even locked with no write.
                if movimento in diario:
                    if "linhas" in visto:
                        diario[movimento].pop("pendente", None)
                        diario[movimento].pop("sem_conferir", None)
                    else:
                        diario[movimento]["pendente"] = True
                    if isinstance(exc, TextoMudou):
                        diario[movimento]["travada"] = exc.texto
                    diario[movimento]["em"] = agora()
                    salvar(diario)
                continue
            resultados.append({**base, "resultado": "gravada", "movimento": movimento})
            conta["gravadas"] += 1
            anotar(escreveu=escreveu)
        conferidas, marcas = conferir(observacoes, diario, vistas, agora(), log)
        resultados.extend(conferidas)
        conta["conferidas"] = len(conferidas)
    except AuthRequired:
        log("O Simpllis pediu login no meio dos comentários; eles seguem depois do login.")
    _podar(diario, agora())
    salvar(diario)
    if resultados:
        contar(url_ponte, segredo, resultados, transport)
    if marcas:
        anotar_contadas(diario, marcas)
        salvar(diario)
    return conta


def resumo(conta: dict[str, int]) -> str:
    partes = []
    if conta["gravadas"]:
        partes.append(f"{conta['gravadas']} OS com as observações atualizadas no Simpllis")
    if conta["conferidas"]:
        partes.append(f"{conta['conferidas']} salva(s) por cima no Simpllis (o Preço Certo manda de novo)")
    if conta["erros"]:
        partes.append(f"{conta['erros']} com erro (tento de novo)")
    return "; ".join(partes)
