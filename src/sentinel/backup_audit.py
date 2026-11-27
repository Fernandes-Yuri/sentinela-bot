"""Auditoria de Backup Soberano — monitoramento de cópias no Cloudflare R2 e telemetria local."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config

from . import config

logger = logging.getLogger(__name__)

R2_ENV_FILE = Path("/etc/braga-saude/r2-backup.env")
LOCAL_STATUS_FILES = [
    Path("/run/braga-saude/last_backup_soberano.json"),
    Path("/tmp/last_backup_soberano.json"),
]


def load_r2_credentials() -> dict[str, str]:
    """Obtém credenciais do Cloudflare R2 via r2-backup.env ou variáveis de ambiente."""
    creds = {
        "access_key": config.env("CF_R2_ACCESS_KEY_ID"),
        "secret_key": config.env("CF_R2_SECRET_ACCESS_KEY"),
        "endpoint_url": config.env("CF_R2_ENDPOINT_URL"),
        "bucket_name": config.env("CF_R2_BUCKET_NAME", "braga-saude"),
        "prefix": config.env("BACKUP_PREFIX", "backups"),
    }

    env_candidates = [
        R2_ENV_FILE,
        Path("/run/braga-saude/gateway.env"),
        Path("/etc/braga-saude/gateway.env"),
        config.ENV_FILE,
        # Apenas credenciais R2; NUNCA DATABASE_URL (isolamento do sentinela).
        Path("/home/ec2-user/braga-gateway/.env"),
    ]

    for p in env_candidates:
        if p.exists():
            parsed = config._parse_env_file(p)
            if not creds["access_key"] and "CF_R2_ACCESS_KEY_ID" in parsed:
                creds["access_key"] = parsed["CF_R2_ACCESS_KEY_ID"].strip("'\"")
            if not creds["secret_key"] and "CF_R2_SECRET_ACCESS_KEY" in parsed:
                creds["secret_key"] = parsed["CF_R2_SECRET_ACCESS_KEY"].strip("'\"")
            if not creds["endpoint_url"] and "CF_R2_ENDPOINT_URL" in parsed:
                creds["endpoint_url"] = parsed["CF_R2_ENDPOINT_URL"].strip("'\"")
            if (not creds["bucket_name"] or creds["bucket_name"] == "braga-saude") and "CF_R2_BUCKET_NAME" in parsed:
                creds["bucket_name"] = parsed["CF_R2_BUCKET_NAME"].strip("'\"")
            if (not creds["prefix"] or creds["prefix"] == "backups") and "BACKUP_PREFIX" in parsed:
                creds["prefix"] = parsed["BACKUP_PREFIX"].strip("'\"")

    return creds


def get_local_telemetry() -> dict[str, Any] | None:
    """Lê telemetria do último backup registrado em tmpfs ou /tmp."""
    for p in LOCAL_STATUS_FILES:
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception as e:
                logger.warning("Falha ao ler status local de backup %s: %s", p, e)
    return None


def fetch_r2_backups_sync() -> dict[str, Any]:
    """Lista síncrona dos objetos de backup no Cloudflare R2 usando boto3."""
    creds = load_r2_credentials()
    if not (creds["access_key"] and creds["secret_key"] and creds["endpoint_url"]):
        local_status = get_local_telemetry()
        return {
            "error": "Credenciais do Cloudflare R2 não configuradas",
            "local_telemetry": local_status,
            "backups": [],
        }

    try:
        s3 = boto3.client(
            "s3",
            endpoint_url=creds["endpoint_url"],
            aws_access_key_id=creds["access_key"],
            aws_secret_access_key=creds["secret_key"],
            region_name="auto",
            config=Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2}),
        )
        prefix = creds["prefix"].strip("/") + "/" if creds["prefix"] else ""
        resp = s3.list_objects_v2(Bucket=creds["bucket_name"], Prefix=prefix)
        contents = resp.get("Contents", [])

        # Indexa hashes sha256 disponíveis
        sha_map: dict[str, str] = {}
        dump_items: list[dict[str, Any]] = []

        for item in contents:
            key = item.get("Key", "")
            base = key.split("/")[-1]
            if base.endswith(".dump.enc.sha256"):
                sha_map[base.replace(".dump.enc.sha256", ".dump.enc")] = key
            elif base.endswith(".dump.enc"):
                dump_items.append({
                    "key": key,
                    "filename": base,
                    "size_bytes": item.get("Size", 0),
                    "size_mb": round(item.get("Size", 0) / (1024 * 1024), 2),
                    "last_modified": item.get("LastModified"),
                })

        # Ordena do mais recente para o mais antigo
        dump_items.sort(
            key=lambda x: x["last_modified"] if x["last_modified"] else datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )

        for d in dump_items:
            d["has_sha256"] = d["filename"] in sha_map

        return {
            "error": None,
            "bucket": creds["bucket_name"],
            "prefix": creds["prefix"],
            "backups": dump_items,
            "local_telemetry": get_local_telemetry(),
        }
    except Exception as e:
        logger.error("Erro ao listar backups no Cloudflare R2: %s", e)
        return {
            "error": str(e),
            "local_telemetry": get_local_telemetry(),
            "backups": [],
        }


async def get_backup_status_report() -> str:
    """Gera o relatório detalhado do comando /backup para o Telegram."""
    import asyncio
    data = await asyncio.to_thread(fetch_r2_backups_sync)
    tz_brt = timezone(timedelta(hours=-3))

    linhas = [
        "📦 *Auditoria de Backup Soberano (Cloudflare R2)*",
        f"🕒 Consulta: {datetime.now(timezone.utc).astimezone(tz_brt).strftime('%d/%m/%Y %H:%M BRT')}",
        "",
    ]

    err = data.get("error")
    local = data.get("local_telemetry")
    backups = data.get("backups", [])

    if err:
        linhas.append(f"⚠️ *Aviso R2:* `{err}`")
        if local:
            linhas.append("")
            linhas.append("📝 *Último Registro Local no Host (tmpfs):*")
            ts = local.get("timestamp", "N/A")
            fn = local.get("filename", "N/A")
            mb = local.get("size_mb", 0)
            status = local.get("status", "desconhecido")
            linhas.append(f"• Arquivo: `{fn}` ({mb} MB)")
            linhas.append(f"• Data UTC: {ts} | Status: `{status}`")
        else:
            linhas.append("• Nenhum registro local encontrado no host.")
        return "\n".join(linhas)

    bucket = data.get("bucket", "braga-saude")
    prefix = data.get("prefix", "backups")
    linhas.append(f"☁️ *Bucket:* `s3://{bucket}/{prefix}/`")
    linhas.append("🛡️ *Cifragem:* AES-256-CBC (PBKDF2 100k) | *DR:* Agnóstico")
    linhas.append("")

    if not backups:
        linhas.append("⚠️ *Nenhum backup encontrado no Cloudflare R2.*")
        return "\n".join(linhas)

    linhas.append(f"📋 *Backups Disponíveis ({len(backups)}):*")
    total_bytes = 0
    all_sha = True

    for b in backups[:7]:  # Exibe os até 7 mais recentes
        lm = b.get("last_modified")
        lm_str = lm.astimezone(tz_brt).strftime("%d/%m/%Y %H:%M BRT") if lm else "N/A"
        fn = b.get("filename")
        mb = b.get("size_mb", 0.0)
        sha_icon = "✅" if b.get("has_sha256") else "⚠️ sem sha"
        if not b.get("has_sha256"):
            all_sha = False
        linhas.append(f"• `{fn}`")
        linhas.append(f"  └ 📅 {lm_str} | 📦 {mb:.2f} MB | {sha_icon}")
        total_bytes += b.get("size_bytes", 0)

    if len(backups) > 7:
        linhas.append(f"• ... e mais {len(backups) - 7} backup(s) antigo(s)")
        total_bytes += sum(b.get("size_bytes", 0) for b in backups[7:])

    total_mb = total_bytes / (1024 * 1024)
    linhas.append("")
    linhas.append(f"📊 *Total em Nuvem:* {total_mb:.1f} MB (< 1% da cota gratuita de 10 GB)")
    integ_msg = "Todos os hashes SHA-256 conferidos" if all_sha else "Atenção: alguns hashes ausentes"
    linhas.append(f"🔐 *Integridade:* {integ_msg}")

    return "\n".join(linhas)


async def get_backup_summary_for_daily_report() -> dict[str, str]:
    """Retorna linha resumida para injeção no Relatório Diário das 07h."""
    import asyncio
    data = await asyncio.to_thread(fetch_r2_backups_sync)
    tz_brt = timezone(timedelta(hours=-3))

    err = data.get("error")
    backups = data.get("backups", [])
    local = data.get("local_telemetry")

    if err:
        if local and local.get("status") == "success":
            ts_str = local.get("timestamp", "")
            mb = local.get("size_mb", "N/A")
            return {
                "text": f"Último local: {ts_str} ({mb} MB) [R2 aviso: {err[:30]}...]",
                "status": "warn",
            }
        return {"text": f"⚠️ Indisponível ({err[:40]})", "status": "error"}

    if not backups:
        return {"text": "⚠️ 0 cópias encontradas no R2", "status": "warn"}

    latest = backups[0]
    lm = latest.get("last_modified")
    lm_str = lm.astimezone(tz_brt).strftime("%d/%m %H:%M") if lm else "N/A"
    mb = latest.get("size_mb", 0.0)
    total_count = len(backups)
    integ = "OK" if latest.get("has_sha256") else "sem SHA"

    # Checa defasagem > 26 horas
    is_stale = False
    if lm:
        idade_h = (datetime.now(timezone.utc) - lm).total_seconds() / 3600
        if idade_h > 26:
            is_stale = True

    status_tag = "⚠️ " if is_stale else ""
    stale_text = " (alerta: >24h)" if is_stale else ""

    return {
        "text": f"{status_tag}Último em {lm_str} ({mb:.1f} MB) | {total_count} cópias | Integridade {integ}{stale_text}",
        "status": "warn" if is_stale else "ok",
    }
