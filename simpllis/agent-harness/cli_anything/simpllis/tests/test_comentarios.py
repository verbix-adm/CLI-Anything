"""Comentários do técnico: Preço Certo → observações da OS no Simpllis (no network, no browser)."""

from __future__ import annotations

import html
import json
from urllib.parse import parse_qs

import httpx
import pytest

from cli_anything.simpllis.core import comentarios as com
from cli_anything.simpllis.core import movimentos, ponte
from cli_anything.simpllis.tests.test_core import _client, _simpllis
from cli_anything.simpllis.tests.test_ponte import SEGREDO, URL, _cenario

ID1 = "11111111-2222-4333-8444-555555555555"
ID2 = "22222222-2222-4333-8444-555555555555"
MODELO = ("Valor do aparelho a vista:\r\n\r\nAparelho na troca:\r\n"
          "Forma de pagamento negociada: pix")
BLOCO = "Comentários do técnico:\n17/12 14:32 Pedro: troquei a tela\n17/12 15:10 Pedro: testar Face ID"
K = com.prefixos(BLOCO)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPLLIS_HOME", str(tmp_path / "home"))
    yield


# ── the block inside the notes ──────────────────────────────────────────
def test_poe_o_bloco_no_fim_sem_mexer_no_que_o_vendedor_escreveu():
    novo = com.trocar_bloco(MODELO, BLOCO, K)
    assert novo == MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n")
    assert com.sem_bloco(novo) == MODELO.replace("\r\n", "\n")
    assert com.normal(com.bloco_de(novo, K)) == com.normal(BLOCO)
    # Notes without text: only the block. Same block again: nothing changes.
    assert com.trocar_bloco("", BLOCO, K) == BLOCO.replace("\n", "\r\n")
    assert com.trocar_bloco(novo, BLOCO, K) == novo


def test_linha_do_vendedor_no_mesmo_formato_fica():
    """Only lines the bridge wrote are the block: the seller's line below it, same shape, stays."""
    maria = "18/12 10:15 Maria: cliente retira sábado"
    obs = MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n") + "\r\n" + maria
    assert com.bloco_de(obs, K) == BLOCO
    assert com.trocar_bloco(obs, BLOCO, K) == obs
    so_um = "Comentários do técnico:\n17/12 14:32 Pedro: troquei a tela"
    assert com.trocar_bloco(obs, so_um, K) == (
        MODELO + "\r\n\r\n" + so_um.replace("\n", "\r\n") + "\r\n" + maria)
    assert com.trocar_bloco(obs, "", K) == MODELO + "\r\n\r\n" + maria
    # With what the bridge wrote known, the seller's line is the seller's (Preço Certo sees it).
    assert com.sem_bloco(obs, K).endswith(maria)
    # A line Preço Certo says was a comment (deleted since) goes, even after a lost journal.
    velho = "17/12 09:00 Pedro: velho"
    obs = MODELO + "\r\n\r\nComentários do técnico:\r\n" + velho
    assert com.trocar_bloco(obs, BLOCO, K | com.prefixos(velho)) == (
        MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n"))


def test_troca_o_bloco_no_lugar_e_guarda_o_texto_de_depois():
    velho = "Comentários do técnico:\r\n17/12 14:32 Pedro: troquei a tela"
    obs = MODELO + "\r\n\r\n" + velho + "\r\nCliente pediu nota fiscal"
    novo = com.trocar_bloco(obs, BLOCO, K)
    assert novo == MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n") + "\r\nCliente pediu nota fiscal"
    assert com.sem_bloco(novo) == (MODELO + "\r\n\r\nCliente pediu nota fiscal").replace("\r\n", "\n")


def test_sem_comentarios_o_bloco_sai_com_a_linha_que_o_separava():
    obs = MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n") + "\r\n"
    assert com.trocar_bloco(obs, "", K) == MODELO
    meio = MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n") + "\r\nCliente pediu nota fiscal"
    assert com.trocar_bloco(meio, "", K) == MODELO + "\r\n\r\nCliente pediu nota fiscal"
    # Nothing to take out: the notes come back untouched (even with "\n" line breaks).
    assert com.trocar_bloco("só texto\nsegunda linha", "", K) == "só texto\nsegunda linha"
    assert com.sem_bloco("só texto\nsegunda linha") == "só texto\nsegunda linha"


def test_bloco_repetido_vira_um_so():
    obs = BLOCO + "\n\nmeio\n\n" + BLOCO
    assert com.normal(com.bloco_de(obs, K)) != com.normal(BLOCO)
    novo = com.trocar_bloco(obs, BLOCO, K)
    assert com.normal(com.bloco_de(novo, K)) == com.normal(BLOCO)
    assert "meio" in novo


def test_bloco_fora_do_formato_nao_vai():
    assert com.bloco_valido("") and com.bloco_valido(BLOCO)
    assert not com.bloco_valido("Comentários do técnico:")
    assert not com.bloco_valido("17/12 14:32 Pedro: x")
    assert not com.bloco_valido("Comentários do técnico:\n17/12 14:32 Pedro: x\nlinha solta")


def test_normal_ignora_quebras_mas_nao_entidades():
    assert com.normal("a & b\r\nc  \r\n") == com.normal("a & b\nc")
    # The edit screen's value is already unescaped: "&amp;" there means the save escaped the text.
    assert com.normal("a &amp; b") != com.normal("a & b")


def test_linha_do_vendedor_no_meio_do_bloco_nao_deixa_comentario_para_tras():
    """A seller line (or a blank one) typed between two comment lines: the bridge's lines are found
    wherever they are, the block goes back together where its header was, and the seller's line
    stays, after it. Deleting a comment then really takes it out."""
    l1, l2 = BLOCO.split("\n")[1:]
    obs = "\r\n".join(["pix", "", com.CABECALHO, l1, "cliente aprovou", "", l2, "retira sábado"])
    assert com.sem_bloco(obs, K) == "pix\n\ncliente aprovou\n\nretira sábado"
    novo = com.trocar_bloco(obs, BLOCO, K)
    assert novo == "\r\n".join(["pix", "", com.CABECALHO, l1, l2, "cliente aprovou", "", "retira sábado"])
    so_um = com.trocar_bloco(obs, com.CABECALHO + "\n" + l1, K)
    assert l2 not in so_um and so_um.count(l1) == 1 and "cliente aprovou" in so_um
    # Two runs never pass for the block (the journal's check puts it back together).
    assert com.normal(com.bloco_de(obs, K)) != com.normal(BLOCO)
    assert com.normal(com.bloco_de(novo, K)) == com.normal(BLOCO)


# ── Simpllis ────────────────────────────────────────────────────────────
class Simpllis:
    """Mock of the OS edit screen (notes field) and of the notes update, keeping the notes."""

    def __init__(self, notas: dict[str, str], *, sem_campo=(), nao_guarda=(), falha=(), extra=None, corta=None,
                 escapa=False, cai_depois=()):
        self.notas = dict(notas)
        self.cai_depois = set(cai_depois)  # the screen fails once the notes were saved
        self.escapa = escapa  # a save that HTML-escapes the text
        self.extra = extra or {}
        self.sem_campo, self.nao_guarda, self.falha = set(sem_campo), set(nao_guarda), set(falha)
        self.corta = corta  # a save that cuts the text at this character
        self.gravacoes: list[tuple[str, str]] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == movimentos.DETALHE_PATH:
            mid = str(json.loads(req.content)["id"])
            if mid in self.falha or (mid in self.cai_depois and any(g[0] == mid for g in self.gravacoes)):
                return httpx.Response(500, text="erro")
            campo = "" if mid in self.sem_campo else (
                '<input type="hidden" id="observacaoMovimento" name="observacao_movimento" '
                f'value="{html.escape(self.notas.get(mid, ""), quote=True)}">')
            corpo = f"<html>{self.extra.get(mid, '')}{campo}</html>"
            return httpx.Response(200, text=corpo, headers={"content-type": "text/html"})
        if req.url.path == com.OBS_PATH:
            assert req.headers["content-type"].startswith("application/x-www-form-urlencoded")
            form = {k: v[0] for k, v in parse_qs(req.content.decode(), keep_blank_values=True).items()}
            assert set(form) == {"id_movimento", "obs_movimento"}
            self.gravacoes.append((form["id_movimento"], form["obs_movimento"]))
            if form["id_movimento"] not in self.nao_guarda:
                obs = form["obs_movimento"]
                obs = html.escape(obs) if self.escapa else obs
                self.notas[form["id_movimento"]] = obs.split(self.corta)[0] if self.corta else obs
            return httpx.Response(200, json=[])
        raise AssertionError(req.url.path)


def test_gravar_le_troca_salva_e_confere():
    s = Simpllis({"30029093": MODELO + " & café"})
    client = _client(s)
    assert com.gravar(client, "30029093", BLOCO, set()) is True
    [(mid, obs)] = s.gravacoes
    assert mid == "30029093"
    assert obs == MODELO + " & café\r\n\r\n" + BLOCO.replace("\n", "\r\n")
    # Already there: reads, does not save again.
    assert com.gravar(client, "30029093", BLOCO, set()) is False
    assert len(s.gravacoes) == 1


def test_gravar_nao_escreve_por_cima_de_uma_leitura_ruim():
    s = Simpllis({"1": MODELO, "2": ""}, sem_campo={"1"})
    client = _client(s)
    with pytest.raises(com.SimpllisError, match="não achei as observações"):
        com.gravar(client, "1", BLOCO, set())
    # The screen says empty, but the notes are known to have text: refuse.
    with pytest.raises(com.SimpllisError, match="vieram vazias"):
        com.gravar(client, "2", BLOCO, set(), tem_texto=True)
    with pytest.raises(com.SimpllisError, match="fora do formato"):
        com.gravar(client, "2", "texto solto", set())
    assert s.gravacoes == []


def test_gravar_confere_que_o_simpllis_guardou():
    s = Simpllis({"1": MODELO}, nao_guarda={"1"})
    with pytest.raises(com.SimpllisError, match="não guardou"):
        com.gravar(_client(s), "1", BLOCO, set())
    # A save that cut the text (block in the middle: the seller's line after it is lost) is an error.
    meio = BLOCO.replace("\n", "\r\n") + "\r\nretira sábado ~ às 10h"
    s = Simpllis({"1": meio}, corta="~")
    with pytest.raises(com.TextoMudou, match="cortou as observações"):
        com.gravar(_client(s), "1", "Comentários do técnico:\n17/12 14:32 Pedro: troquei a tela", K)


def test_gravar_percebe_o_simpllis_que_escapou_o_texto():
    s = Simpllis({"1": 'Pix & cartão, tela 6.1"'}, escapa=True)
    with pytest.raises(com.TextoMudou, match="mudou o texto do vendedor") as exc:
        com.gravar(_client(s), "1", BLOCO, set())
    assert exc.value.texto == "Pix &amp; cartão, tela 6.1&quot;"


def test_simpllis_que_mudou_o_texto_trava_a_os_ate_mexerem_nas_observacoes():
    """A second save would change the seller's text once more, and a later round would take the
    changed text as right: the bridge stops writing on that OS and says why, until someone edits it."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": 'Pix & cartão'}, escapa=True)
    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    [r] = pc.resultados
    assert r["resultado"] == "erro" and r["motivo"] == "texto_mudou"
    assert r["movimento"] == "30029093" and r["linhas"] == sorted(K)
    assert diario["30029093"]["travada"] == "Pix &amp; cartão" and len(s.gravacoes) == 1
    # Next time Preço Certo asks the same: the block is already there, but the seller's text is still
    # the changed one, so it does not count as written (Preço Certo keeps the warning) and nothing is
    # written.
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    [r] = pc.resultados
    assert r["resultado"] == "erro" and r["motivo"] == "texto_mudou" and r["linhas"] == sorted(K)
    assert len(s.gravacoes) == 1 and diario["30029093"]["travada"] == "Pix &amp; cartão"
    # A new comment: nothing is written, same reason.
    pc.lote = {"os": [_os("29093", "30029093", bloco=BLOCO + "\n17/12 16:00 Pedro: pronto")]}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2100.0)
    assert len(s.gravacoes) == 1 and pc.resultados[0]["motivo"] == "texto_mudou"
    # The error told Preço Certo which lines are there, so the reading keeps watching this OS: an
    # old page that erases the block is told (nothing is written by the bridge on its own).
    pc.lote = {"os": []}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": "Pix"}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0 + com.CURA_ESPERA_S + 1)
    assert pc.resultados == [{"resultado": "conferida", "numero": "29093", "movimento": "30029093", "linhas": []}]
    assert len(s.gravacoes) == 1
    # Someone fixed the notes in Simpllis: the bridge writes again.
    s.escapa = False
    s.notas["30029093"] = "Pix e cartão\r\n\r\n" + BLOCO.replace("\n", "\r\n")
    pc.lote = {"os": [_os("29093", "30029093", bloco="Comentários do técnico:\n17/12 14:32 Pedro: troquei a tela")]}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 9000.0)
    assert pc.resultados[0]["resultado"] == "gravada" and "travada" not in diario["30029093"]
    assert s.notas["30029093"] == "Pix e cartão\r\n\r\nComentários do técnico:\r\n17/12 14:32 Pedro: troquei a tela"


def test_os_travada_com_o_bloco_certo_conta_como_gravada_depois_que_mexem():
    """Notes that already have the block count as written only once the seller's text is no longer the
    one Simpllis changed."""
    obs = "Pix &amp; cartão\r\n\r\n" + BLOCO.replace("\n", "\r\n")
    s = Simpllis({"1": obs})
    with pytest.raises(com.TextoMudou):
        com.gravar(_client(s), "1", BLOCO, set(), travada="Pix &amp; cartão")
    s.notas["1"] = obs.replace("&amp;", "e")
    assert com.gravar(_client(s), "1", BLOCO, set(), travada="Pix &amp; cartão") is False
    assert s.gravacoes == []


def test_gravacao_sem_conferir_que_mudou_o_texto_trava_na_volta_seguinte():
    """The save went but the read-back failed: the next round finds the block there, yet the seller's
    text is neither the one before nor the one sent (Simpllis changed it), so the OS stops instead
    of counting as written."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix & cartão"}, escapa=True, cai_depois={"30029093"})
    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    [r] = pc.resultados
    assert r["resultado"] == "erro" and "motivo" not in r and "linhas" not in r
    assert diario["30029093"]["sem_conferir"] == {"vendedor": ["Pix & cartão", "Pix & cartão"],
                                                  "antes": "", "mandado": BLOCO,
                                                  "enviado": "Pix & cartão\n\n" + BLOCO}
    assert diario["30029093"]["pendente"] is True and "travada" not in diario["30029093"]
    s.cai_depois.clear()
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    [r] = pc.resultados
    assert r["resultado"] == "erro" and r["motivo"] == "texto_mudou" and r["linhas"] == sorted(K)
    assert diario["30029093"]["travada"] == "Pix &amp; cartão" and "sem_conferir" not in diario["30029093"]
    assert len(s.gravacoes) == 1
    # Still locked the round after (no write, same reason), until someone edits the notes.
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 3000.0)
    assert pc.resultados[0]["motivo"] == "texto_mudou" and len(s.gravacoes) == 1


