"""Sales (vendas) — daily totals for the goal tracker."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ..utils.simpllis_backend import SimpllisClient
from . import movimentos as mov
from .models import DEFAULT_TZ, Venda, normalize_venda


def listar_dia(client: SimpllisClient, dia: date | None = None) -> list[Venda]:
    dia = dia or datetime.now(DEFAULT_TZ).date()
    records = mov.listar(client, dia, dia, tipo="vendas")
    fields = client.endpoints["fields"]["venda"]
    vendas = []
    for r in records:
        v = normalize_venda(r, fields)
        v.status = mov.status_nome(r)
        v.cancelada = not mov.ativo(r)
        vendas.append(v)
    # The list filters by sale date; keep that guarantee when a date is known.
    return [v for v in vendas if v.data is None or v.data.astimezone(DEFAULT_TZ).date() == dia]


def resumo_dia(client: SimpllisClient, dia: date | None = None) -> dict[str, Any]:
    dia = dia or datetime.now(DEFAULT_TZ).date()
    ignorar = {s.lower() for s in client.endpoints.get("venda_status_ignorar") or []}
    vendas = listar_dia(client, dia)
    validas = [v for v in vendas if not v.cancelada and v.status.lower() not in ignorar]
    total = round(sum(v.valor for v in validas), 2)
    return {
        "dia": dia.isoformat(),
        "total": total,
        "quantidade": len(validas),
        "ticket_medio": round(total / len(validas), 2) if validas else 0.0,
        "ignoradas": len(vendas) - len(validas),
    }
