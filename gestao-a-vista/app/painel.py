"""Regras da gestão à vista: junta as OS do Simpllis com os registros dos técnicos."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

from .config import Config
from .db import Evento
from .estado import MOTIVOS_PAUSA, EstadoOS, resumo_tecnicos

VERSAO = "1.0.0"

FASES = {
    "fila": "Na fila",
    "andamento": "Em andamento",
    "pausada": "Pausada",
    "aguardando_peca": "Aguardando peça",
    "orcamento": "Orçamento",
    "aguardando_cliente": "Aguardando cliente",
    "pronta": "Pronta",
    "encerrada": "Encerrada",
}


def _dt(valor: Any, cfg: Config) -> datetime | None:
    if not valor:
        return None
    if isinstance(valor, datetime):
        dt = valor
    else:
        try:
            dt = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=cfg.tz)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def numero_igual(a: str, b: str) -> bool:
    a, b = str(a).strip().lstrip("#"), str(b).strip().lstrip("#")
    return a == b or (a.isdigit() and b.isdigit() and int(a) == int(b))


def primeiro_nome(nome: str) -> str:
    partes = (nome or "").split()
    if not partes:
        return ""
    if len(partes) > 1 and len(partes[0]) <= 3:  # "Dr.", "Sr."
        return " ".join(partes[:2]).title()
    return partes[0].title()


def prazo_efetivo(o: dict[str, Any], entrada: datetime | None, cfg: Config) -> tuple[datetime | None, bool]:
    prazo = _dt(o.get("prazo"), cfg)
    if prazo is not None:
        local = prazo.astimezone(cfg.tz)
        if local.time() == time(0, 0):  # só data → vale até o fechamento daquele dia
            fecha = cfg.fechamento(local.date())
            prazo = fecha or local.replace(hour=23, minute=59)
        return prazo, False
    if entrada is not None:
        return entrada + timedelta(hours=cfg.prazo_padrao_horas), True
    return None, True


def visao_os(o: dict[str, Any], est: EstadoOS | None, cfg: Config, agora: datetime) -> dict[str, Any]:
    categoria, reconhecido = cfg.classificar(o.get("status") or "")
    entrada = _dt(o.get("entrada"), cfg) or _dt(o.get("_primeira_vez"), cfg)
    prazo, estimado = prazo_efetivo(o, entrada, cfg)
    local = est.estado if est else None

    if categoria == "encerrada":
        fase = "encerrada"
    elif local == "andamento":
        fase = "andamento"
    elif local == "finalizada" or categoria in ("pronta", "aguardando_retirada"):
        fase = "pronta"
    elif local == "pausada":
        fase = "pausada"
    elif categoria == "aguardando_peca":
        fase = "aguardando_peca"
    elif categoria == "aguardando_aprovacao":
        fase = "aguardando_cliente"
    elif categoria == "orcamento":
        fase = "orcamento"
    elif categoria == "andamento":
        fase = "andamento"
    else:
        fase = "fila"

    atraso = (agora - prazo).total_seconds() if prazo else 0
    atrasada = bool(prazo) and atraso > 0 and fase not in ("pronta", "encerrada")
    tecnico = (est.tecnico if est and est.tecnico else "") or o.get("tecnico") or ""
    return {
        "numero": o.get("numero"),
        "cliente": o.get("cliente") or "",
        "cliente_curto": primeiro_nome(o.get("cliente") or ""),
        "telefone": o.get("telefone") or "",
        "aparelho": o.get("aparelho") or "",
        "defeito": o.get("defeito") or "",
        "status": o.get("status") or "",
        "categoria": categoria,
        "status_reconhecido": reconhecido,
        "fase": fase,
        "fase_nome": FASES[fase],
        "entrada": _iso(entrada),
        "prazo": _iso(prazo),
        "prazo_estimado": estimado,
        "atrasada": atrasada,
        "atraso_segundos": round(atraso) if atrasada else 0,
        "tecnico": tecnico,
        "local": local,
        "sem_registro": fase == "andamento" and local != "andamento",
        "motivo": est.motivo if est else None,
        "motivo_nome": MOTIVOS_PAUSA.get(est.motivo or "", est.motivo) if est and est.motivo else None,
        "desde": _iso(est.desde) if est else None,
        "segundos_trabalhados": round(est.segundos(agora)) if est else 0,
        "finalizada_em": _iso(est.finalizada_em) if est else _iso(_dt(o.get("concluida_em"), cfg)),
        "atualizada_em": o.get("atualizada_em"),
        "link": o.get("link") or "",
        "_categoria_simpllis": categoria,
    }


def _prioridade(v: dict[str, Any]) -> tuple:
    return (0 if v["atrasada"] else 1, -v["atraso_segundos"], v["prazo"] or "9999", v["entrada"] or "9999")


def itens_cliente(visoes: list[dict[str, Any]], estados: dict[str, EstadoOS], cfg: Config,
                  agora: datetime) -> list[dict[str, Any]]:
    """O que a loja precisa responder/avisar ao cliente."""
    itens = []
    for v in visoes:
        est = estados.get(v["numero"])
        contato = est.ultimo_contato if est else None
        motivo, desde = None, None
        if v["fase"] == "pronta" and v["_categoria_simpllis"] != "aguardando_retirada":
            motivo = "Avisar que está pronto"
            desde = _dt(v["finalizada_em"], cfg) or _dt(v["atualizada_em"], cfg) or _dt(v["entrada"], cfg)
        elif v["fase"] == "pausada" and v["motivo"] == "orcamento":
            motivo, desde = "Enviar orçamento", est.desde if est else None
        elif v["fase"] == "pausada" and v["motivo"] == "cliente":
            motivo, desde = "Técnico precisa falar", est.desde if est else None
        elif v["fase"] == "orcamento":
            motivo = "Enviar orçamento"
            desde = _dt(v["atualizada_em"], cfg) or _dt(v["entrada"], cfg)
        elif v["fase"] == "aguardando_cliente":
            base = _dt(v["atualizada_em"], cfg) or _dt(v["entrada"], cfg)
            limite = timedelta(hours=cfg.cobrar_aprovacao_apos_horas)
            ultimo = max([d for d in (base, contato) if d is not None], default=None)
            if ultimo is not None and agora - ultimo >= limite:
                motivo, desde = "Cobrar aprovação", ultimo + limite
        if not motivo:
            continue
        if contato is not None and desde is not None and contato >= desde:
            continue
        item = dict(v)
        item["cliente_motivo"] = motivo
        item["cliente_desde"] = _iso(desde)
        item["espera_segundos"] = round((agora - desde).total_seconds()) if desde else 0
        itens.append(item)
    itens.sort(key=lambda i: -i["espera_segundos"])
    return itens


def meta_vendas(vendas: dict[str, Any] | None, cfg: Config, agora: datetime) -> dict[str, Any]:
    hoje = agora.astimezone(cfg.tz).date()
    meta = cfg.meta_vendas(hoje)
    vendido = float((vendas or {}).get("total") or 0)
    horario = cfg.horario(hoje)
    if horario:
        abre, fecha = horario
        frac = (agora - abre).total_seconds() / max(1.0, (fecha - abre).total_seconds())
        esperado = min(1.0, max(0.0, frac))
    else:
        esperado = 1.0
    pct = vendido / meta if meta else 0.0
    if not meta:
        ritmo = "sem_meta"
    elif vendido >= meta:
        ritmo = "batida"
    elif pct >= esperado * 0.9:
        ritmo = "no_ritmo"
    else:
        ritmo = "abaixo"
    return {
        "disponivel": vendas is not None,
        "vendido": round(vendido, 2),
        "meta": meta,
        "pct": round(pct, 4),
        "esperado_pct": round(esperado, 4),
        "falta": round(max(0.0, meta - vendido), 2),
        "ritmo": ritmo,
        "quantidade": (vendas or {}).get("quantidade"),
        "ticket_medio": (vendas or {}).get("ticket_medio"),
    }


def montar(
    ordens: list[dict[str, Any]],
    estados: dict[str, EstadoOS],
    eventos_hoje: list[Evento],
    vendas: dict[str, Any] | None,
    cfg: Config,
    agora: datetime,
    sync: dict[str, Any],
) -> dict[str, Any]:
    tz = cfg.tz
    hoje = agora.astimezone(tz).date()
    ini_dia = datetime.combine(hoje, time(0, 0), tzinfo=tz)
    fim_dia = ini_dia + timedelta(days=1)

    visoes = [visao_os(o, estados.get(o.get("numero")), cfg, agora) for o in ordens]
    por_numero = {v["numero"]: v for v in visoes}
    ativas = [v for v in visoes if v["fase"] != "encerrada"]

    atrasadas = sorted((v for v in ativas if v["atrasada"]), key=lambda v: -v["atraso_segundos"])
    sem_inicio = sorted((v for v in ativas if v["fase"] == "fila"), key=lambda v: v["entrada"] or "")
    cliente = itens_cliente(ativas, estados, cfg, agora)

    tecnicos = resumo_tecnicos(cfg.tecnicos, eventos_hoje, estados, ini_dia, fim_dia, agora)
    bancada = []
    for nome, r in tecnicos.items():
        d = r.to_dict()
        atual = por_numero.get(r.os_atual or "")
        d["aparelho"] = atual["aparelho"] if atual else ""
        d["cliente"] = atual["cliente_curto"] if atual else ""
        d["os_atual_atrasada"] = bool(atual and atual["atrasada"])
        bancada.append(d)
    ordem_nomes = {n: i for i, n in enumerate(cfg.tecnicos)}
    bancada.sort(key=lambda b: ordem_nomes.get(b["nome"], 99))

    finalizadas_local = {e.os for e in eventos_hoje if e.tipo == "fim" and ini_dia <= e.ts < fim_dia}
    finalizadas_simpllis = {
        v["numero"] for v in visoes
        if v["finalizada_em"] and ini_dia <= (_dt(v["finalizada_em"], cfg) or ini_dia - timedelta(1)) < fim_dia
    }
    entraram_hoje = sum(1 for v in visoes if v["entrada"] and ini_dia <= _dt(v["entrada"], cfg) < fim_dia)

    numeros = {
        "entraram_hoje": entraram_hoje,
        "finalizadas_hoje": len(finalizadas_local | finalizadas_simpllis),
        "meta_os": cfg.meta_os(),
        "em_aberto": sum(1 for v in ativas if v["fase"] != "pronta"),
        "na_bancada": sum(1 for v in ativas if v["fase"] == "andamento"),
        "aguardando_peca": sum(1 for v in ativas if v["fase"] == "aguardando_peca"
                               or (v["fase"] == "pausada" and v["motivo"] == "peca")),
        "aguardando_cliente": sum(1 for v in ativas if v["fase"] == "aguardando_cliente"),
        "prontas": sum(1 for v in ativas if v["fase"] == "pronta"),
        "atrasadas": len(atrasadas),
        "sem_inicio": len(sem_inicio),
        "cliente": len(cliente),
    }
    desconhecidos = sorted({v["status"] for v in visoes if v["status"] and not v["status_reconhecido"]})

    return {
        "versao": VERSAO,
        "loja": cfg.loja,
        "fuso": cfg.fuso,
        "agora": _iso(agora),
        "sync": sync,
        "meta": meta_vendas(vendas, cfg, agora),
        "numeros": numeros,
        "atrasadas": atrasadas,
        "sem_inicio": sem_inicio,
        "cliente": cliente,
        "bancada": bancada,
        "desconhecidos": desconhecidos,
    }


def fila(
    ordens: list[dict[str, Any]],
    estados: dict[str, EstadoOS],
    cfg: Config,
    agora: datetime,
    tecnico: str | None = None,
) -> dict[str, Any]:
    """Pipeline do técnico: o que está com ele, o que está parado e a fila priorizada."""
    hoje = agora.astimezone(cfg.tz).date()
    ini_dia = datetime.combine(hoje, time(0, 0), tzinfo=cfg.tz)
    visoes = [visao_os(o, estados.get(o.get("numero")), cfg, agora) for o in ordens]
    conhecidas = {v["numero"] for v in visoes}
    # OS registradas pelos técnicos que (ainda) não vieram do Simpllis
    for numero, est in estados.items():
        if numero not in conhecidas and est.estado in ("andamento", "pausada"):
            visoes.append(visao_os({"numero": numero, "status": ""}, est, cfg, agora))

    def minha(v: dict[str, Any]) -> bool:
        return bool(tecnico) and v["tecnico"] == tecnico

    for v in visoes:
        v["minha"] = minha(v)
    andamento = sorted((v for v in visoes if v["fase"] == "andamento"), key=lambda v: (not v["minha"], v["desde"] or ""))
    pausadas = sorted((v for v in visoes if v["fase"] in ("pausada", "aguardando_peca", "orcamento", "aguardando_cliente")),
                      key=lambda v: (not v["minha"],) + _prioridade(v))
    a_fazer = sorted((v for v in visoes if v["fase"] == "fila"), key=_prioridade)
    prontas_hoje = sorted(
        (v for v in visoes if v["fase"] == "pronta" and v["finalizada_em"]
         and (_dt(v["finalizada_em"], cfg) or ini_dia) >= ini_dia),
        key=lambda v: v["finalizada_em"] or "", reverse=True,
    )
    return {"agora": _iso(agora), "tecnico": tecnico, "andamento": andamento, "pausadas": pausadas,
            "a_fazer": a_fazer, "prontas_hoje": prontas_hoje}