@pytest.mark.parametrize("trava", ["travada", "sem_conferir"])
def test_diario_cortado_no_meio_nao_esquece_a_trava(trava):
    """A save of ``ponte-comentarios.json`` cut halfway (written in place on Windows, then a power
    cut) used to load as an empty journal: the OS, whose notes already have the block, counted as
    written and Preço Certo dropped the warning while the seller's text was still the changed one.
    The journal falls back to its previous good copy, ``.bak``, and keeps the lock."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix & cartão"}, escapa=True,
                 cai_depois={"30029093"} if trava == "sem_conferir" else ())
    com.ciclo(URL, SEGREDO, _client(s), {}, com.carregar_diario(), transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0)
    assert trava in com.carregar_diario()["30029093"]
    texto = com.arquivo_diario().read_text(encoding="utf-8")
    com.arquivo_diario().write_text(texto[: len(texto) // 2], encoding="utf-8")
    diario = com.carregar_diario()
    assert trava in diario["30029093"]
    s.cai_depois.clear()
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    [r] = pc.resultados
    assert r["resultado"] == "erro" and r["motivo"] == "texto_mudou"
    assert len(s.gravacoes) == 1 and diario["30029093"]["travada"] == "Pix &amp; cartão"
    assert com.carregar_diario()["30029093"]["travada"] == "Pix &amp; cartão", "the next save mends the file"


def test_gravacao_sem_conferir_que_deu_certo_ou_nao_foi_segue_normal():
    """The read-back failed, but the seller's text is the one sent (the save went fine) or the one
    before (the save did not go): the next round goes on as usual."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix & cartão"}, cai_depois={"30029093"})
    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    assert pc.resultados[0]["resultado"] == "erro" and "sem_conferir" in diario["30029093"]
    s.cai_depois.clear()
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["resultado"] == "gravada" and len(s.gravacoes) == 1
    assert "sem_conferir" not in diario["30029093"] and "pendente" not in diario["30029093"]
    # The save did not go (Simpllis kept the old notes) and the read-back failed: written again.
    pc = PrecoCerto({"os": [_os("29100", "30029100")]})
    s = Simpllis({"30029100": "Pix & cartão"}, nao_guarda={"30029100"}, cai_depois={"30029100"})
    diario = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    s.cai_depois.clear()
    s.nao_guarda.clear()
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["resultado"] == "gravada" and len(s.gravacoes) == 2
    assert s.notas["30029100"] == "Pix & cartão\r\n\r\n" + BLOCO.replace("\n", "\r\n")


