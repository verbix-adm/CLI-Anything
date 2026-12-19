"""Normalised records for Simpllis service orders (OS) and sales."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..utils.simpllis_backend import get_path

DEFAULT_TZ = ZoneInfo("America/Campo_Grande")

_BR_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def parse_datetime(value: Any, tz: ZoneInfo = DEFAULT_TZ) -> datetime | None:
    """Parse ISO, ``dd/mm/aaaa [hh:mm]`` or epoch (s/ms) into an aware datetime."""
    if value in (None, "", 0):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=tz)
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone(tz)
    text = str(value).strip()
    if text.isdigit():
        return parse_datetime(int(text), tz)
    m = _BR_DATE.match(text)
    if m:
        d, mo, y, hh, mm, ss = m.groups()
        year = int(y) + (2000 if len(y) == 2 else 0)
        return datetime(year, int(mo), int(d), int(hh or 0), int(mm or 0), int(ss or 0), tzinfo=tz)
    if _ISO_DATE.match(text):
        iso = text.replace("Z", "+00:00")
        if " " in iso and "T" not in iso:
            iso = iso.replace(" ", "T", 1)
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            try:
                dt = datetime.fromisoformat(iso[:19])
            except ValueError:
                return None
        return dt if dt.tzinfo else dt.replace(tzinfo=tz)
    return None


def parse_money(value: Any) -> float | None:
    """Parse ``1.234,56`` / ``R$ 1234.56`` / numbers into float."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[^\d,.\-]", "", str(value))
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".") if text.rfind(",") > text.rfind(".") else text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def pick(record: dict[str, Any], candidates: list[str] | str | None) -> Any:
    """Return the first non-empty value among candidate (dotted) keys."""
    if candidates is None:
        return None
    if isinstance(candidates, str):
        candidates = [candidates]
    for key in candidates:
        value = get_path(record, key)
        if value not in (None, "", [], {}):
            return value
    return None


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        for key in ("nome", "name", "descricao", "description", "titulo", "label"):
            if value.get(key):
                return str(value[key]).strip()
        return ""
    if isinstance(value, list):
        return ", ".join(t for t in (_text(v) for v in value) if t)
    return str(value).strip()


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


@dataclass
class OrdemServico:
    numero: str
    id: str = ""
    cliente: str = ""
    telefone: str = ""
    aparelho: str = ""
    defeito: str = ""
    status: str = ""
    entrada: datetime | None = None
    prazo: datetime | None = None
    concluida_em: datetime | None = None
    tecnico: str = ""
    valor: float | None = None
    atualizada_em: datetime | None = None
    link: str = ""
    servicos: list[str] = field(default_factory=list)
    valor_servicos: float | None = None
    assistencia: bool | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self, include_raw: bool = False) -> dict[str, Any]:
        data = asdict(self)
        for key in ("entrada", "prazo", "concluida_em", "atualizada_em"):
            data[key] = _iso(getattr(self, key))
        if not include_raw:
            data.pop("raw", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OrdemServico":
        kwargs = dict(data)
        for key in ("entrada", "prazo", "concluida_em", "atualizada_em"):
            kwargs[key] = parse_datetime(kwargs.get(key))
        kwargs.setdefault("raw", {})
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in kwargs.items() if k in allowed})


def normalize_ordem(record: dict[str, Any], fields: dict[str, Any], link_template: str | None = None,
                    base_url: str = "", tz: ZoneInfo = DEFAULT_TZ) -> OrdemServico:
    numero = pick(record, fields.get("numero"))
    ident = pick(record, fields.get("id"))
    os_ = OrdemServico(
        numero=_text(numero) or _text(ident),
        id=_text(ident),
        cliente=_text(pick(record, fields.get("cliente"))),
        telefone=_text(pick(record, fields.get("telefone"))),
        aparelho=_text(pick(record, fields.get("aparelho"))),
        defeito=_text(pick(record, fields.get("defeito"))),
        status=_text(pick(record, fields.get("status"))),
        entrada=parse_datetime(pick(record, fields.get("entrada")), tz),
        prazo=parse_datetime(pick(record, fields.get("prazo")), tz),
        concluida_em=parse_datetime(pick(record, fields.get("concluida_em")), tz),
        tecnico=_text(pick(record, fields.get("tecnico"))),
        valor=parse_money(pick(record, fields.get("valor"))),
        atualizada_em=parse_datetime(pick(record, fields.get("atualizada_em")), tz),
        raw=record,
    )
    if link_template:
        os_.link = base_url.rstrip("/") + link_template.replace("{id}", os_.id or os_.numero).replace(
            "{numero}", os_.numero)
    return os_


@dataclass
class Venda:
    id: str
    valor: float
    data: datetime | None
    status: str = ""
    vendedor: str = ""
    cancelada: bool = False
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["data"] = _iso(self.data)
        data.pop("raw", None)
        return data


def normalize_venda(record: dict[str, Any], fields: dict[str, Any], tz: ZoneInfo = DEFAULT_TZ) -> Venda:
    cancel_raw = pick(record, fields.get("cancelada"))
    return Venda(
        id=_text(pick(record, fields.get("id"))),
        valor=parse_money(pick(record, fields.get("valor"))) or 0.0,
        data=parse_datetime(pick(record, fields.get("data")), tz),
        status=_text(pick(record, fields.get("status"))),
        vendedor=_text(pick(record, fields.get("vendedor"))),
        cancelada=bool(cancel_raw) and str(cancel_raw).lower() not in ("0", "false", "nao", "não", "n"),
    )
