"""Service orders (ordens de serviço) — read operations.

In Simpllis an OS is a *movimento*: opened as a quote (status 0) and turned
into a sale (status 1) when the customer pays. See ``core/movimentos.py``.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from ..utils.simpllis_backend import SimpllisClient
from . import movimentos as mov
from .models import DEFAULT_TZ, OrdemServico, normalize_ordem


def _hoje() -> date:
    return datetime.now(DEFAULT_TZ).date()


def normalizar(client: SimpllisClient, record: dict[str, Any]) -> OrdemServico:
    fields = client.endpoints["fields"]["ordem"]
    os_ = normalize_ordem(record, fields, client.endpoints.get("ordem_link"), client.base_url)
    os_.status = mov.status_nome(record)
    if mov.e_venda_de_aparelho(record):
        os_.defeito = ""
    if os_.status != "venda":
        os_.concluida_em = None
    return os_


def completar(client: SimpllisClient, os_: OrdemServico) -> OrdemServico:
    """Fetch the edit screen once to fill device and service lines."""
    det = mov.detalhe(client, os_.id)
    os_.servicos = [str(it.get("nome") or "").strip() for it in det["itens"] if it.get("nome")]
    os_.aparelho = mov.nome_aparelho(det["aparelho"]) or os_.aparelho
    os_.assistencia = mov.tem_servico_assistencia(det["itens"])
    if det.get("data_entrega"):
        from .models import parse_datetime
        os_.prazo = parse_datetime(det["data_entrega"]) or os_.prazo
    return os_


def listar(client: SimpllisClient, abertas: bool = False, dias: int = 60, limite: int | None = None,
           detalhar: bool = False) -> list[OrdemServico]:
    """OS from the last ``dias`` days. ``abertas`` keeps only quotes that are repairs."""
    hoje = _hoje()
    records = mov.listar(client, hoje - timedelta(days=dias), hoje, tipo="orcamentos" if abertas else "tudo")
    if abertas:
        records = [r for r in records if mov.e_os_aberta(r)]
    else:
        records = [r for r in records if mov.ativo(r) and not mov.e_venda_de_aparelho(r)]
    if limite:
        records = records[:limite]
    ordens = [normalizar(client, r) for r in records]
    if detalhar:
        ordens = [completar(client, o) for o in ordens]
    return ordens


def obter(client: SimpllisClient, numero: str, detalhar: bool = True) -> OrdemServico | None:
    numero = str(numero).strip().lstrip("#")
    for r in mov.listar(client, date(2000, 1, 1), _hoje(), palavra=numero, limite=60):
        if str(r.get("codigo_movimento")) == numero:
            os_ = normalizar(client, r)
            return completar(client, os_) if detalhar else os_
    return None
