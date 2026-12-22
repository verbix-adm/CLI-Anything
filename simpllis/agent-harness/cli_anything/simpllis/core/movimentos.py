"""Simpllis "movimentos" — the record behind sales, quotes and service orders.

Mapped from the Simpllis web app (Dec/2026):

* ``POST /v2/movimento/lista`` lists movimentos for a date range (dd/mm/yyyy),
  20 per page with cursor pagination (``data.next_page_url`` + ``hasMorePages``).
  ``tipo`` filters: "" all, "1" sales, "-1" quotes, "3" consignment,
  "2" e-commerce, "-2" refunds, "99" blocked.
* ``POST /v1/movimento/operacoesComMercadoriasDetalhe`` with
  ``{"tipo": "venda", "id": <id_movimento>}`` returns the edit screen (HTML);
  each line item is embedded as ``adicionaItemCarrinho({...json...})``.
* ``POST /v1/pessoa/buscarItensPessoa`` ``{"id_pessoa": N}`` returns the
  devices registered on the customer (type "dispositivo": model, IMEI, colour…).

At APPLE CELL DOURADOS every quote or sale that has a *service* line item
(``tipo`` 1; products are ``tipo`` 0) is a service order (OS). It is opened as
a quote (``status`` 0) and becomes a sale (``status`` 1) when the customer
pays and takes the phone. The OS number people use is ``codigo_movimento``.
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
ITENS_PESSOA_PATH = "/v1/pessoa/buscarItensPessoa"
PESSOA_PATH = "/v1/pessoa/buscaPessoaDados"

TIPOS = {"tudo": "", "vendas": "1", "orcamentos": "-1", "consignados": "3",
         "ecommerce": "2", "estornos": "-2", "bloqueadas": "99"}
STATUS_NOME = {0: "orcamento", 1: "venda", 2: "ecommerce", 3: "consignado", -2: "estorno", 5: "devolucao",
               99: "bloqueada"}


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
    dispositivo = atributos(aparelho) if isinstance(aparelho, dict) else []
    if isinstance(aparelho, dict):
        aparelho = {k: v for k, v in aparelho.items() if not _sensivel(str(k))}
    return {
        "itens": itens,
        "observacao": hidden.get("observacaoMovimento", ""),
        # The bridge only rewrites the notes when the screen really brought the field.
        "tem_observacao": "observacaoMovimento" in hidden,
        "data_entrega": hidden.get("dataEntregaMovimento", ""),
        "status": hidden.get("status", ""),
        "aparelho": aparelho if isinstance(aparelho, dict) else {},
        # Every field of the OS device, the passcode included, for the "i" in Preço Certo's Bancada.
        "dispositivo": dispositivo,
    }


def detalhe(client: SimpllisClient, id_movimento: int | str) -> dict[str, Any]:
    page = client.request("POST", DETALHE_PATH, json_body={"tipo": "venda", "id": int(id_movimento)})
    return parse_detalhe(page if isinstance(page, str) else "")


def dispositivos_cliente(client: SimpllisClient, id_pessoa: int | str,
                         com_senha: bool = False) -> list[dict[str, str]]:
    """Devices registered on the customer, newest first. Passcodes are dropped unless ``com_senha``
    (the bridge keeps them for the "i" in Preço Certo's Bancada)."""
    data = client.request("POST", ITENS_PESSOA_PATH, json_body={"id_pessoa": int(id_pessoa)})
    return parse_dispositivos(data, com_senha)


def parse_dispositivos(data: Any, com_senha: bool = False) -> list[dict[str, str]]:
    tipos = data.get("itens") if isinstance(data, dict) else None
    if isinstance(tipos, str):
        try:
            tipos = json.loads(tipos)
        except ValueError:
            tipos = None
    out: list[tuple[int, dict[str, str]]] = []
    for tipo in (tipos or {}).values() if isinstance(tipos, dict) else []:
        if not isinstance(tipo, dict):
            continue
        nomes = tipo.get("atributos") or {}
        for item_id, item in (tipo.get("itens") or {}).items():
            if not isinstance(item, dict) or str(item.get("ativo", 1)) == "0":
                continue
            dev = {"tipo": str(tipo.get("nome_tipo") or "")}
            for attr_id, valor in item.items():
                nome = str(nomes.get(attr_id) or "")
                if nome and (com_senha or not _sensivel(nome)):
                    # For the "i" (``com_senha``) the value goes as Simpllis has it, like the OS
                    # device: a passcode " ab  cd " must keep its spaces.
                    valor = str(valor or "")
                    dev[nome] = valor if com_senha else valor.strip()
            try:
                ordem = int(item_id)
            except ValueError:
                ordem = 0
            out.append((ordem, dev))
    return [d for _, d in sorted(out, key=lambda x: x[0], reverse=True)]


def telefone_cliente(client: SimpllisClient, id_pessoa: int | str) -> str:
    """Customer phone from the customer record (``celulares`` is a JSON list)."""
    data = client.request("POST", PESSOA_PATH, json_body={"id_pessoa": int(id_pessoa), "id": int(id_pessoa)})
    return parse_telefone(data)


def parse_telefone(data: Any) -> str:
    rec = data[0] if isinstance(data, list) and data else data
    if not isinstance(rec, dict):
        return ""
    cels = rec.get("celulares")
    if isinstance(cels, str):
        try:
            cels = json.loads(cels)
        except ValueError:
            cels = [{"number": cels}]
    for c in cels or []:
        num = c.get("number") if isinstance(c, dict) else c
        if num and str(num).strip():
            return str(num).strip()
    for key in ("whatsapp", "celular", "telefone"):
        if rec.get(key):
            return str(rec[key]).strip()
    return ""


_TECNICO = re.compile(r"^id(_|$)", re.I)
_VAZIO = ("", "-", "--", "---")


def atributos(dados: dict[str, Any]) -> list[dict[str, str]]:
    """The device fields as Simpllis has them (its names, in its order), for the "i" in Preço
    Certo's Bancada: model, colour, IMEI, damage, passcode (the owner chose to show it there,
    22/12/2026). Technical keys, the device type, empty values and nested data stay out. Names are
    tidied; values keep their spaces (a passcode may have them)."""
    out: list[dict[str, str]] = []
    for nome, valor in dados.items():
        nome = " ".join(str(nome).split())
        if not nome or nome.lower() == "tipo" or _TECNICO.match(nome):
            continue
        if valor is None or isinstance(valor, (dict, list, tuple, bool)):
            continue
        # The value goes as Simpllis has it: a passcode "ab  cd" must not become "ab cd".
        valor = str(valor)
        if valor.strip() in _VAZIO:
            continue
        out.append({"nome": nome, "valor": valor})
    return out


def sem_senha(dev: dict[str, str]) -> dict[str, str]:
    """A device without its passcode fields, as ``parse_dispositivos`` gives it without
    ``com_senha``: what the bridge may keep in its cache file to name the device."""
    return {k: str(v).strip() for k, v in dev.items() if not _sensivel(k)}


def _sensivel(nome: str) -> bool:
    n = nome.strip().lower()
    return n in ("senha", "password", "pin", "codigo de desbloqueio", "código de desbloqueio") or "senha" in n


# ── classification ────────────────────────────────────────────────────
def status_nome(record: dict[str, Any]) -> str:
    try:
        return STATUS_NOME.get(int(record.get("status")), str(record.get("status")))
    except (TypeError, ValueError):
        return str(record.get("status") or "")


def ativo(record: dict[str, Any]) -> bool:
    return str(record.get("ativo", 1)) not in ("0", "false", "False")


def e_servico(item: dict[str, Any]) -> bool:
    """Simpllis line items: ``tipo`` 1 = service, 0 = product."""
    return str(item.get("tipo")) == "1"


def tem_servico(itens: Iterable[dict[str, Any]]) -> bool:
    return any(e_servico(it) for it in itens)


def valor_servicos(itens: Iterable[dict[str, Any]]) -> float:
    total = 0.0
    for it in itens:
        if e_servico(it):
            try:
                total += float(it.get("valor_final") or it.get("valor") or 0)
            except (TypeError, ValueError):
                pass
    return round(total, 2)


def nome_aparelho(aparelho: dict[str, Any]) -> str:
    parts = [str(aparelho.get(k) or "").strip() for k in ("Nome modelo", "Cor")]
    parts = [p for p in parts if p.lower() not in ("desligado", "n tem", "nao tem", "não tem")]
    return " ".join(p for p in parts if p and p not in ("-", "--", "---"))
