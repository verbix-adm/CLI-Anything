"""Service orders (ordens de serviço) — read operations.

Rule from the store: every Simpllis quote or sale with at least one *service*
line item is an OS. Quotes (status 0) are open OS; when the customer pays and
takes the phone the same number becomes a sale (status 1). See
``core/movimentos.py``.

Listing needs one detail request per movimento (~0.5 s). Pass a ``cache`` dict
that lives between calls (the bridge keeps one) so each movimento is opened
again only when Simpllis reports a change.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from ..utils.simpllis_backend import SimpllisClient
from . import movimentos as mov
from .models import DEFAULT_TZ, OrdemServico, normalize_ordem, parse_datetime


def _hoje() -> date:
    return datetime.now(DEFAULT_TZ).date()


def _cache(cache: dict[str, Any] | None) -> dict[str, Any]:
    cache = cache if cache is not None else {}
    cache.setdefault("mov", {})
    # The customer's devices: ``pessoa`` without passcodes, to name the device (it goes to the cache
    # file, as before); ``dispositivos`` with them, for the "i", only while the customer has an open
    # OS and never in the file.
    cache.setdefault("pessoa", {})
    cache.setdefault("dispositivos", {})
    cache.setdefault("fone", {})
    return cache


def detalhe_cacheado(client: SimpllisClient, record: dict[str, Any], cache: dict[str, Any] | None) -> dict[str, Any]:
    cache = _cache(cache)
    key = str(record.get("id_movimento"))
    versao = "|".join(str(record.get(k)) for k in ("data_hora_registro", "status", "valor", "ativo"))
    hit = cache["mov"].get(key)
    # A detail cached before the bridge sent the device fields is read again once.
    if hit and hit.get("versao") == versao and "dispositivo" in (hit.get("detalhe") or {}):
        return hit["detalhe"]
    det = mov.detalhe(client, key)
    cache["mov"][key] = {"versao": versao, "detalhe": det}
    return det


def _devs_cliente(client: SimpllisClient, record: dict[str, Any], cache: dict[str, Any] | None,
                  com_senha: bool) -> list[dict[str, str]]:
    """The customer's devices, read once: with the passcode for an open OS (the "i"), and without it
    otherwise, so a paid OS never brings a passcode into the bridge."""
    cache = _cache(cache)
    pid = str(record["id_pessoa"])
    balde = "dispositivos" if com_senha else "pessoa"
    if pid not in cache[balde]:
        try:
            devs = mov.dispositivos_cliente(client, pid, com_senha=com_senha)
        except Exception:  # noqa: BLE001 - device is a nice-to-have
            devs = []
        if com_senha:
            cache["dispositivos"][pid] = devs
        cache["pessoa"][pid] = [mov.sem_senha(d) for d in devs]
    return cache[balde][pid]


def _aberta(record: dict[str, Any]) -> bool:
    return mov.status_nome(record) == "orcamento"


def _aparelho(client: SimpllisClient, record: dict[str, Any], det: dict[str, Any],
              cache: dict[str, Any] | None) -> str:
    nome = mov.nome_aparelho(det.get("aparelho") or {})
    if nome or not record.get("id_pessoa"):
        return nome
    # An open OS takes the name from the same read as the "i" (``dispositivo``): name, IMEI and
    # passcode always of the same device.
    devs = _devs_cliente(client, record, cache, com_senha=_aberta(record))
    return mov.nome_aparelho(devs[0]) if devs else ""


def dispositivo(client: SimpllisClient, record: dict[str, Any], det: dict[str, Any],
                cache: dict[str, Any] | None) -> list[dict[str, str]]:
    """The fields of the device ``_aparelho`` names (the OS one or, without it, the customer's
    latest), passcode included, for the "i" in Preço Certo's Bancada."""
    if mov.nome_aparelho(det.get("aparelho") or {}) or not record.get("id_pessoa"):
        return list(det.get("dispositivo") or [])
    devs = _devs_cliente(client, record, cache, com_senha=True)
    return mov.atributos(devs[0]) if devs else []


def _telefone(client: SimpllisClient, record: dict[str, Any], cache: dict[str, Any] | None) -> str:
    if not record.get("id_pessoa"):
        return ""
    cache = _cache(cache)
    pid = str(record["id_pessoa"])
    if pid not in cache["fone"]:
        try:
            cache["fone"][pid] = mov.telefone_cliente(client, pid)
        except Exception:  # noqa: BLE001 - phone is a nice-to-have
            cache["fone"][pid] = ""
    return cache["fone"][pid]


def montar(client: SimpllisClient, record: dict[str, Any], det: dict[str, Any],
           cache: dict[str, Any] | None = None) -> OrdemServico:
    fields = client.endpoints["fields"]["ordem"]
    os_ = normalize_ordem(record, fields, client.endpoints.get("ordem_link"), client.base_url)
    os_.status = mov.status_nome(record)
    if os_.status != "venda":
        os_.concluida_em = None
    itens = det.get("itens") or []
    os_.servicos = [str(it.get("nome") or "").strip() for it in itens if it.get("nome")]
    os_.valor_servicos = mov.valor_servicos(itens)
    os_.assistencia = mov.tem_servico(itens)
    os_.aparelho = _aparelho(client, record, det, cache)
    os_.telefone = os_.telefone or _telefone(client, record, cache)
    if det.get("data_entrega"):
        os_.prazo = parse_datetime(det["data_entrega"]) or os_.prazo
    return os_


def listar(client: SimpllisClient, abertas: bool = False, dias: int = 30, limite: int | None = None,
           cache: dict[str, Any] | None = None) -> list[OrdemServico]:
    """OS from the last ``dias`` days (newest first). ``abertas``: only unpaid quotes."""
    hoje = _hoje()
    records = mov.listar(client, hoje - timedelta(days=dias), hoje, tipo="orcamentos" if abertas else "tudo")
    ordens: list[OrdemServico] = []
    for r in records:
        if not mov.ativo(r) or mov.status_nome(r) not in ("orcamento", "venda"):
            continue
        if abertas and mov.status_nome(r) != "orcamento":
            continue
        det = detalhe_cacheado(client, r, cache)
        if not mov.tem_servico(det.get("itens") or []):
            continue
        ordens.append(montar(client, r, det, cache))
        if limite and len(ordens) >= limite:
            break
    return ordens


def obter(client: SimpllisClient, numero: str, cache: dict[str, Any] | None = None) -> OrdemServico | None:
    numero = str(numero).strip().lstrip("#")
    for r in mov.listar(client, date(2000, 1, 1), _hoje(), palavra=numero, limite=60):
        if str(r.get("codigo_movimento")) == numero:
            return montar(client, r, detalhe_cacheado(client, r, cache), cache)
    return None
