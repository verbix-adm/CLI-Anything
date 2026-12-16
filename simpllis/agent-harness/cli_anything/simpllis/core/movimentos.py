"""Simpllis "movimentos" — the record behind sales, quotes and service orders.

Mapped from the Simpllis web app (Dec/2026):

* ``POST /v2/movimento/lista`` lists movimentos for a date range (dd/mm/yyyy),
  20 per page with cursor pagination (``data.next_page_url`` + ``hasMorePages``).
  ``tipo`` filters: "" all, "1" sales, "-1" quotes, "3" consignment,
  "2" e-commerce, "-2" refunds, "99" blocked.
* ``POST /v1/movimento/operacoesComMercadoriasDetalhe`` with
  ``{"tipo": "venda", "id": <id_movimento>}`` returns the edit screen (HTML);
  each line item is embedded as ``adicionaItemCarrinho({...json...})``.
* ``GET /v2/pipeline/board`` returns Simpllis' own kanban (cards per column).

At APPLE CELL DOURADOS a service order (OS) is opened as a *quote*
(``status`` 0, item "avaliação e orçamento" at R$ 0,00, defect in
``observacao``) and becomes a *sale* (``status`` 1) when the customer pays.
The OS number shown to people is ``codigo_movimento``.
"""

from __future__ import annotations

import html as html_mod
import json
import re
from datetime import date
from typing import Any, Iterable

from ..utils.simpllis_backend import SimpllisClient

LISTA_PATH = "/v2/movimento/lista"
DETALHE_PATH = "/v1/movimento/operacoesComMercadoriasDetalhe"
BOARD_PATH = "/v2/pipeline/board"

TIPOS = {"tudo": "", "vendas": "1", "orcamentos": "-1", "consignados": "3",
         "ecommerce": "2", "estornos": "-2", "bloqueadas": "99"}
STATUS_NOME = {0: "orcamento", 1: "venda", 2: "ecommerce", 3: "consignado", -2: "estorno", 5: "devolucao",
               99: "bloqueada"}

# Default text Simpllis pre-fills in every movimento (company setting); quotes that keep it
# are phone-sale quotes, not repairs.
TEMPLATE_VENDA_APARELHO = "Valor do aparelho a vista"
GRUPO_ASSISTENCIA = "Serviço de assistência"

_ITEM_RE = re.compile(r'adicionaItemCarrinho\((\{"id_movimento_item")')
_HIDDEN_RE = re.compile(r'<input[^>]*\bid="(?P<id>[^"]+)"[^>]*\bvalue="(?P<v>[^"]*)"', re.S)


def _br(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def listar(client: SimpllisClient, inicio: date, fim: date, tipo: str = "tudo", palavra: str = "",
           limite: int | None = None, max_paginas: int = 50) -> list[dict[str, Any]]:
    """Raw movimentos between two dates (inclusive), newest first."""
    body = {"dataInicial": _br(inicio), "dataFinal": _br(fim), "palavra": palavra,
            "venda_nota": "venda", "tipo": TIPOS.get(tipo, tipo), "order": "DESC"}
    url = LISTA_PATH
    out: list[dict[str, Any]] = []
    for _ in range(max_paginas):
        data = client.request("POST", url, json_body=body)
        if not isinstance(data, dict):
            break
        page = data.get("data") or {}
        out.extend(r for r in page.get("data") or [] if isinstance(r, dict))
        if limite and len(out) >= limite:
            return out[:limite]
        nxt = page.get("next_page_url")
        if not data.get("hasMorePages") or not nxt:
            break
        url = nxt
    return out


def parse_detalhe(page: str) -> dict[str, Any]:
    """Pull the line items and a few header fields out of the edit-screen HTML."""
    dec = json.JSONDecoder()
    itens: list[dict[str, Any]] = []
    for m in _ITEM_RE.finditer(page or ""):
        try:
            obj, _ = dec.raw_decode(page, m.start(1))
        except ValueError:
            continue
        itens.append(obj)
    hidden: dict[str, str] = {}
    for m in _HIDDEN_RE.finditer(page or ""):
        hidden.setdefault(m.group("id"), html_mod.unescape(m.group("v")))
    aparelho: dict[str, Any] = {}
    raw_dev = hidden.get("ordemServicoPessoaItem") or ""
    if raw_dev:
        try:
            aparelho = json.loads(raw_dev)
            if isinstance(aparelho, str):
                aparelho = json.loads(aparelho)
        except ValueError:
            aparelho = {}
    return {
        "itens": itens,
        "observacao": hidden.get("observacaoMovimento", ""),
        "data_entrega": hidden.get("dataEntregaMovimento", ""),
        "status": hidden.get("status", ""),
        "aparelho": aparelho if isinstance(aparelho, dict) else {},
    }


def detalhe(client: SimpllisClient, id_movimento: int | str) -> dict[str, Any]:
    page = client.request("POST", DETALHE_PATH, json_body={"tipo": "venda", "id": int(id_movimento)})
    return parse_detalhe(page if isinstance(page, str) else "")


def board(client: SimpllisClient) -> dict[str, Any]:
    data = client.request("GET", BOARD_PATH)
    return data if isinstance(data, dict) else {}


# ── classification ────────────────────────────────────────────────────
def status_nome(record: dict[str, Any]) -> str:
    try:
        return STATUS_NOME.get(int(record.get("status")), str(record.get("status")))
    except (TypeError, ValueError):
        return str(record.get("status") or "")


def ativo(record: dict[str, Any]) -> bool:
    return str(record.get("ativo", 1)) not in ("0", "false", "False")


def e_venda_de_aparelho(record: dict[str, Any]) -> bool:
    return (record.get("observacao") or "").lstrip().startswith(TEMPLATE_VENDA_APARELHO)


def e_os_aberta(record: dict[str, Any]) -> bool:
    """Active quote that is not a phone-sale quote → open service order."""
    return ativo(record) and status_nome(record) == "orcamento" and not e_venda_de_aparelho(record)


def tem_servico_assistencia(itens: Iterable[dict[str, Any]]) -> bool:
    return any((it.get("nome_item_grupo") or "").strip().lower() == GRUPO_ASSISTENCIA.lower() for it in itens)


def nome_aparelho(aparelho: dict[str, Any]) -> str:
    parts = [str(aparelho.get(k) or "").strip() for k in ("Nome modelo", "Cor")]
    return " ".join(p for p in parts if p and p not in ("-", "--", "---"))