def test_primeira_gravacao_sem_resposta_tambem_e_conferida():
    """The first save on an OS (nothing in the journal yet) went, but the POST failed after it: the
    next round checks the seller's text too."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix & cartão"}, escapa=True)

    def post_cai(req):
        resp = s(req)
        return httpx.Response(500, text="erro") if req.url.path == com.OBS_PATH else resp

    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(post_cai), {}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0)
    assert pc.resultados[0]["resultado"] == "erro" and len(s.gravacoes) == 1
    assert diario["30029093"]["pendente"] is True
    assert diario["30029093"]["sem_conferir"]["vendedor"] == ["Pix & cartão", "Pix & cartão"]
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["motivo"] == "texto_mudou" and len(s.gravacoes) == 1
    assert diario["30029093"]["travada"] == "Pix &amp; cartão"


def test_login_entre_a_gravacao_e_a_leitura_tambem_e_conferido():
    """Simpllis asked for login after the save, before the read-back: the next round (after the login)
    checks the seller's text too."""
    pc = PrecoCerto({"os": [_os("29100", "30029100")]})
    s = Simpllis({"30029100": "Pix & cartão"}, escapa=True)

    def login_depois(req):
        if req.url.path == movimentos.DETALHE_PATH and s.gravacoes:
            return httpx.Response(200, text='<form><input type="password" name="senha"></form>',
                                  headers={"content-type": "text/html"})
        return s(req)

    diario: dict = {}
    logs: list = []
    com.ciclo(URL, SEGREDO, _client(login_depois), {}, diario, transport=httpx.MockTransport(pc),
              log=logs.append, agora=lambda: 1000.0)
    assert "pediu login" in logs[-1] and pc.resultados == []
    assert diario["30029100"]["pendente"] is True and "sem_conferir" in diario["30029100"]
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["motivo"] == "texto_mudou" and len(s.gravacoes) == 1


def test_gravacao_que_parou_no_meio_por_qualquer_motivo_tambem_e_conferida():
    """The save went, but something unexpected stopped it before the read-back (here the answer to
    the save was not JSON; the process could also have been closed): what to check was noted before
    the save, so the next round still sees the changed seller's text. The other OS of the round go on."""
    pc = PrecoCerto({"os": [_os("29093", "30029093"), _os("29100", "30029100", ids=(ID2,))]})
    s = Simpllis({"30029093": "Pix & cartão", "30029100": MODELO}, escapa=True)

    def resposta_quebrada(req):
        resp = s(req)
        if req.url.path == com.OBS_PATH and "30029093" in req.content.decode():
            return httpx.Response(200, text="Notice: x []", headers={"content-type": "application/json"})
        return resp

    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(resposta_quebrada), {}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0)
    assert [(r["numero"], r["resultado"]) for r in pc.resultados] == [("29093", "erro"), ("29100", "gravada")]
    assert diario["30029093"]["pendente"] is True and "sem_conferir" in diario["30029093"]
    pc.lote = {"os": [_os("29093", "30029093")]}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["motivo"] == "texto_mudou"
    assert [g[0] for g in s.gravacoes] == ["30029093", "30029100"]


def test_gravacao_sem_conferir_que_cortou_o_texto_trava():
    """A save that cut the text (at a character, say) takes the bridge's lines with it when the cut
    is in the seller's text; with the block in the middle, the seller's text after it goes. Either
    way the next round stops the OS instead of writing the block on top."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "retira sábado ~ às 10h"}, corta="~", cai_depois={"30029093"})
    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    assert s.notas["30029093"] == "retira sábado "
    s.cai_depois.clear()
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["motivo"] == "texto_mudou" and len(s.gravacoes) == 1

    l1 = BLOCO.split("\n")[1]
    velho = com.CABECALHO + "\n" + l1
    meio = "pix\r\n\r\n" + velho.replace("\n", "\r\n") + "\r\nretira ~ às 10h"
    pc = PrecoCerto({"os": [_os("29100", "30029100")]})
    s = Simpllis({"30029100": meio}, corta="~", cai_depois={"30029100"})
    diario = {"30029100": {"numero": "29100", "bloco": velho, "prefixos": sorted(com.prefixos(velho)),
                           "em": 900.0}}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    s.cai_depois.clear()
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["motivo"] == "texto_mudou" and len(s.gravacoes) == 1


def test_gravacao_sem_conferir_cortada_numa_linha_nova_trava():
    """A save cut by length right at the start of the new comment line leaves the block from before
    there; but the notes are a cut of what was sent (the seller's line after the block is gone), so
    the OS stops all the same."""
    l1 = BLOCO.split("\n")[1]
    velho = com.CABECALHO + "\n" + l1
    notas = "pix\r\n\r\n" + velho.replace("\n", "\r\n") + "\r\nretira sábado às 10h"
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": notas}, cai_depois={"30029093"})

    def corta_no_tamanho(req):
        resp = s(req)
        if req.url.path == com.OBS_PATH:
            enviado = s.notas["30029093"]
            s.notas["30029093"] = enviado[:len(notas) - len("\r\nretira sábado às 10h") + len("\r\n17/12 15")]
        return resp

    diario: dict = {"30029093": {"numero": "29093", "bloco": velho, "prefixos": sorted(com.prefixos(velho)),
                                 "em": 900.0}}
    com.ciclo(URL, SEGREDO, _client(corta_no_tamanho), {}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0)
    assert s.notas["30029093"].endswith(l1 + "\r\n17/12 15")
    s.cai_depois.clear()
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["motivo"] == "texto_mudou" and len(s.gravacoes) == 1


def test_gravacao_recusada_nao_fica_para_conferir():
    """Simpllis asked for login (or answered 4xx) to the save: it surely did not go, so a seller's
    edit meanwhile does not stop the OS."""
    for recusa_com in (401, 422):
        pc = PrecoCerto({"os": [_os("29093", "30029093")]})
        s = Simpllis({"30029093": "Pix"})

        def recusa(req, recusa_com=recusa_com):
            if req.url.path == com.OBS_PATH:
                return httpx.Response(recusa_com, text="erro")
            return s(req)

        diario: dict = {}
        com.ciclo(URL, SEGREDO, _client(recusa), {}, diario, transport=httpx.MockTransport(pc),
                  agora=lambda: 1000.0)
        # The first save on this OS: nothing of it is there, so nothing of it stays noted.
        assert "30029093" not in diario, recusa_com
        if recusa_com == 422:
            # Read and not saved: Preço Certo gets the lines that are there.
            assert pc.resultados[0]["linhas"] == [] and pc.resultados[0]["movimento"] == "30029093"
        s.notas["30029093"] = "Pix\r\nPago 17/12"
        pc.resultados.clear()
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
        assert pc.resultados[0]["resultado"] == "gravada", recusa_com
        assert s.notas["30029093"] == "Pix\r\nPago 17/12\r\n\r\n" + BLOCO.replace("\n", "\r\n")


def test_texto_do_vendedor_no_fim_da_linha_da_ponte_fica():
    """The seller clicks at the end of the notes (the bridge's last line, no line break after it)
    and types: those words are theirs. The comment is still whole there (nothing to tell Preço
    Certo), the words go to Preço Certo as the seller's, and every rewrite keeps them, on their own
    line right after the block."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix"})
    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    s.notas["30029093"] += " - cliente pagou 50% no pix"
    d = diario["30029093"]
    defeito = com.sem_bloco(s.notas["30029093"], com.conhecidos_do_diario(d), d["bloco"])
    assert "cliente pagou 50% no pix" in defeito and "Pedro" not in defeito
    assert com.linhas_presentes(s.notas["30029093"], com.conhecidos_do_diario(d), d["bloco"]) == sorted(K)
    pc.lote = {"os": []}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": s.notas["30029093"]}, diario,
              transport=httpx.MockTransport(pc), log=lambda _: None, agora=lambda: 1000.0 + 31 * 60)
    assert pc.resultados == []
    # Preço Certo sends the OS again (the same block, or one more comment): the words stay.
    novo = BLOCO + "\n17/12 16:00 Pedro: pronto"
    for bloco, agora in ((BLOCO, 4000.0), (novo, 5000.0)):
        pc.lote = {"os": [_os("29093", "30029093", bloco=bloco)]}
        pc.resultados.clear()
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda a=agora: a)
        assert pc.resultados[0]["resultado"] == "gravada"
        assert s.notas["30029093"] == ("Pix\r\n\r\n" + bloco.replace("\n", "\r\n")
                                       + "\r\n - cliente pagou 50% no pix")
    # Without that comment, its line goes and the words stay.
    pc.lote = {"os": [_os("29093", "30029093", bloco=com.CABECALHO + "\n" + BLOCO.split("\n")[1],
                          conhecidas=[BLOCO.split("\n")[2]])]}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 6000.0)
    assert s.notas["30029093"].endswith("troquei a tela\r\n - cliente pagou 50% no pix")


