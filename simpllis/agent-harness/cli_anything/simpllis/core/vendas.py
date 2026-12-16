"""Sales (vendas) — daily totals for the goal tracker."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ..utils.simpllis_backend import SimpllisClient
from .models import DEFAULT_TZ, Venda, normalize_venda


def listar_dia(client: SimpllisClient, dia: date | None = None) -> list[Venda]:
    dia = dia or datetime.now(DEFAULT_TZ).date()
    entry = client.endpoints.get("vendas_list") or {}
    fmt = entry.get("date_format") or "%Y-%m-%d"
    params: dict[str, Any] = {}
    if entry.get("date_from_param"):
        params[entry["date_from_param"]] = dia.strftime(fmt)
    if entry.get("date_to_param"):
        params[entry["date_to_param"]] = dia.strftime(fmt)
    records = client.fetch_list(entry, params)
    fields = client.endpoints["fields"]["venda"]
    vendas = [normalize_venda(r, fields) for r in records]
    # Defensive: keep only sales dated on the requested day when a date is known.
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
