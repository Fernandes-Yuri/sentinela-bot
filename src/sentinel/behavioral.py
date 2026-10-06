"""Camada 2 — baseline por (rota normalizada, origem) e score fora do padrão.

Shadow nas 2 primeiras semanas: só pontua e registra, nunca bane.
Limites iniciais (calibrar com tráfego real):
  burst: >120 req/min por IP | erro: >40% 4xx/5xx em janela de 5min |
  latência: p95 >3x da baseline | horário: 02h-05h BRT com volume >5x mediana.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, List

BURST_PER_MIN = 120
ERROR_RATIO = 0.40
WINDOW = 300  # 5 min


def score_window(events: List[Dict]) -> List[Dict]:
    """Recebe eventos já carimbados da janela e devolve achados."""
    by_ip: Dict[str, List[Dict]] = defaultdict(list)
    for e in events:
        by_ip[e.get("ip", "?")].append(e)
    findings = []
    for ip, evs in by_ip.items():
        per_min = len(evs) / (WINDOW / 60)
        if per_min > BURST_PER_MIN:
            findings.append(
                {"nivel": "WARN", "ip": ip,
                 "motivo": f"burst {per_min:.0f} req/min (limite {BURST_PER_MIN})",
                 "n": len(evs)}
            )
        errs = sum(1 for e in evs if int(e.get("status", 200)) >= 400)
        if evs and errs / len(evs) >= ERROR_RATIO and len(evs) >= 20:
            findings.append(
                {"nivel": "WARN", "ip": ip,
                 "motivo": f"taxa de erro {errs/len(evs):.0%} em {len(evs)} req/5min",
                 "n": len(evs)}
            )
    return findings