def test_linha_da_ponte_que_o_vendedor_mudou_fica_como_ele_deixou():
    """A comment line the seller changed some other way is all theirs: it stays as they left it, and
    the comment goes again in the block (the line is not the comment any more)."""
    l2 = BLOCO.split("\n")[2]
    mudada = l2.replace("Face ID", "Touch ID e trocar a bateria")
    notas = "Pix\r\n\r\n" + BLOCO.replace("\n", "\r\n").replace(l2, mudada)
    d = {"numero": "29093", "bloco": BLOCO, "prefixos": sorted(K), "em": 900.0}
    assert com.sem_bloco(notas, com.conhecidos_do_diario(d), BLOCO) == "Pix\n\n" + mudada
    pc = PrecoCerto({"os": []})
    s = Simpllis({"30029093": notas})
    diario: dict = {"30029093": d}
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": notas}, diario, transport=httpx.MockTransport(pc),
              log=lambda _: None, agora=lambda: 1000.0 + 31 * 60)
    [r] = pc.resultados
    assert r["resultado"] == "conferida" and r["linhas"] == [com.prefixo(BLOCO.split("\n")[1])]
    pc.lote = {"os": [_os("29093", "30029093")]}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 4000.0)
    assert pc.resultados[0]["resultado"] == "gravada"
    assert s.notas["30029093"] == "Pix\r\n\r\n" + BLOCO.replace("\n", "\r\n") + "\r\n" + mudada


def test_linhas_da_ponte_juntadas_pelo_vendedor_continuam_da_ponte():
    """A Backspace at the start of a comment line (or of the first one, onto the header) joins them:
    each part is still the bridge's, never the seller's ``defeito``, and the rewrite puts the block
    back once, with nothing printed twice."""
    l1, l2 = BLOCO.split("\n")[1:]
    for juntas in ([com.CABECALHO, l1 + l2], [com.CABECALHO + l1, l2], [com.CABECALHO + " " + l1 + " " + l2]):
        notas = "Pix\r\n\r\n" + "\r\n".join(juntas)
        assert com.sem_bloco(notas, K, BLOCO) == "Pix", juntas
        assert com.linhas_presentes(notas, K, BLOCO) == sorted(K)
        pc = PrecoCerto({"os": [_os("29093", "30029093")]})
        s = Simpllis({"30029093": notas})
        diario: dict = {"30029093": {"numero": "29093", "bloco": BLOCO, "prefixos": sorted(K), "em": 900.0}}
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
        assert pc.resultados[0]["resultado"] == "gravada"
        assert s.notas["30029093"] == "Pix\r\n\r\n" + BLOCO.replace("\n", "\r\n"), juntas


def test_apagado_cortado_nas_observacoes_ainda_conta_como_la():
    """A deleted comment cut short in the notes is still there to come out: it counts as there, so
    Preço Certo keeps it on the Bancada (and the bridge takes it out once it can)."""
    l1, l2 = BLOCO.split("\n")[1:]
    corte = com.prefixo(l2) + "tes"
    notas = "garantia 90 dias 👍\r\n\r\n" + "\r\n".join([com.CABECALHO, l1, corte])
    pc = PrecoCerto({"os": [_os("29093", "30029093", bloco=com.CABECALHO + "\n" + l1, removidos=(ID2,),
                                conhecidas=[l2])]})
    s = Simpllis({"30029093": notas})
    diario: dict = {"30029093": {"numero": "29093", "bloco": BLOCO, "prefixos": sorted(K), "em": 900.0}}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    [r] = pc.resultados
    assert r["motivo"] == "texto_do_vendedor" and s.gravacoes == []
    assert r["linhas"] == sorted(K)
    s.notas["30029093"] = s.notas["30029093"].replace(" 👍", "")
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["resultado"] == "gravada"
    assert s.notas["30029093"] == "garantia 90 dias\r\n\r\n" + com.CABECALHO + "\r\n" + l1


def test_bloco_de_antes_da_gravacao_sem_conferir_nao_e_texto_inteiro():
    """``sem_conferir["antes"]`` is what was read (maybe a line Simpllis cut): it never counts as a
    comment's full text, so a cut line still does not count as there, and the seller's words after
    the whole comment are split off at the whole comment."""
    l1, l2 = BLOCO.split("\n")[1:]
    corte = com.prefixo(l2) + "tes"
    notas = "pix\r\n\r\n" + "\r\n".join([com.CABECALHO, l1, corte])
    s = Simpllis({"1": notas})

    def recusa(req):
        if req.url.path == com.OBS_PATH:
            return httpx.Response(422, text="erro")
        return s(req)

    sem_conferir = {"vendedor": ["pix", "pix"], "antes": com.normal("\n".join([com.CABECALHO, l1, corte])),
                    "mandado": com.normal(BLOCO), "enviado": com.normal("pix\n\n" + BLOCO)}
    visto: dict = {}
    with pytest.raises(com.SimpllisHTTPError):
        com.gravar(_client(recusa), "1", BLOCO, set(K), visto=visto, sem_conferir=sem_conferir)
    assert visto["linhas"] == [com.prefixo(l1)]
    # Even a cut known as a full text: the split is at the longest one, every time.
    notas = "Pix\r\n\r\n" + "\r\n".join([com.CABECALHO, l1, l2 + " - cliente ok"])
    assert com.trocar_bloco(notas, BLOCO, set(K), l2[:-len(" Face ID")]) == (
        "Pix\r\n\r\n" + BLOCO.replace("\n", "\r\n") + "\r\n - cliente ok")


def test_linha_mudada_de_um_comentario_apagado_continua_do_vendedor_na_leitura():
    """A comment line the seller changed stays theirs after that comment is deleted: the journal
    keeps the comment lines Preço Certo sent in full, so the reading decides like the write did
    (no ``conferida`` every 30 minutes bringing the deleted comment back), and the line stays in
    the seller's ``defeito``."""
    l1, l2 = BLOCO.split("\n")[1:]
    mudada = l2.replace("testar Face ID", "testar o Face ID do cliente")
    so_l1 = com.CABECALHO + "\n" + l1
    s = Simpllis({"30029093": "Pix\r\n\r\n" + BLOCO.replace("\n", "\r\n") + "\r\n" + mudada})
    diario: dict = {"30029093": {"numero": "29093", "bloco": BLOCO, "prefixos": sorted(K), "em": 900.0}}
    pc = PrecoCerto({"os": [_os("29093", "30029093", bloco=so_l1, removidos=(ID2,), conhecidas=[l2])]})
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 10_000.0)
    assert pc.resultados[0]["resultado"] == "gravada"
    assert s.notas["30029093"] == "Pix\r\n\r\n" + so_l1.replace("\n", "\r\n") + "\r\n" + mudada
    d = diario["30029093"]
    assert com.sem_bloco(s.notas["30029093"], com.conhecidos_do_diario(d), com.inteiras_do_diario(d)) == (
        "Pix\n\n" + mudada)
    pc.lote = {"os": []}
    for volta in range(1, 4):
        pc.resultados.clear()
        com.ciclo(URL, SEGREDO, _client(s), {"30029093": s.notas["30029093"]}, diario,
                  transport=httpx.MockTransport(pc), log=lambda _: None, agora=lambda v=volta: 10_000.0 + v * 31 * 60)
        assert pc.resultados == []


def test_comentario_juntado_na_linha_do_vendedor_vira_dele():
    """A Backspace at the start of a comment line right below a seller's line joins it onto theirs:
    that line is the seller's now (as a comment line they changed), stays as they left it, and the
    comment goes again in the block."""
    l1, l2 = BLOCO.split("\n")[1:]
    notas = "\r\n".join(["Pix", "", com.CABECALHO, l1, "cliente aprovou" + l2])
    assert com.sem_bloco(notas, K, BLOCO) == "Pix\n\ncliente aprovou" + l2
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": notas})
    diario: dict = {"30029093": {"numero": "29093", "bloco": BLOCO, "prefixos": sorted(K), "em": 900.0}}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    assert s.notas["30029093"] == "\r\n".join(["Pix", "", com.CABECALHO, l1, l2, "cliente aprovou" + l2])


