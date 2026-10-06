"""Snippet de middleware de carimbo para importar no gateway (F1, shadow).

Princípios: nunca quebra o request (try/except), nunca lê corpo,
nunca loga Authorization/OTP/PHI. Só carimba metadados e enfileira
em memória para flush batch do analisador.
"""
from __future__ import annotations

import time
from collections import deque
from typing import Deque, Dict

RING: Deque[Dict] = deque(maxlen=5000)

# Paths cujo volume alto é normal e não deve gerar ruído comportamental.
QUIET_PATHS = {"/health", "/api/app/latest"}


def stamp_request(
    *,
    method: str,
    path: str,
    status: int,
    latency_ms: float,
    ip: str,
    user_agent: str = "",
    client: str = "",
    uid_hash: str = "",
) -> None:
    try:
        RING.append(
            {
                "ts": time.time(),
                "method": method[:8],
                "path": _normalize(path),
                "status": int(status),
                "latency_ms": float(latency_ms),
                "ip": ip[:64],
                "ua": (user_agent or "")[:160],
                "client": (client or "")[:32],
                "uid": (uid_hash or "")[:64],
            }
        )
    except Exception:
        pass


def _normalize(path: str) -> str:
    # Colapsa IDs para baseline por rota: /api/x/123 -> /api/x/:id
    import re

    p = (path or "/")[:200]
    p = re.sub(r"/\d+(?=/|$)", "/:id", p)
    p = re.sub(r"/[0-9a-f-]{8,}(?=/|$)", "/:id", p, flags=re.IGNORECASE)
    return p
