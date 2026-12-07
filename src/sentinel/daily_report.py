"""Relatório diário e sob demanda — consolida métricas do sistema e envia.

Métricas coletadas:
- Saúde do Gateway Local (127.0.0.1:8080/health) com latência
- Saúde do Banco de Dados RDS (PostgreSQL) e contagem de IPs bloqueados
- Recursos do sistema (Uso de disco, memória livre e uptime)
- Agregação de tráfego das últimas 24h a partir de security_request_events
- Custos estimados a partir do catálogo local de serviços (sem API de billing)
"""
from __future__ import annotations

import asyncio
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import boto3
from botocore.config import Config as BotoConfig
import httpx

from . import backup_audit, config, cost_model, heartbeat


def get_disk_usage(path: str = "/") -> dict:
    """Coleta percentual usado e espaço livre do disco."""
    try:
        target = path if os.path.exists(path) else "."
        usage = shutil.disk_usage(target)
        free_gb = usage.free / (1024 ** 3)
        total_gb = usage.total / (1024 ** 3)
        used_pct = round((usage.used / usage.total) * 100)
        return {
            "pct": used_pct,
            "free_gb": round(free_gb, 1),
            "total_gb": round(total_gb, 1),
            "text": f"{used_pct}% usado ({free_gb:.1f} GB livres)",
        }
    except Exception:
        return {"pct": 0, "free_gb": 0.0, "total_gb": 0.0, "text": "N/A"}


def get_mem_usage() -> dict:
    """Coleta percentual de memória usada e disponível via /proc/meminfo."""
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            vals: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                parts = line.split(":")
                if len(parts) == 2:
                    vals[parts[0].strip()] = int(parts[1].strip().split()[0])
            total_kb = vals.get("MemTotal", 0)
            avail_kb = vals.get("MemAvailable", 0)
            if total_kb > 0:
                used_kb = total_kb - avail_kb
                used_pct = round((used_kb / total_kb) * 100)
                avail_mb = round(avail_kb / 1024)
                return {
                    "pct": used_pct,
                    "avail_mb": avail_mb,
                    "text": f"{used_pct}% usada ({avail_mb} MB livres)",
                }
    except Exception:
        pass
    return {"pct": 0, "avail_mb": 0, "text": "N/A"}


