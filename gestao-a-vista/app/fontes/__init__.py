"""Fontes de dados: de onde vêm as OS e as vendas."""

from __future__ import annotations

from typing import Any, Protocol


class Fonte(Protocol):
    nome: str

    def buscar_ordens(self) -> list[dict[str, Any]]:
        """OS em aberto (+ as encerradas hoje, se possível), já normalizadas."""

    def buscar_vendas_hoje(self) -> dict[str, Any] | None:
        """{'total': float, 'quantidade': int, 'ticket_medio': float} ou None."""


def criar(nome: str, cfg) -> "Fonte":
    if nome == "simpllis":
        from .simpllis import FonteSimpllis

        return FonteSimpllis(cfg)
    from .demo import FonteDemo

    return FonteDemo(cfg)