def test_corte_dentro_do_comeco_da_linha_para_a_os():
    """A save Simpllis cut inside the start of the new comment line ("17/12 15:1") or inside the
    header leaves a piece the bridge cannot tell from the seller's text ("17/12" may be theirs): it
    is left alone, and the OS stops (``texto_mudou``) until someone fixes the notes."""
    l1, l2 = BLOCO.split("\n")[1:]
    velho = com.CABECALHO + "\n" + l1
    for notas, sobra in (("pix\r\n\r\n" + velho.replace("\n", "\r\n"), "\r\n17/12 15:1"),
                         ("pix", "\r\n\r\nComentários do t")):
        pc = PrecoCerto({"os": [_os("29093", "30029093")]})
        s = Simpllis({"30029093": notas})
        limite = len(notas) + len(sobra)

        def corta_no_tamanho(req, s=s, limite=limite):
            resp = s(req)
            if req.url.path == com.OBS_PATH:
                s.notas["30029093"] = s.notas["30029093"][:limite]
            return resp

        diario: dict = ({"30029093": {"numero": "29093", "bloco": velho, "prefixos": sorted(com.prefixos(velho)),
                                      "em": 900.0}} if "Pedro" in notas else {})
        com.ciclo(URL, SEGREDO, _client(corta_no_tamanho), {}, diario, transport=httpx.MockTransport(pc),
                  agora=lambda: 1000.0)
        [r] = pc.resultados
        assert r["motivo"] == "texto_mudou" and "cortou" in r["erro"], r
        assert s.notas["30029093"] == notas + sobra
        assert diario["30029093"]["travada"] == com.normal(com.sem_bloco(notas + sobra, K | com.prefixos(velho), BLOCO))
        pc.resultados.clear()
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
        assert pc.resultados[0]["motivo"] == "texto_mudou" and len(s.gravacoes) == 1


def test_gravacao_recusada_numa_os_do_diario_guarda_o_bloco_de_antes():
    """A refused save on an OS the journal already has: the journal keeps the block written before
    (the reading goes on comparing with it) and drops what was to be checked."""
    l1 = BLOCO.split("\n")[1]
    velho = com.CABECALHO + "\n" + l1
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix\r\n\r\n" + velho.replace("\n", "\r\n")})

    def recusa(req):
        if req.url.path == com.OBS_PATH:
            return httpx.Response(422, text="erro")
        return s(req)

    diario: dict = {"30029093": {"numero": "29093", "bloco": velho, "prefixos": sorted(com.prefixos(velho)),
                                 "em": 900.0}}
    com.ciclo(URL, SEGREDO, _client(recusa), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    d = diario["30029093"]
    assert d["bloco"] == velho and "sem_conferir" not in d and "pendente" not in d
    assert pc.resultados[0]["linhas"] == [com.prefixo(l1)]


def test_primeira_gravacao_recusada_nao_vira_conferida():
    """Nothing of a refused first save was written: while Preço Certo does not send the OS (its
    hourly wait after failures), the reading has nothing to tell."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix"})

    def recusa(req):
        if req.url.path == com.OBS_PATH:
            return httpx.Response(422, text="erro")
        return s(req)

    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(recusa), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    pc.lote = {"os": []}
    pc.resultados.clear()
    logs: list[str] = []
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": "Pix"}, diario, transport=httpx.MockTransport(pc),
              log=logs.append, agora=lambda: 2000.0)
    assert pc.resultados == [] and logs == []


def test_os_travada_sem_conferir_nao_manda_o_comentario_no_defeito():
    """A save whose answer was lost (500) after Simpllis escaped the seller's text: the OS stops, and
    the new comment line, which may be there, is the bridge's from before the save: it never goes to
    Preço Certo as the seller's ``defeito``."""
    l1 = BLOCO.split("\n")[1]
    velho = com.CABECALHO + "\n" + l1
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix & cartão\r\n\r\n" + velho.replace("\n", "\r\n")}, escapa=True)

    def post_500_depois_de_gravar(req):
        resp = s(req)
        return httpx.Response(500, text="erro") if req.url.path == com.OBS_PATH else resp

    diario: dict = {"30029093": {"numero": "29093", "bloco": velho, "prefixos": sorted(com.prefixos(velho)),
                                 "em": 900.0}}
    com.ciclo(URL, SEGREDO, _client(post_500_depois_de_gravar), {}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0)
    defeito = com.sem_bloco(s.notas["30029093"], com.conhecidos_do_diario(diario["30029093"]))
    assert defeito == "Pix &amp; cartão", defeito
    for agora in (2000.0, 90_000.0):
        pc.resultados.clear()
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda a=agora: a)
        assert pc.resultados[0]["motivo"] == "texto_mudou"
        defeito = com.sem_bloco(s.notas["30029093"], com.conhecidos_do_diario(diario["30029093"]))
        assert defeito == "Pix &amp; cartão", defeito


def test_linha_cortada_pelo_simpllis_nao_conta_como_la():
    """A save Simpllis cut by length inside the new comment line: only "…Pedro: tes" is there for the
    customer, so that comment is not in the notes (Preço Certo sends it again), on the read-back
    and on the readings after it."""
    l1, l2 = BLOCO.split("\n")[1:]
    velho = com.CABECALHO + "\n" + l1
    notas = "pix\r\n\r\n" + velho.replace("\n", "\r\n")
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": notas})
    limite = len(notas) + len("\r\n" + com.prefixo(l2) + "tes")

    def corta_no_tamanho(req):
        resp = s(req)
        if req.url.path == com.OBS_PATH:
            s.notas["30029093"] = s.notas["30029093"][:limite]
        return resp

    diario: dict = {"30029093": {"numero": "29093", "bloco": velho, "prefixos": sorted(com.prefixos(velho)),
                                 "em": 900.0}}
    com.ciclo(URL, SEGREDO, _client(corta_no_tamanho), {}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0)
    assert s.notas["30029093"].endswith(com.prefixo(l2) + "tes")
    [r] = pc.resultados
    assert r["resultado"] == "erro" and r["linhas"] == [com.prefixo(l1)]
    # Preço Certo waits before sending it again; the reading tells it the same.
    pc.lote = {"os": []}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": s.notas["30029093"]}, diario,
              transport=httpx.MockTransport(pc), log=lambda _: None, agora=lambda: 1000.0 + 31 * 60)
    [r] = pc.resultados
    assert r["resultado"] == "conferida" and r["linhas"] == [com.prefixo(l1)]


def test_gravacao_sem_conferir_com_o_bloco_de_antes_la_nao_foi():
    """A save with no answer (500) that did not go: the notes still have the block from before (not
    the one sent), so a seller's edit meanwhile is theirs and the bridge just writes. Without a block
    before (the first comment) nothing shows the save did not go, and the OS stops to be checked."""
    l1, l2 = BLOCO.split("\n")[1:]
    velho = com.CABECALHO + "\n" + l1
    casos = [
        # A comment added.
        ("Pix\r\n\r\n" + velho.replace("\n", "\r\n"), velho, BLOCO),
        # The last comment taken out.
        ("Pix\r\n\r\n" + velho.replace("\n", "\r\n"), velho, ""),
        # Only the seller's line typed inside the block moves out of it.
        ("Pix\r\n\r\n" + "\r\n".join([com.CABECALHO, l1, "cliente aprovou", l2]), BLOCO, BLOCO),
    ]
    for notas, no_diario, bloco in casos:
        pc = PrecoCerto({"os": [_os("29093", "30029093", bloco=bloco)]})
        s = Simpllis({"30029093": notas})

        def cai(req):
            if req.url.path == com.OBS_PATH:
                return httpx.Response(500, text="erro")
            return s(req)

        diario: dict = {"30029093": {"numero": "29093", "bloco": no_diario,
                                     "prefixos": sorted(com.prefixos(BLOCO)), "em": 900.0}}
        com.ciclo(URL, SEGREDO, _client(cai), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
        assert "sem_conferir" in diario["30029093"]
        s.notas["30029093"] = "Pago 17/12\r\n" + notas
        pc.resultados.clear()
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
        assert pc.resultados[0]["resultado"] == "gravada", (notas, bloco)
        assert com.normal(com.bloco_de(s.notas["30029093"], com.prefixos(BLOCO))) == com.normal(bloco)
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix"})

    def cai_primeira(req):
        if req.url.path == com.OBS_PATH:
            return httpx.Response(500, text="erro")
        return s(req)

    diario = {}
    com.ciclo(URL, SEGREDO, _client(cai_primeira), {}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0)
    s.notas["30029093"] = "Pix\r\nPago 17/12"
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 2000.0)
    assert pc.resultados[0]["motivo"] == "texto_mudou"