def _format_uptime(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    days = int(sec // 86400)
    hours = int((sec % 86400) // 3600)
    mins = int((sec % 3600) // 60)
    parts: list[str] = []
    if days > 0:
        parts.append(f"{days} dia{'s' if days > 1 else ''}")
    if hours > 0:
        parts.append(f"{hours} h")
    parts.append(f"{mins} min")
    return ", ".join(parts)


def get_uptime_text() -> str:
    """Calcula uptime a partir de /proc/uptime."""
    try:
        uptime_file = Path("/proc/uptime")
        if uptime_file.exists():
            sec = float(uptime_file.read_text(encoding="utf-8").split()[0])
            return _format_uptime(sec)
    except Exception:
        pass
    return "N/A"


def _describe_ec2_sync(instance_id: str) -> dict:
    ec2 = boto3.client(
        "ec2",
        region_name=config.AWS_REGION,
        config=BotoConfig(connect_timeout=3, read_timeout=3, retries={"max_attempts": 1}),
    )
    resp = ec2.describe_instances(InstanceIds=[instance_id])
    reservations = resp.get("Reservations") or []
    instances = reservations[0].get("Instances") if reservations else []
    if not instances:
        return {"ok": False, "state": "desconhecido", "private_ip": "", "uptime": "N/A", "text": "❌ Não encontrada"}
    inst = instances[0]
    state = (inst.get("State") or {}).get("Name", "desconhecido")
    private_ip = inst.get("PrivateIpAddress") or ""
    launch_time = inst.get("LaunchTime")
    uptime = "N/A"
    if isinstance(launch_time, datetime):
        uptime = _format_uptime((datetime.now(timezone.utc) - launch_time).total_seconds())
    ok = state == "running"
    icon = "✅" if ok else "❌"
    return {
        "ok": ok,
        "state": state,
        "private_ip": private_ip,
        "uptime": uptime,
        "text": f"{icon} {state} · Uptime: {uptime}",
    }


async def check_ec2_instance_status(instance_id: str = config.WEBSERVICE_INSTANCE_ID) -> dict:
    """Consulta estado e uptime de uma instância EC2 via AWS API sem bloquear o loop."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(_describe_ec2_sync, instance_id), timeout=5.0)
    except Exception as e:
        return {
            "ok": False,
            "state": "erro",
            "private_ip": "",
            "uptime": "N/A",
            "text": f"⚠️ Indisponível ({type(e).__name__})",
        }


async def check_webservice_health(url: str | None = None) -> dict:
    """Verifica resposta e latência HTTP do painel admin (ec2-webservice) pela VPC."""
    target = url or config.WEBSERVICE_URL
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=True) as client:
            r = await client.get(target)
            lat_ms = round((time.time() - t0) * 1000, 1)
            ok = 200 <= r.status_code < 400
            return {
                "ok": ok,
                "status": r.status_code,
                "lat_ms": lat_ms,
                "text": f"{'✅' if ok else '❌'} HTTP {r.status_code} ({lat_ms} ms)",
            }
    except Exception as e:
        return {
            "ok": False,
            "status": 0,
            "lat_ms": 0,
            "text": f"❌ Indisponível ({type(e).__name__})",
        }


async def check_gateway_health(url: str = "http://127.0.0.1:8080/health") -> dict:
    """Verifica resposta e latência do endpoint de saúde (/health e /ready) do gateway."""
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(url)
            lat_ms = round((time.time() - t0) * 1000, 1)
            ok = r.status_code == 200

            # Prova de prontidão fim-a-fim (se rota base permitir)
            ready_info = ""
            ready_ok = False
            db_ready = False
            if url.endswith("/health"):
                ready_url = url[:-7] + "/ready"
                try:
                    r_ready = await client.get(ready_url)
                    ready_ok = r_ready.status_code == 200
                    ready_info = f" · ready {'ok' if ready_ok else str(r_ready.status_code)}"
                    if ready_ok:
                        try:
                            payload = r_ready.json()
                            db_ready = payload.get("database", {}).get("status") == "ok"
                        except Exception:
                            db_ready = True
                except Exception:
                    pass

            return {
                "ok": ok,
                "status": r.status_code,
                "lat_ms": lat_ms,
                "ready_ok": ready_ok,
                "db_ready": db_ready,
                "text": f"{'✅' if ok else '❌'} HTTP {r.status_code} ({lat_ms} ms{ready_info})",
            }
    except Exception as e:
        return {
            "ok": False,
            "status": 0,
            "lat_ms": 0,
            "ready_ok": False,
            "db_ready": False,
            "text": f"❌ Indisponível ({type(e).__name__})",
        }


async def check_database_status(*, gateway_db_ready: bool = False) -> dict:
    """Verifica conectividade com RDS e quantidade de bloqueios ativos."""
    url = config.database_url()
    if not url:
        if gateway_db_ready:
            return {
                "ok": True,
                "blocked": 0,
                "text": "✅ OK via gateway (SENTINEL_DATABASE_URL pendente no bot)",
            }
        return {"ok": False, "blocked": 0, "text": "⚠️ SENTINEL_DATABASE_URL não configurada"}
    try:
        conn = await asyncpg.connect(url, timeout=4.0)
        try:
            row = await conn.fetchrow(
                "SELECT COUNT(*) FROM security_blocked_ips WHERE blocked_until > NOW()"
            )
            blocked = row[0] if row else 0
            return {
                "ok": True,
                "blocked": blocked,
                "text": f"✅ Conectado ({blocked} bloqueios ativos)",
            }
        finally:
            await conn.close()
    except Exception as e:
        return {
            "ok": False,
            "blocked": 0,
            "text": f"❌ Falha de conexão ({type(e).__name__})",
        }


async def collect_traffic_metrics(hours: int = 24) -> dict:
    """Coleta métricas agregadas de tráfego das últimas N horas em security_request_events."""
    url = config.database_url()
    if not url:
        return {"has_data": False, "error": "sem_db"}

    try:
        conn = await asyncpg.connect(url, timeout=4.0)
        try:
            stats_row = await conn.fetchrow(
                """
                SELECT
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE status >= 200 AND status < 300) AS n_2xx,
                    COUNT(*) FILTER (WHERE status >= 400 AND status < 500) AS n_4xx,
                    COUNT(*) FILTER (WHERE status >= 500) AS n_5xx,
                    COALESCE(ROUND(PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY duration_ms))::int, 0) AS p95_ms
                FROM security_request_events
                WHERE occurred_at >= NOW() - ($1 || ' hours')::interval
                """,
                str(hours),
            )

            total = stats_row["total"] if stats_row else 0
            if total == 0:
                return {
                    "has_data": False,
                    "total": 0,
                    "n_2xx": 0,
                    "n_4xx": 0,
                    "n_5xx": 0,
                    "p95_ms": 0,
                    "sources": {},
                    "top_routes": [],
                    "anomalies": [],
                }

            source_rows = await conn.fetch(
                """
                SELECT COALESCE(source, 'desconhecido') AS source, COUNT(*) AS count
                FROM security_request_events
                WHERE occurred_at >= NOW() - ($1 || ' hours')::interval
                GROUP BY source
                ORDER BY count DESC
                """,
                str(hours),
            )
            sources = {r["source"]: r["count"] for r in source_rows}

            route_rows = await conn.fetch(
                """
                SELECT route, COUNT(*) AS count
                FROM security_request_events
                WHERE occurred_at >= NOW() - ($1 || ' hours')::interval
                GROUP BY route
                ORDER BY count DESC
                LIMIT 3
                """,
                str(hours),
            )
            top_routes = [f"{r['route']} ({r['count']})" for r in route_rows]

            signal_rows = await conn.fetch(
                """
                SELECT signal, COUNT(*) AS count
                FROM security_request_events
                WHERE occurred_at >= NOW() - ($1 || ' hours')::interval AND signal != 'normal'
                GROUP BY signal
                ORDER BY count DESC
                LIMIT 3
                """,
                str(hours),
            )
            anomalies = [f"{r['signal']}: {r['count']}" for r in signal_rows]

            return {
                "has_data": True,
                "total": total,
                "n_2xx": stats_row["n_2xx"],
                "n_4xx": stats_row["n_4xx"],
                "n_5xx": stats_row["n_5xx"],
                "p95_ms": stats_row["p95_ms"],
                "sources": sources,
                "top_routes": top_routes,
                "anomalies": anomalies,
            }
        finally:
            await conn.close()
    except Exception as e:
        return {"has_data": False, "error": type(e).__name__}


async def generate_daily_report(title: str = "📊 Relatório do Sistema — Sentinela Braga") -> str:
    """Gera o relatório completo consolidando saúde, sistema e tráfego."""
    tz_brt = timezone(timedelta(hours=-3))
    agora_brt = datetime.now(timezone.utc).astimezone(tz_brt).strftime("%d/%m/%Y %H:%M BRT")

    gw = await check_gateway_health()
    ws_ec2 = await check_ec2_instance_status(config.WEBSERVICE_INSTANCE_ID)
    ws_url = f"http://{ws_ec2['private_ip']}:3000/" if ws_ec2.get("private_ip") else config.WEBSERVICE_URL
    ws = await check_webservice_health(ws_url)
    db = await check_database_status(gateway_db_ready=bool(gw.get("db_ready")))
    disk = get_disk_usage()
    mem = get_mem_usage()
    uptime = get_uptime_text()
    traffic = await collect_traffic_metrics(hours=24)

    linhas = [
        title,
        f"🕒 {agora_brt}",
        "",
        "🏥 Saúde dos Serviços:",
        f"• Gateway Local (8080): {gw['text']}",
        f"• Webservice Admin (3000): {ws['text']}",
        f"• Banco RDS: {db['text']}",
        "",
        "🖥️ Recursos das Instâncias:",
        f"• Gateway: Disco {disk['text']} · Memória {mem['text']} · Uptime {uptime}",
        f"• Webservice: {ws_ec2['text']}",
        "",
        "📈 Tráfego (últimas 24h):",
    ]

    if traffic.get("has_data"):
        linhas.append(f"• Total: {traffic['total']} req | p95: {traffic['p95_ms']} ms")
        linhas.append(f"• Status: 2xx: {traffic['n_2xx']} | 4xx: {traffic['n_4xx']} | 5xx: {traffic['n_5xx']}")
        src_parts = [f"{k}: {v}" for k, v in traffic.get("sources", {}).items()]
        if src_parts:
            linhas.append(f"• Origens: {' | '.join(src_parts)}")
        if traffic.get("top_routes"):
            linhas.append(f"• Top rotas: {', '.join(traffic['top_routes'])}")
        if traffic.get("anomalies"):
            linhas.append(f"• Sinais fora do padrão: {', '.join(traffic['anomalies'])}")
    else:
        err = traffic.get("error")
        if err == "sem_db":
            linhas.append("• Indisponível (SENTINEL_DATABASE_URL não configurada no bot)")
        elif err:
            linhas.append(f"• Sem métricas ({err})")
        else:
            linhas.append("• 0 requisições registradas na janela")

    linhas.append("")
    linhas.append("🔒 Segurança:")
    linhas.append(f"• Bloqueios em vigor: {db.get('blocked', 0)} IP(s)")
    # DT-011: atraso/checkpoint do analisador visíveis (DT-013 soma erros)
    linhas.append(f"• Analisador: {heartbeat.linha()}")

    # Custos: estimativa pelo catálogo local de serviços — o SCP da Org nega
    # billing:GetCredits, então o bot não depende mais de API de faturamento.
    linhas.append("")
    linhas.extend(cost_model.format_daily_report_section())

    backup_summary = await backup_audit.get_backup_summary_for_daily_report()
    linhas.append("")
    linhas.append("📦 Backup Soberano (Cloudflare R2):")
    linhas.append(f"• {backup_summary['text']}")

    return "\n".join(linhas)
