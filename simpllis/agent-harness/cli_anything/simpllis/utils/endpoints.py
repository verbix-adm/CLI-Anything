"""Endpoint map for Simpllis' internal (non-public) HTTP API.

Simpllis has no public API, but its web front-end talks to a JSON backend.
``cli-anything-simpllis discover`` records that traffic; the findings are
written here (package defaults) or to ``~/.cli-anything-simpllis/endpoints.json``
(user overrides, deep-merged on top of the defaults).

Field lookups use *candidate lists*: the first candidate present in a record
wins, and dotted paths (``cliente.nome``) walk nested objects. This keeps the
normaliser tolerant to small backend changes.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from . import config

PACKAGE_FILE = Path(__file__).resolve().parent.parent / "endpoints.json"

DEFAULTS: dict[str, Any] = {
    # Host serving the JSON API. ``None`` means "same as base_url".
    "api_base": None,
    # Optional direct HTTP login (no browser). Example:
    # {"method": "POST", "path": "/api/auth/login",
    #  "json": {"email": "{email}", "password": "{password}"},
    #  "token_path": "token", "header_name": "Authorization", "header_format": "Bearer {token}"}
    "login": None,
    "ordens_list": {
        "method": "GET",
        "path": None,
        "params": {},
        "abertas_params": {},
        "items_path": None,
        "page_param": None,
        "page_start": 1,
        "per_page_param": None,
        "per_page": 100,
        "max_pages": 30,
    },
    "ordem_get": {"method": "GET", "path": None, "item_path": None},
    "vendas_list": {
        "method": "GET",
        "path": None,
        "params": {},
        "date_from_param": None,
        "date_to_param": None,
        "date_format": "%Y-%m-%d",
        "items_path": None,
        "page_param": None,
        "page_start": 1,
        "per_page_param": None,
        "per_page": 100,
        "max_pages": 30,
    },
    # Web page for one OS (used to build clickable links). {id} / {numero}.
    "ordem_link": None,
    "fields": {
        "ordem": {
            "id": ["id", "_id", "uuid", "codigo"],
            "numero": ["numero", "numero_os", "num_os", "nr_os", "os", "codigo", "number", "id"],
            "cliente": [
                "cliente.nome", "cliente.razao_social", "cliente_nome", "nome_cliente",
                "pessoa.nome", "customer.name", "cliente",
            ],
            "telefone": [
                "cliente.celular", "cliente.telefone", "cliente.fone", "telefone", "celular",
                "pessoa.celular", "customer.phone",
            ],
            "aparelho": [
                "aparelho", "equipamento.nome", "equipamento", "descricao_equipamento", "modelo",
                "produto.nome", "objeto", "item.nome", "itens.0.nome",
            ],
            "defeito": ["defeito", "defeito_relatado", "problema", "relato", "observacao", "observacoes"],
            "status": [
                "status.nome", "status.descricao", "status_nome", "situacao.nome", "situacao.descricao",
                "etapa.nome", "situacao", "status", "etapa",
            ],
            "entrada": [
                "data_entrada", "data_abertura", "dataEntrada", "data_cadastro", "created_at",
                "createdAt", "data",
            ],
            "prazo": [
                "data_previsao", "previsao_entrega", "data_prevista", "data_entrega_prevista",
                "previsao", "prazo", "dataPrevisao",
            ],
            "concluida_em": [
                "data_conclusao", "data_finalizacao", "finalizado_em", "data_pronto", "data_saida",
                "data_entrega",
            ],
            "tecnico": [
                "tecnico.nome", "tecnico_nome", "responsavel.nome", "funcionario.nome",
                "usuario_tecnico.nome", "tecnico",
            ],
            "valor": ["valor_total", "total", "valor", "valor_liquido"],
            "atualizada_em": ["updated_at", "updatedAt", "data_alteracao", "ultima_alteracao"],
        },
        "venda": {
            "id": ["id", "_id", "codigo", "numero"],
            "valor": ["valor_total", "total", "valor_liquido", "valor", "total_liquido"],
            "data": ["data_venda", "data", "created_at", "createdAt", "data_emissao"],
            "status": ["status.nome", "status", "situacao.nome", "situacao"],
            "cancelada": ["cancelada", "cancelado", "is_cancelada"],
            "vendedor": ["vendedor.nome", "vendedor_nome", "usuario.nome"],
        },
    },
    # Sale statuses that must not count toward the daily goal (lower-cased).
    "venda_status_ignorar": ["cancelada", "cancelado", "orcamento", "orçamento", "estornada"],
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _read(path: Path) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def load(user_file: Path | None = None) -> dict[str, Any]:
    merged = _deep_merge(DEFAULTS, _read(PACKAGE_FILE))
    return _deep_merge(merged, _read(user_file or config.endpoints_file()))


def save_user(overrides: dict[str, Any], user_file: Path | None = None) -> Path:
    path = user_file or config.endpoints_file()
    current = _read(path)
    merged = _deep_merge(current, overrides)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)
    return path


def is_configured(endpoints: dict[str, Any], key: str) -> bool:
    entry = endpoints.get(key)
    return isinstance(entry, dict) and bool(entry.get("path"))


def set_dotted(target: dict[str, Any], dotted: str, value: Any) -> dict[str, Any]:
    """Build/update a nested dict from ``a.b.c`` = value (for ``endpoints set``)."""
    node = target
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    return target