def test_os_travada_que_continua_vindo_nao_sai_do_diario():
    """Preço Certo keeps sending a locked OS (hourly): the journal keeps it past its 45 days, so the
    bridge never forgets the lock and writes over the seller's text again."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": "Pix & cartão"}, escapa=True)
    diario: dict = {}
    dia = 86_400.0
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    assert diario["30029093"]["travada"] == "Pix &amp; cartão"
    pc.lote = {"os": [_os("29093", "30029093", bloco=BLOCO + "\n17/12 16:00 Pedro: pronto")]}
    for vez in (30, 46, 47, 92):
        pc.resultados.clear()
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc),
                  agora=lambda vez=vez: 1000.0 + vez * dia)
        assert pc.resultados[0]["motivo"] == "texto_mudou", vez
        assert diario["30029093"]["travada"] == "Pix &amp; cartão", vez
    assert len(s.gravacoes) == 1


def test_tirar_o_ultimo_comentario_das_observacoes_so_com_o_bloco():
    """The notes were only the block: taking the last comment out leaves them empty, and that is right."""
    s = Simpllis({"1": BLOCO.replace("\n", "\r\n")})
    assert com.gravar(_client(s), "1", "", K, tem_texto=True) is True
    assert s.notas["1"] == ""


def test_texto_do_vendedor_com_caracteres_arriscados_nao_e_regravado():
    """The seller's text is never re-sent when a save could cut it; the comments stay in Preço Certo."""
    for texto in ("bateria < 80%", "cliente avisado 👍"):
        s = Simpllis({"1": texto})
        with pytest.raises(com.SimpllisError, match="< > ou emoji"):
            com.gravar(_client(s), "1", BLOCO, set())
        assert s.gravacoes == []
    # Only the block changes and the seller wrote nothing risky: fine (accents are fine).
    s = Simpllis({"1": "ação: trocar tela"})
    assert com.gravar(_client(s), "1", BLOCO, set()) is True


def test_erro_diz_o_motivo_e_as_linhas_que_estao_nas_observacoes():
    """Preço Certo learns why (the seller's text) and what the notes have: a deleted comment that was
    never written there stops showing as still there."""
    obs = "bateria < 80%\r\n\r\n" + "Comentários do técnico:\r\n17/12 14:32 Pedro: troquei a tela"
    pc = PrecoCerto({"os": [_os("29093", "30029093", ids=(ID1,), removidos=(ID2,), conhecidas=[
        "17/12 15:10 Pedro: testar Face ID"])]})
    s = Simpllis({"30029093": obs})
    conta = com.ciclo(URL, SEGREDO, _client(s), {}, {}, transport=httpx.MockTransport(pc))
    assert conta["erros"] == 1 and s.gravacoes == []
    [r] = pc.resultados
    assert r["motivo"] == "texto_do_vendedor" and "< > ou emoji" in r["erro"]
    assert r["movimento"] == "30029093" and r["linhas"] == ["17/12 14:32 Pedro: "]
    # No screen read (Simpllis down): no lines, no reason.
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(Simpllis({}, falha={"30029093"})), {}, {}, transport=httpx.MockTransport(pc))
    assert "linhas" not in pc.resultados[0] and "motivo" not in pc.resultados[0]


# ── ciclo ───────────────────────────────────────────────────────────────
class PrecoCerto:
    def __init__(self, lote, status_get=200, status_post=200):
        self.lote, self.status_get, self.status_post = lote, status_get, status_post
        self.resultados: list = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        assert str(req.url) == URL + "/comentarios"
        assert req.headers["authorization"] == "Bearer " + SEGREDO
        if req.method == "GET":
            return httpx.Response(self.status_get, json=self.lote)
        if self.status_post == 200:
            self.resultados.extend(json.loads(req.content)["resultados"])
        return httpx.Response(self.status_post, json={"ok": True})


def _os(numero, movimento, bloco=BLOCO, ids=(ID1,), removidos=(), conhecidas=(), observacao=False):
    return {"numero": numero, "movimento": movimento, "bloco": bloco, "ids": list(ids),
            "removidos": list(removidos), "conhecidas": list(conhecidas), "observacao": observacao}


def test_ciclo_grava_e_conta_ao_preco_certo():
    pc = PrecoCerto({"os": [_os("29093", "30029093"), _os("29100", "30029100", ids=(ID2,))]})
    s = Simpllis({"30029093": MODELO, "30029100": "x"}, falha={"30029100"})
    diario: dict = {}
    conta = com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
                      agora=lambda: 1000.0)
    assert conta == {"gravadas": 1, "erros": 1, "conferidas": 0}
    assert pc.resultados == [
        {"numero": "29093", "ids": [ID1], "removidos": [], "resultado": "gravada", "movimento": "30029093"},
        {"numero": "29100", "ids": [ID2], "removidos": [], "resultado": "erro", "erro": "Simpllis respondeu 500"},
    ]
    assert diario == {"30029093": {"numero": "29093", "bloco": BLOCO, "prefixos": sorted(K), "em": 1000.0,
                                   "inteiras": sorted(BLOCO.split("\n")[1:])}}
    assert com.carregar_diario() == diario
    assert com.resumo(conta) == "1 OS com as observações atualizadas no Simpllis; 1 com erro (tento de novo)"


def test_ciclo_sem_comentarios_tira_o_bloco():
    obs = MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n")
    pc = PrecoCerto({"os": [_os("29093", "30029093", bloco="", ids=(), removidos=(ID1,),
                                conhecidas=BLOCO.split("\n")[1:])]})
    s = Simpllis({"30029093": obs})
    diario: dict = {}  # journal lost (bridge reinstalled): Preço Certo's lines are enough
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": obs}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0)
    assert s.notas["30029093"] == MODELO
    assert pc.resultados[0]["resultado"] == "gravada" and pc.resultados[0]["removidos"] == [ID1]
    # The OS stays in the journal with an empty block: a save that brings the old block back is
    # cleaned up like any other.
    assert diario["30029093"]["bloco"] == "" and diario["30029093"]["prefixos"] == sorted(K)
    pc.lote = {"os": []}
    pc.resultados.clear()
    s.notas["30029093"] = obs  # someone saved the OS from a page opened before
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": obs}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0 + com.CURA_ESPERA_S + 1)
    # Preço Certo hears which of the bridge's lines came back (and sends the deleted ones out again).
    assert pc.resultados == [{"resultado": "conferida", "numero": "29093", "movimento": "30029093",
                              "linhas": sorted(K)}]
    assert len(s.gravacoes) == 1


def test_observacoes_que_o_preco_certo_sabe_que_tem_texto_nao_vazias():
    """OS out of this minute's reading: Preço Certo says the notes had text; an empty read is refused."""
    pc = PrecoCerto({"os": [_os("29093", "30029093", observacao=True)]})
    s = Simpllis({"30029093": ""})
    conta = com.ciclo(URL, SEGREDO, _client(s), {}, {}, transport=httpx.MockTransport(pc))
    assert conta["erros"] == 1 and s.gravacoes == []
    assert "vieram vazias" in pc.resultados[0]["erro"]


def test_preco_certo_antigo_sem_a_rota():
    def handler(req):
        return httpx.Response(404, json={"error": "x"})
    conta = com.ciclo(URL, SEGREDO, _client(Simpllis({})), {}, {}, transport=httpx.MockTransport(handler))
    assert conta == {"gravadas": 0, "erros": 0, "conferidas": 0}


def test_avisa_o_preco_certo_do_bloco_apagado_por_quem_salvou_a_os_por_cima():
    """The bridge does not put the block back on its own: Preço Certo hears which lines are there,
    sends the missing comments again, and the Bancada says so meanwhile."""
    pc = PrecoCerto({"os": []})
    s = Simpllis({"30029093": MODELO})  # someone saved the OS from an old page: block gone
    diario = {"30029093": {"numero": "29093", "bloco": BLOCO, "em": 1.0}}
    logs: list = []
    conta = com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
                      log=logs.append, agora=lambda: 10_000.0)
    assert conta["conferidas"] == 1 and s.gravacoes == []
    assert pc.resultados == [{"resultado": "conferida", "numero": "29093", "movimento": "30029093", "linhas": []}]
    assert "salva por cima" in logs[-1]
    assert "1 salva(s) por cima" in com.resumo(conta)
    # A minute later it is still different: waits 30 minutes before telling again.
    pc.resultados.clear()
    conta = com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
                      agora=lambda: 10_060.0)
    assert conta["conferidas"] == 0 and pc.resultados == []
    # Only one of the two lines left: that one is said to be there.
    meio = MODELO + "\r\n\r\nComentários do técnico:\r\n17/12 14:32 Pedro: troquei a tela"
    conta = com.ciclo(URL, SEGREDO, _client(s), {"30029093": meio}, diario, transport=httpx.MockTransport(pc),
                      agora=lambda: 10_000.0 + com.CURA_ESPERA_S + 1)
    assert pc.resultados[-1]["linhas"] == ["17/12 14:32 Pedro: "]
    # The reading shows the block in place: nothing to say; OS out of the reading: nothing either.
    pc.resultados.clear()
    obs = MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n")
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": obs}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 99_999.0)
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 199_999.0)
    assert pc.resultados == [] and s.gravacoes == []


