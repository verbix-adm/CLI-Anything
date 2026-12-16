"""Fonte real: Simpllis via cli-anything-simpllis (harness CLI-Anything)."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

try:
    from cli_anything.simpllis.core import ordens as simpllis_ordens
    from cli_anything.simpllis.core import vendas as simpllis_vendas
    from cli_anything.simpllis.utils import endpoints as simpllis_endpoints
    from cli_anything.simpllis.utils.simpllis_backend import SimpllisClient
except ImportError as exc:  # pragma: no cover - depende da instalação
    raise ImportError(
        "O conector do Simpllis não está instalado. Rode: pip install -e ../simpllis/agent-harness[browser]"
    ) from exc


class FonteSimpllis:
    nome = "simpllis"

    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._client = SimpllisClient(headless=True)

    def _checar(self, chave: str) -> None:
        if not simpllis_endpoints.is_configured(self._client.endpoints, chave):
            raise RuntimeError(
                f"Conector Simpllis sem o endpoint '{chave}'. Rode 'cli-anything-simpllis discover' "
                "e configure com 'cli-anything-simpllis endpoints set'."
            )

    def buscar_ordens(self) -> list[dict[str, Any]]:
        with self._lock:
            self._checar("ordens_list")
            itens = simpllis_ordens.listar(self._client, abertas=True)
            vistos = {o.numero for o in itens}
            encerradas_params = (self._client.endpoints.get("ordens_list") or {}).get("encerradas_hoje_params")
            if encerradas_params:
                hoje = datetime.now(self.cfg.tz).strftime("%Y-%m-%d")
                params = {k: (v.replace("{hoje}", hoje) if isinstance(v, str) else v)
                          for k, v in encerradas_params.items()}
                for o in simpllis_ordens.listar(self._client, params=params):
                    if o.numero not in vistos:
                        itens.append(o)
            return [o.to_dict() for o in itens if o.numero]

    def buscar_vendas_hoje(self) -> dict[str, Any] | None:
        with self._lock:
            if not simpllis_endpoints.is_configured(self._client.endpoints, "vendas_list"):
                return None
            return simpllis_vendas.resumo_dia(self._client, datetime.now(self.cfg.tz).date())
