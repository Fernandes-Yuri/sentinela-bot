"""Relatório diário 07h BRT — consolida sentinel_daily_summary e envia.

Métricas: volume por origem (android/pwa/portal/meta/scan), top rotas
(req, p95, %4xx/%5xx + diff vs ontem), IPs suspeitos/bloqueados,
OTP/TOTP/login falhas vs sucesso, saúde (health, RDS, disco, cert).
Roda no APScheduler da EC2; reusa o corpo HTML do server_monitor.py
para o e-mail e manda o resumo no Telegram.
"""
from __future__ import annotations


def build_summary(day_stats: dict, prev_stats: dict | None = None) -> str:
    prev_stats = prev_stats or {}

    def vol(origem: str) -> str:
        n = int(day_stats.get(f"vol_{origem}", 0))
        if not prev_stats:
            return f"{n} req"
        return f"{n} req ({n - int(prev_stats.get(f'vol_{origem}', 0)):+d} vs ontem)"

    linhas = [
        "📊 Relatório diário — 07h",
        "",
        f"• Android: {vol('android')}",
        f"• PWA: {vol('pwa')}",
        f"• Portal: {vol('portal')} | Meta: {vol('meta')} | Scan bloqueado: {day_stats.get('scan_blocked', 0)}",
        "",
        f"• p95 global: {day_stats.get('p95_ms', 0)} ms | 5xx: {day_stats.get('n_5xx', 0)} | 4xx: {day_stats.get('n_4xx', 0)}",
        f"• Bloqueios ativos: {day_stats.get('blocked', 0)}",
        f"• Saúde: {day_stats.get('health_line', 'RDS ok')}",
    ]
    return "\n".join(linhas)