def test_nao_recoloca_bloco_velho_da_os_que_o_preco_certo_mandou():
    """The write of the new block failed: the journal's old block (with a deleted comment) is not put
    back in its place."""
    pc = PrecoCerto({"os": [_os("29093", "30029093", bloco="Comentários do técnico:\n17/12 14:32 Pedro: x")]})
    s = Simpllis({"30029093": MODELO}, falha={"30029093"})
    diario = {"30029093": {"numero": "29093", "bloco": BLOCO, "em": 1.0}}
    conta = com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
                      agora=lambda: 10_000.0)
    assert conta == {"gravadas": 0, "erros": 1, "conferidas": 0}
    assert s.gravacoes == []


def test_gravacao_que_falhou_nao_deixa_o_diario_recolocar_o_bloco_velho():
    """The write of Preço Certo's new block failed after Simpllis took it (read-back wrong). In the
    next rounds Preço Certo does not resend it (hourly wait): the journal's block is not put back.
    The error said which lines the notes had, so a later save over the OS is told to Preço Certo."""
    novo_bloco = "Comentários do técnico:\n17/12 14:32 Pedro: troquei a tela"
    obs = MODELO + "\r\n\r\n" + BLOCO.replace("\n", "\r\n")
    pc = PrecoCerto({"os": [_os("29093", "30029093", bloco=novo_bloco, removidos=(ID2,))]})
    s = Simpllis({"30029093": obs}, nao_guarda={"30029093"})
    diario = {"30029093": {"numero": "29093", "bloco": BLOCO, "prefixos": sorted(K), "em": 1.0}}
    conta = com.ciclo(URL, SEGREDO, _client(s), {"30029093": obs}, diario, transport=httpx.MockTransport(pc),
                      agora=lambda: 10_000.0)
    assert conta["erros"] == 1 and len(s.gravacoes) == 1
    assert "pendente" not in diario["30029093"] and diario["30029093"]["bloco"] == novo_bloco
    assert pc.resultados[0]["linhas"] == sorted(K)
    pc.lote = {"os": []}
    s.nao_guarda.clear()
    s.notas["30029093"] = MODELO  # and someone saved the OS over it
    conta = com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
                      agora=lambda: 10_000.0 + com.CURA_ESPERA_S + 1)
    assert conta["conferidas"] == 1 and len(s.gravacoes) == 1
    assert pc.resultados[-1] == {"resultado": "conferida", "numero": "29093", "movimento": "30029093",
                                 "linhas": []}
    # Preço Certo sends it again: written, and the journal takes it from there.
    pc.lote = {"os": [_os("29093", "30029093", bloco=novo_bloco, removidos=(ID2,))]}
    conta = com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
                      agora=lambda: 20_000.0)
    assert conta["gravadas"] == 1 and "pendente" not in diario["30029093"]


def test_diario_esquece_os_antigas():
    pc = PrecoCerto({"os": []})
    diario = {"1": {"numero": "1", "bloco": BLOCO, "em": 0.0}}
    com.ciclo(URL, SEGREDO, _client(Simpllis({})), {}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: com.DIARIO_DIAS * 86_400 + 10.0)
    assert diario == {}


def test_login_no_meio_conta_o_que_ja_foi():
    pc = PrecoCerto({"os": [_os("29093", "30029093"), _os("29100", "30029100", ids=(ID2,))]})
    s = Simpllis({"30029093": MODELO})

    def handler(req):
        if req.url.path == movimentos.DETALHE_PATH and json.loads(req.content)["id"] == 30029100:
            return httpx.Response(200, text='<form><input type="password" name="senha"></form>',
                                  headers={"content-type": "text/html"})
        return s(req)

    logs: list = []
    com.ciclo(URL, SEGREDO, _client(handler), {}, {}, transport=httpx.MockTransport(pc), log=logs.append)
    assert [r["numero"] for r in pc.resultados] == ["29093"]
    assert "pediu login" in logs[-1]


def test_preco_certo_fora_do_ar_nao_perde_o_que_foi_gravado():
    pc = PrecoCerto({"os": [_os("29093", "30029093")]}, status_post=503)
    s = Simpllis({"30029093": MODELO})
    diario: dict = {}
    with pytest.raises(com.SimpllisError):
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc))
    assert "30029093" in diario
    # Next minute Preço Certo asks again: the notes already have the block, nothing is saved twice.
    pc.status_post = 200
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc))
    assert len(s.gravacoes) == 1
    assert pc.resultados[0]["resultado"] == "gravada"


def test_ponte_le_grava_os_comentarios_e_tira_o_bloco_do_defeito():
    pages, detalhes = _cenario()
    velho = "bateria estufada\r\n\r\nComentários do técnico:\r\n17/12 09:00 Pedro: velho"
    for r in pages[""][0]:
        if r["codigo_movimento"] == 29093:
            r["observacao"] = velho
    s = Simpllis({"30029093": velho}, extra={"30029093": detalhes.pop(30029093)})
    lendo = _simpllis(pages, detalhes)

    def simpllis(req):
        if req.url.path == com.OBS_PATH:
            return s(req)
        if req.url.path == movimentos.DETALHE_PATH and json.loads(req.content)["id"] == 30029093:
            return s(req)
        return lendo(req)

    pc = PrecoCerto({"os": [_os("29093", "30029093", conhecidas=["17/12 09:00 Pedro: velho"])]})
    leituras: list = []

    def preco_certo(req):
        if req.url.path.endswith("/api/assistencia/ponte"):
            leituras.append(json.loads(req.content))
            return httpx.Response(200, json={"ok": True})
        if req.url.path.endswith("/fotos"):
            return httpx.Response(404, json={"error": "x"})
        return pc(req)

    logs: list = []
    estado = ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=logs.append,
                         client_factory=lambda: _client(simpllis), transport=httpx.MockTransport(preco_certo))
    assert estado == "ok"
    [os_29093] = [o for o in leituras[0]["os"] if o["numero"] == "29093"]
    assert os_29093["defeito"] == "bateria estufada"
    assert "Comentários do técnico" not in json.dumps(leituras[0])
    assert s.notas["30029093"] == "bateria estufada\r\n\r\n" + BLOCO.replace("\n", "\r\n")
    assert pc.resultados[0]["resultado"] == "gravada"
    assert "Comentários: 1 OS com as observações atualizadas" in logs[-1]


def test_falha_nos_comentarios_nao_estraga_a_leitura():
    pages, detalhes = _cenario()

    def preco_certo(req):
        if req.url.path.endswith("/fotos"):
            return httpx.Response(404, json={"error": "x"})
        if req.url.path.endswith("/comentarios"):
            return httpx.Response(503, json={"error": "x"})
        return httpx.Response(200, json={"ok": True})

    logs: list = []
    assert ponte.ciclo(ponte.Chave(URL, SEGREDO), {}, log=logs.append,
                       client_factory=lambda: _client(_simpllis(pages, detalhes)),
                       transport=httpx.MockTransport(preco_certo)) == "ok"
    assert "Comentários: não consegui falar com o Preço Certo" in logs[-1]


