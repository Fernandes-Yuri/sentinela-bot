"""Máquina de estados do segundo fator (DT-009).

Vincula a mensagem do Telegram que pediu o TOTP à proposta correspondente
(nonce), ao alvo e ao prazo da etapa, e sobrevive a restart — mesmo padrão
do checkpoint do DT-011 (STATE_DIR + escrita atômica).

A fonte da verdade do QUE executar é o banco (claim por status); este
arquivo só carrega a ligação mensagem -> nonce e os prazos, para que o
reply chegue na proposta certa e uma proposta já consumida nunca execute de
novo.

Estados de uma proposta (coluna status de sentinel_actions):

    proposta -> aprovada -> aguardando_totp -> aprovada -> executada/falhou
                                     |
                        totp_duplo:  -> aguardando_segundo_aceite -> aprovada
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import config

ETAPA_TOTP = "totp"
ETAPA_SEGUNDO = "segundo_aceite"


def _path() -> Path:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    return config.STATE_DIR / "totp_pendentes.json"


def _load() -> dict:
    try:
        dados = json.loads(_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _save(dados: dict) -> None:
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _path())


def expirado(entry: dict) -> bool:
    """True se o prazo da etapa atual já passou."""
    return time.time() > float(entry.get("expira_em", 0.0))


def registrar(nonce: str, tipo: str, alvo: str, nivel: str, chat: str,
              mensagem_id: int, ttl_s: int, etapa: str = ETAPA_TOTP) -> None:
    """Vincula a mensagem enviada à proposta e ao prazo da etapa."""
    if not mensagem_id:
        return
    dados = _load()
    dados[nonce] = {
        "nonce": nonce, "tipo": tipo, "alvo": alvo, "nivel": nivel,
        "chat": str(chat), "mensagem_id": int(mensagem_id),
        "expira_em": time.time() + ttl_s, "etapa": etapa,
    }
    _save(dados)


def por_mensagem(mensagem_id) -> dict | None:
    """Acha a proposta pendente vinculada à mensagem respondida."""
    if mensagem_id is None:
        return None
    try:
        alvo = int(mensagem_id)
    except (TypeError, ValueError):
        return None
    for entry in _load().values():
        if entry.get("mensagem_id") == alvo:
            return entry
    return None


def por_nonce(nonce: str) -> dict | None:
    return _load().get(nonce)


def remover(nonce: str) -> None:
    dados = _load()
    if dados.pop(nonce, None) is not None:
        _save(dados)


def limpar_expirados() -> int:
    """Dropa vínculos cujo prazo da etapa passou. Chamar no startup."""
    dados = _load()
    vivos = {k: v for k, v in dados.items() if not expirado(v)}
    removidos = len(dados) - len(vivos)
    if removidos:
        _save(vivos)
    return removidos
