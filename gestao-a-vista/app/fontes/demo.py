"""Fonte de demonstração: dados fictícios realistas para ver as telas funcionando.

Gera um conjunto estável de OS (ancorado na hora em que o servidor subiu),
faz chegar OS novas ao longo do dia e as vendas crescerem conforme o horário.
Nada aqui fala com o Simpllis.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

APARELHOS = [
    ("iPhone 13", "Troca de tela"), ("iPhone 11", "Bateria viciada"), ("iPhone 14 Pro", "Não carrega"),
    ("iPhone XR", "Face ID não funciona"), ("iPhone 12", "Câmera traseira"), ("iPhone 15", "Vidro traseiro"),
    ("Samsung A54", "Tela quebrada"), ("Redmi Note 12", "Não liga"), ("iPad 9ª geração", "Touch falhando"),
    ("Apple Watch S7", "Tela trincada"), ("MacBook Air M1", "Teclado"), ("Moto G84", "Bateria estufada"),
    ("iPhone 13 Pro Max", "Alto-falante"), ("iPhone SE 2020", "Botão home"), ("iPhone 14", "Molhou"),
    ("Samsung S23", "Conector de carga"), ("iPhone 12 Pro", "Sem sinal"), ("iPhone 15 Pro", "Tela verde"),
]
CLIENTES = [
    "Andressa Costa", "João Pereira", "Mariana Souza", "Carlos Henrique", "Fernanda Lima", "Rodrigo Alves",
    "Patrícia Gomes", "Thiago Martins", "Juliana Rocha", "Marcos Vinícius", "Camila Ribeiro",
    "Gustavo Ferreira", "Aline Barbosa", "Felipe Cardoso", "Larissa Mendes", "Eduardo Nunes",
    "Beatriz Santos", "Rafael Moreira", "Vanessa Teixeira", "Diego Araújo", "Natália Duarte",
    "Leonardo Pires", "Tatiane Freitas", "André Lopes", "Simone Batista", "Vitor Hugo",
]

# (status, horas atrás da entrada, prazo em horas)
BASE = [
    ("Aberta", 70, 48), ("Aberta", 26, 48), ("Aberta", 5, 48), ("Aberta", 3, 24), ("Aberta", 1.2, 48),
    ("Em andamento", 30, 48), ("Em andamento", 50, 48), ("Em andamento", 20, 48), ("Em andamento", 8, 24),
    ("Aguardando peça", 96, 120), ("Aguardando peça", 52, 72), ("Aguardando peça", 28, 96),
    ("Orçamento", 6, 48), ("Orçamento", 22, 48),
    ("Aguardando aprovação", 40, 72), ("Aguardando aprovação", 9, 72), ("Aguardando aprovação", 30, 72),
    ("Pronta", 50, 48), ("Pronta", 7, 24), ("Pronta", 26, 48), ("Pronta", 4, 24),
    ("Entregue", 30, 48), ("Entregue", 22, 48), ("Entregue", 48, 48),
    ("Aberta", 54, 48), ("Em andamento", 75, 48),
]
NUMERO_INICIAL = 5120


class FonteDemo:
    nome = "demo"

    def __init__(self, cfg):
        self.cfg = cfg
        self.ancora = datetime.now(cfg.tz).replace(second=0, microsecond=0)
        self.rng = random.Random(self.ancora.date().toordinal())
        self.base = self._gerar_base()

    def _os(self, i: int, status: str, entrada: datetime, prazo_h: float) -> dict[str, Any]:
        aparelho, defeito = APARELHOS[i % len(APARELHOS)]
        cliente = CLIENTES[(i * 7) % len(CLIENTES)]
        concluida = None
        if status in ("Pronta", "Entregue"):
            concluida = min(self.ancora - timedelta(minutes=20 + i * 9), entrada + timedelta(hours=prazo_h * 0.8))
        return {
            "numero": str(NUMERO_INICIAL + i),
            "id": str(90000 + i),
            "cliente": cliente,
            "telefone": f"(67) 9{self.rng.randint(8000, 9999)}-{self.rng.randint(1000, 9999)}",
            "aparelho": aparelho,
            "defeito": defeito,
            "status": status,
            "entrada": entrada.isoformat(),
            "prazo": (entrada + timedelta(hours=prazo_h)).isoformat(),
            "concluida_em": concluida.isoformat() if concluida else None,
            "tecnico": "",
            "valor": float(self.rng.choice([189, 249, 320, 450, 590, 780, 1290])),
            "atualizada_em": (entrada + timedelta(hours=min(2.0, prazo_h / 4))).isoformat(),
            "link": "",
        }

    def _gerar_base(self) -> list[dict[str, Any]]:
        out = []
        for i, (status, horas, prazo) in enumerate(BASE):
            entrada = self.ancora - timedelta(hours=horas)
            out.append(self._os(i, status, entrada, prazo))
        return out

    def _novas(self, agora: datetime) -> list[dict[str, Any]]:
        """Chega uma OS nova a cada ~40 min desde que o servidor subiu (máx. 8)."""
        n = min(8, int((agora - self.ancora).total_seconds() // 2400))
        return [self._os(len(BASE) + k, "Aberta", self.ancora + timedelta(minutes=40 * (k + 1)), 48)
                for k in range(n)]

    def buscar_ordens(self) -> list[dict[str, Any]]:
        agora = datetime.now(self.cfg.tz)
        return self.base + self._novas(agora)

    def buscar_vendas_hoje(self) -> dict[str, Any] | None:
        agora = datetime.now(self.cfg.tz)
        meta = self.cfg.meta_vendas(agora.date())
        horario = self.cfg.horario(agora.date())
        if not meta or not horario:
            return {"total": 0.0, "quantidade": 0, "ticket_medio": 0.0}
        abre, fecha = horario
        frac = min(1.0, max(0.0, (agora - abre).total_seconds() / (fecha - abre).total_seconds()))
        fator = 0.78 + (self.ancora.date().toordinal() % 7) * 0.06
        ruido = random.Random(int(agora.timestamp() // 600)).uniform(-0.03, 0.03)
        total = round(max(0.0, meta * frac * (fator + ruido)), 2)
        qtd = max(0, int(total // 410))
        return {"total": total, "quantidade": qtd, "ticket_medio": round(total / qtd, 2) if qtd else 0.0}

    def eventos_iniciais(self) -> list[dict[str, Any]]:
        """Registros de exemplo dos técnicos para a bancada não começar vazia."""
        tecs = self.cfg.tecnicos or ["Técnico 1", "Técnico 2", "Técnico 3"]
        t = lambda m: self.ancora - timedelta(minutes=m)  # noqa: E731
        n = lambda i: str(NUMERO_INICIAL + i)  # noqa: E731
        a, b, c = (tecs + tecs + tecs)[:3]
        return [
            # A: terminou uma, agora está numa OS há 47 min
            {"ts": t(190), "tecnico": a, "os": n(19), "tipo": "inicio"},
            {"ts": t(120), "tecnico": a, "os": n(19), "tipo": "fim"},
            {"ts": t(47), "tecnico": a, "os": n(5), "tipo": "inicio"},
            # B: pausou por peça, depois pegou outra há 12 min
            {"ts": t(160), "tecnico": b, "os": n(10), "tipo": "inicio"},
            {"ts": t(115), "tecnico": b, "os": n(10), "tipo": "pausa", "motivo": "peca"},
            {"ts": t(110), "tecnico": b, "os": n(6), "tipo": "inicio"},
            {"ts": t(30), "tecnico": b, "os": n(6), "tipo": "fim"},
            {"ts": t(12), "tecnico": b, "os": n(7), "tipo": "inicio"},
            # C: começou uma, largou no meio para outra (troca automática)
            {"ts": t(95), "tecnico": c, "os": n(8), "tipo": "inicio"},
            {"ts": t(64), "tecnico": c, "os": n(8), "tipo": "pausa", "motivo": "troca", "auto": True},
            {"ts": t(64), "tecnico": c, "os": n(25), "tipo": "inicio"},
            {"ts": t(20), "tecnico": c, "os": n(25), "tipo": "pausa", "motivo": "cliente"},
            {"ts": t(18), "tecnico": c, "os": n(12), "tipo": "inicio"},
        ]