def test_leitura_que_falhou_depois_de_gravar_nao_diz_linhas_velhas():
    """The save may have gone (a comment deleted meanwhile may be in the notes now): the lines read
    before it are not sent, so Preço Certo does not take that comment as never written."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": MODELO}, cai_depois={"30029093"})
    conta = com.ciclo(URL, SEGREDO, _client(s), {}, {}, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    assert conta["erros"] == 1 and len(s.gravacoes) == 1
    [r] = pc.resultados
    assert r["resultado"] == "erro" and "linhas" not in r and "movimento" not in r


def test_aviso_ao_preco_certo_espera_30_minutos_mesmo_depois_de_gravar():
    """Telling Preço Certo leads to a write; the old page saved over it again is not told (and so
    not rewritten) until 30 minutes passed since the last time."""
    pc = PrecoCerto({"os": []})
    s = Simpllis({"30029093": MODELO})
    diario = {"30029093": {"numero": "29093", "bloco": BLOCO, "em": 1.0}}
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 10_000.0)
    assert [r["resultado"] for r in pc.resultados] == ["conferida"]
    # Preço Certo sends the block again: written.
    pc.lote = {"os": [_os("29093", "30029093")]}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 10_060.0)
    assert [r["resultado"] for r in pc.resultados] == ["gravada"]
    assert diario["30029093"]["conferida"] == 10_000.0
    # The old page saves over it again: not told before the 30 minutes.
    pc.lote = {"os": []}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 10_120.0)
    assert pc.resultados == []
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 10_000.0 + com.CURA_ESPERA_S + 1)
    assert [r["resultado"] for r in pc.resultados] == ["conferida"]


def test_mesma_mudanca_nas_observacoes_e_contada_uma_vez():
    """A seller line typed inside the block, every comment still there: Preço Certo hears it once
    (it has nothing to send again), not every 30 minutes; a new change is told again."""
    l1, l2 = BLOCO.split("\n")[1:]
    obs = "\r\n".join([MODELO, "", com.CABECALHO, l1, "cliente aprovou", l2])
    pc = PrecoCerto({"os": []})
    s = Simpllis({"30029093": obs})
    diario = {"30029093": {"numero": "29093", "bloco": BLOCO, "em": 1.0}}
    for agora in (10_000.0, 10_000.0 + com.CURA_ESPERA_S + 1, 10_000.0 + 3 * com.CURA_ESPERA_S):
        com.ciclo(URL, SEGREDO, _client(s), {"30029093": obs}, diario, transport=httpx.MockTransport(pc),
                  agora=lambda agora=agora: agora)
    assert len(pc.resultados) == 1 and pc.resultados[0]["linhas"] == sorted(K)
    # The seller's line went and so did a comment: that is new.
    outro = "\r\n".join([MODELO, "", com.CABECALHO, l1])
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": outro}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 10_000.0 + 4 * com.CURA_ESPERA_S)
    assert len(pc.resultados) == 2 and pc.resultados[1]["linhas"] == [com.prefixo(l1)]


def test_aviso_que_nao_chegou_ao_preco_certo_vai_de_novo():
    """The POST of the "conferida" failed (Preço Certo down): nothing is noted, so the next round
    tells it again instead of taking it as told."""
    pc = PrecoCerto({"os": []}, status_post=503)
    s = Simpllis({"30029093": MODELO})
    diario = {"30029093": {"numero": "29093", "bloco": BLOCO, "em": 1.0}}
    with pytest.raises(com.SimpllisError, match="503"):
        com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
                  agora=lambda: 10_000.0)
    assert "conferida" not in diario["30029093"] and "contado" not in diario["30029093"]
    assert "conferida" not in com.carregar_diario().get("30029093", {})
    pc.status_post = 200
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 10_060.0)
    assert [r["resultado"] for r in pc.resultados] == ["conferida"]
    assert diario["30029093"]["conferida"] == 10_060.0


def test_os_travada_que_perdeu_o_bloco_tambem_avisa():
    """Simpllis changed the seller's text on a save (the OS is locked; the next round, with the block
    already right, still reports the reason). When an old page erases the block, Preço Certo hears
    it like on any other OS (sending again brings back the reason)."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": 'Pix & cartão'}, escapa=True)
    diario: dict = {}
    for agora in (1000.0, 2000.0):
        com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda a=agora: a)
    assert [r.get("motivo") for r in pc.resultados] == ["texto_mudou", "texto_mudou"]
    assert diario["30029093"].get("travada")
    pc.lote = {"os": []}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": "Pix &amp; cartão"}, diario,
              transport=httpx.MockTransport(pc), agora=lambda: 3000.0)
    assert pc.resultados == [{"resultado": "conferida", "numero": "29093", "movimento": "30029093", "linhas": []}]


def test_erro_sem_linhas_deixa_a_os_para_o_preco_certo_mandar_de_novo():
    """The read-back failed after the save: no lines went, so Preço Certo keeps the OS to send again,
    and meanwhile the reading does not compare against a block the bridge is not sure of."""
    pc = PrecoCerto({"os": [_os("29093", "30029093")]})
    s = Simpllis({"30029093": MODELO}, cai_depois={"30029093"})
    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    assert diario["30029093"]["pendente"] is True and "linhas" not in pc.resultados[0]
    pc.lote = {"os": []}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": MODELO}, diario, transport=httpx.MockTransport(pc),
              agora=lambda: 1000.0 + com.CURA_ESPERA_S + 1)
    assert pc.resultados == []


def test_apagado_cortado_ainda_conta_como_la_na_leitura():
    """A live comment Simpllis cut is deleted; its removal cannot be written (the seller added an
    emoji) and Preço Certo waits after three tries. The journal's block still has the comment as
    live, but Preço Certo said it was deleted: the reading tells its piece is still in the notes, so
    Preço Certo keeps it on the Bancada until it comes out."""
    l1, l2 = BLOCO.split("\n")[1:]
    velho = com.CABECALHO + "\n" + l1
    notas = "Pix\r\n\r\n" + velho.replace("\n", "\r\n")
    s = Simpllis({"30029093": notas})
    limite = len(notas) + len("\r\n" + com.prefixo(l2) + "tes")

    def corta(req):  # Simpllis keeps only so many characters of the notes
        resp = s(req)
        if req.url.path == com.OBS_PATH:
            s.notas["30029093"] = s.notas["30029093"][:limite]
        return resp

    diario = {"30029093": {"numero": "29093", "bloco": velho, "prefixos": sorted(com.prefixos(velho)),
                           "em": 900.0}}
    pc = PrecoCerto({"os": [_os("29093", "30029093", ids=(ID1, ID2))]})
    com.ciclo(URL, SEGREDO, _client(corta), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    [r] = pc.resultados
    assert r["resultado"] == "erro" and r["linhas"] == [com.prefixo(l1)]
    assert s.notas["30029093"].endswith(com.prefixo(l2) + "tes")
    s.notas["30029093"] = s.notas["30029093"].replace("Pix", "Pix 👍")
    for volta in range(3):
        pc.lote = {"os": [_os("29093", "30029093", bloco=velho, ids=(ID1,), removidos=(ID2,), conhecidas=[l2])]}
        pc.resultados.clear()
        com.ciclo(URL, SEGREDO, _client(s), {"30029093": s.notas["30029093"]}, diario,
                  transport=httpx.MockTransport(pc), agora=lambda v=volta: 2000.0 + v * 60)
        [r] = pc.resultados
        assert r["motivo"] == "texto_do_vendedor" and com.prefixo(l2) in r["linhas"]
    assert diario["30029093"]["apagadas"] == [l2]
    pc.lote = {"os": []}
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {"30029093": s.notas["30029093"]}, diario,
              transport=httpx.MockTransport(pc), log=lambda _: None, agora=lambda: 2300.0)
    assert com.prefixo(l2) + "tes" in s.notas["30029093"]
    [r] = pc.resultados
    assert r["resultado"] == "conferida" and com.prefixo(l2) in r["linhas"]


def test_comentario_que_o_simpllis_escapou_nao_conta_como_la():
    """Simpllis escapes the technician's quote on the save ('tela 6.1&quot;'): the edit screen shows
    the line as stored, so right after a save it must be exactly what was sent to count as there."""
    bloco = com.CABECALHO + '\n17/12 14:32 Pedro: troquei a tela 6.1"'
    pc = PrecoCerto({"os": [_os("29093", "30029093", bloco=bloco, ids=(ID1,))]})
    s = Simpllis({"30029093": "Pix"}, escapa=True)
    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    assert s.notas["30029093"].endswith("tela 6.1&quot;")
    [r] = pc.resultados
    assert r["resultado"] == "erro" and r["linhas"] == []
    # The same line read from the sales list (entities undone once) still counts as the comment.
    assert com.linhas_presentes("Pix\r\n" + bloco.replace('"', "&quot;"), com.prefixos(bloco), bloco) == [
        "17/12 14:32 Pedro: "]


def test_palavras_do_vendedor_depois_de_linha_escapada_ficam_sem_ponto_e_virgula():
    """A comment ending in a quote that Simpllis stored escaped ('6.1&quot;'), with the seller's
    words typed after it (no Enter): the ``;`` is the comment's, and the seller's words stay as
    typed, in the reading and in the write."""
    linha = '17/12 14:32 Pedro: troquei a tela 6.1"'
    bloco = com.CABECALHO + "\n" + linha
    k = com.prefixos(bloco)
    notas = "Pix\r\n\r\n" + com.CABECALHO + "\r\n" + linha.replace('"', "&quot;") + " - cliente ok"
    assert com.sem_bloco(notas, k, bloco) == "Pix\n\n - cliente ok"
    s = Simpllis({"1": notas})
    com.gravar(_client(s), "1", bloco, k)
    [(_, enviado)] = s.gravacoes
    assert enviado.endswith(linha + "\r\n - cliente ok"), enviado


def test_ciclo_nao_poe_ponto_e_virgula_no_texto_do_vendedor_depois_de_linha_escapada():
    linha = '17/12 14:32 Pedro: troquei a tela 6.1"'
    bloco = com.CABECALHO + "\n" + linha
    pc = PrecoCerto({"os": [_os("29093", "30029093", bloco=bloco)]})
    s = Simpllis({"30029093": "Pix"}, escapa=True)
    diario: dict = {}
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 1000.0)
    assert s.notas["30029093"].endswith("6.1&quot;")
    s.notas["30029093"] += " - cliente ok"  # the seller types at the end of the notes
    pc.resultados.clear()
    com.ciclo(URL, SEGREDO, _client(s), {}, diario, transport=httpx.MockTransport(pc), agora=lambda: 5000.0)
    assert "; - cliente ok" not in s.notas["30029093"], s.notas["30029093"]
    assert " - cliente ok" in s.notas["30029093"]
