"""Service orders (ordens de serviço) — read operations."""

from __future__ import annotations

from typing import Any

from ..utils.simpllis_backend import SimpllisClient, SimpllisError, get_path
from .models import OrdemServico, normalize_ordem


def _normalize_all(client: SimpllisClient, records: list[dict[str, Any]]) -> list[OrdemServico]:
    fields = client.endpoints["fields"]["ordem"]
    link = client.endpoints.get("ordem_link")
    return [normalize_ordem(r, fields, link, client.base_url) for r in records]


def listar(client: SimpllisClient, abertas: bool = False, params: dict[str, Any] | None = None,
           limite: int | None = None) -> list[OrdemServico]:
    entry = client.endpoints.get("ordens_list") or {}
    extra = dict(entry.get("abertas_params") or {}) if abertas else {}
    extra.update(params or {})
    return _normalize_all(client, client.fetch_list(entry, extra, limit=limite))


def obter(client: SimpllisClient, numero: str) -> OrdemServico | None:
    entry = client.endpoints.get("ordem_get") or {}
    if entry.get("path"):
        path = entry["path"].replace("{numero}", str(numero)).replace("{id}", str(numero))
        data = client.request(entry.get("method", "GET"), path, params=entry.get("params"))
        record = get_path(data, entry.get("item_path"))
        if isinstance(record, dict):
            return _normalize_all(client, [record])[0]
        return None
    # Fallback: scan the list endpoint.
    try:
        for os_ in listar(client):
            if os_.numero == str(numero) or os_.id == str(numero):
                return os_
    except SimpllisError:
        raise
    return None
