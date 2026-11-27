"""Acesso ao RDS — reusa as tabelas do gateway, nada paralelo.

- Ban/desban escreve em `security_blocked_ips` (mig 007): o enforcement
  continua sendo o do gateway; o sentinela só opera a mesma tabela.
- Toda proposta/decisão/resultado vai para `sentinel_actions` (mig 002).
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone

import asyncpg

from . import config


async def _pool() -> asyncpg.Pool:
    url = config.database_url()
    if not url:
        raise RuntimeError("sem SENTINEL_DATABASE_URL (credencial exclusiva do sentinela)")
    return await asyncpg.create_pool(url, min_size=1, max_size=2)


async def ban_ip(ip: str, reason: str, hours: int = 24) -> str:
    pool = await _pool()
    try:
        await pool.execute(
            """
            INSERT INTO security_blocked_ips (ip, reason, violations, blocked_until, updated_at)
            VALUES ($1, $2, 1, NOW() + ($3 || ' hours')::interval, NOW())
            ON CONFLICT (ip) DO UPDATE SET
              reason = EXCLUDED.reason,
              violations = security_blocked_ips.violations + 1,
              blocked_until = NOW() + ($3 || ' hours')::interval,
              updated_at = NOW()
            """,
            ip, f"sentinela: {reason}", str(hours),
        )
        return f"IP {ip} banido por {hours}h"
    finally:
        await pool.close()


async def unban_ip(ip: str) -> str:
    pool = await _pool()
    try:
        row = await pool.fetchrow("DELETE FROM security_blocked_ips WHERE ip = $1 RETURNING ip", ip)
        return f"IP {ip} desbanido" if row else f"IP {ip} não estava banido"
    finally:
        await pool.close()


async def propose(tipo: str, nivel: str, alvo: str, motivo: str, ttl_s: int,
                  pendente: dict | None = None) -> dict:
    """Grava a proposta; `pendente` é o payload do alerta (outbox, DT-011).

    Enquanto a entrega no Telegram não for confirmada, `resultado` guarda
    `pendente:{json}` — é por aí que reentregar_pendentes() acha o que falta
    mandar. Confirmada, vira `entregue:{iso}` e nunca mais é reenviada.
    """
    pool = await _pool()
    try:
        nonce = secrets.token_urlsafe(16)
        registro = (
            f"pendente:{json.dumps(pendente, ensure_ascii=False)}"
            if pendente else ""
        )
        row = await pool.fetchrow(
            """
            INSERT INTO sentinel_actions (tipo, alvo, motivo, nivel, nonce, expires_at, resultado)
            VALUES ($1, $2, $3, $4, $5, NOW() + ($6 || ' seconds')::interval, $7)
            RETURNING id, nonce
            """,
            tipo, alvo, motivo, nivel, nonce, str(ttl_s), registro,
        )
        return {"id": row["id"], "nonce": nonce}
    finally:
        await pool.close()


async def marcar_entregue(nonce: str) -> None:
    """Confirma a entrega do alerta (só após o envio no Telegram funcionar)."""
    pool = await _pool()
    try:
        await pool.execute(
            "UPDATE sentinel_actions SET resultado=$2 "
            "WHERE nonce=$1 AND status='proposta'",
            nonce,
            "entregue:" + datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
    finally:
        await pool.close()


async def pendentes_de_entrega() -> list[dict]:
    """Outbox: propostas gravadas cuja entrega no Telegram não foi confirmada.

    Só `pendente:%` — linhas antigas com resultado vazio (pré-DT-011) têm
    estado de entrega desconhecido e não são reenviadas às cegas. As
    expiradas saem da fila: o botão já não vale nada.
    """
    pool = await _pool()
    try:
        rows = await pool.fetch(
            """
            SELECT nonce, tipo, alvo, motivo, resultado
            FROM sentinel_actions
            WHERE status = 'proposta'
              AND resultado LIKE 'pendente:%'
              AND expires_at > NOW()
            ORDER BY created_at ASC
            """
        )
        return [dict(r) for r in rows]
    finally:
        await pool.close()


async def claim(nonce: str) -> dict | None:
    """Reivindica proposta válida uma única vez (botão de uso único)."""
    pool = await _pool()
    try:
        row = await pool.fetchrow(
            """
            UPDATE sentinel_actions
            SET status = 'aprovada', decided_at = NOW()
            WHERE nonce = $1 AND status = 'proposta' AND expires_at > NOW()
            RETURNING id, tipo, alvo, motivo, nivel
            """,
            nonce,
        )
        return dict(row) if row else None
    finally:
        await pool.close()


async def set_status(nonce: str, status: str, resultado: str = "") -> None:
    pool = await _pool()
    try:
        await pool.execute(
            "UPDATE sentinel_actions SET status=$2, decided_at=NOW(), resultado=$3 WHERE nonce=$1",
            nonce, status, resultado[:1000],
        )
    finally:
        await pool.close()


async def claim_totp(nonce: str) -> dict | None:
    """DT-009: resposta TOTP válida — transição atômica única de volta a aprovada.

    Só sai de 'aguardando_totp' uma vez; replay de um segundo reply válido
    (ou chegada atrasada de uma proposta já executada/expirada) não acha
    linha e não executa nada.
    """
    pool = await _pool()
    try:
        row = await pool.fetchrow(
            """
            UPDATE sentinel_actions
            SET status = 'aprovada', decided_at = NOW()
            WHERE nonce = $1 AND status = 'aguardando_totp' AND expires_at > NOW()
            RETURNING id, tipo, alvo, motivo, nivel
            """,
            nonce,
        )
        return dict(row) if row else None
    finally:
        await pool.close()


async def claim_segundo_aceite(nonce: str) -> dict | None:
    """DT-009: segundo aceite do totp_duplo — claim único e auditado.

    A execução de uma ação totp_duplo só acontece por aqui; dois toques no
    botão de confirmação resultam em uma única execução.
    """
    pool = await _pool()
    try:
        row = await pool.fetchrow(
            """
            UPDATE sentinel_actions
            SET status = 'aprovada', decided_at = NOW()
            WHERE nonce = $1 AND status = 'aguardando_segundo_aceite' AND expires_at > NOW()
            RETURNING id, tipo, alvo, motivo, nivel
            """,
            nonce,
        )
        return dict(row) if row else None
    finally:
        await pool.close()


async def expire_overdue() -> int:
    pool = await _pool()
    try:
        n = await pool.execute(
            "UPDATE sentinel_actions SET status='expirada' "
            "WHERE status IN ('proposta','aguardando_totp','aguardando_segundo_aceite') "
            "AND expires_at <= NOW()"
        )
        try:
            return int(n.split()[-1])
        except (ValueError, IndexError):
            return 0
    finally:
        await pool.close()
