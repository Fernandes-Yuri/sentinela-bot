"""Acesso ao RDS — reusa as tabelas do gateway, nada paralelo.

- Ban/desban escreve em `security_blocked_ips` (mig 007): o enforcement
  continua sendo o do gateway; o sentinela só opera a mesma tabela.
- Toda proposta/decisão/resultado vai para `sentinel_actions` (mig 002).
"""
from __future__ import annotations

import secrets

import asyncpg

from . import config


async def _pool() -> asyncpg.Pool:
    url = config.database_url()
    if not url:
        raise RuntimeError("sem DATABASE_URL (SENTINEL_DATABASE_URL ou gateway .env)")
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


async def propose(tipo: str, nivel: str, alvo: str, motivo: str, ttl_s: int) -> dict:
    pool = await _pool()
    try:
        nonce = secrets.token_urlsafe(16)
        row = await pool.fetchrow(
            """
            INSERT INTO sentinel_actions (tipo, alvo, motivo, nivel, nonce, expires_at)
            VALUES ($1, $2, $3, $4, $5, NOW() + ($6 || ' seconds')::interval)
            RETURNING id, nonce
            """,
            tipo, alvo, motivo, nivel, nonce, str(ttl_s),
        )
        return {"id": row["id"], "nonce": nonce}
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


async def expire_overdue() -> int:
    pool = await _pool()
    try:
        n = await pool.execute(
            "UPDATE sentinel_actions SET status='expirada' "
            "WHERE status IN ('proposta','aguardando_totp') AND expires_at <= NOW()"
        )
        try:
            return int(n.split()[-1])
        except (ValueError, IndexError):
            return 0
    finally:
        await pool.close()

