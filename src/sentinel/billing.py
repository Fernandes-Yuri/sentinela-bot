"""Monitoramento de custos e saldo de creditos AWS para o Sentinela."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, NoCredentialsError

from . import config

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT_CONFIG = Config(
    connect_timeout=4,
    read_timeout=6,
    retries={"max_attempts": 2, "mode": "standard"},
)


def get_boto3_session() -> boto3.Session:
    """Cria session boto3 utilizando credenciais explicitas se existirem, ou IMDS/IAM role."""
    if config.AWS_ACCESS_KEY_ID and config.AWS_SECRET_ACCESS_KEY:
        return boto3.Session(
            aws_access_key_id=config.AWS_ACCESS_KEY_ID,
            aws_secret_access_key=config.AWS_SECRET_ACCESS_KEY,
            region_name="us-east-1",
        )
    return boto3.Session(region_name="us-east-1")


def collect_aws_credits(
    account_id: str,
    session: boto3.Session | None = None,
) -> dict:
    """Consulta creditos promocionais ativos na conta AWS via Billing API."""
    sess = session or get_boto3_session()
    client = sess.client("billing", region_name="us-east-1", config=_DEFAULT_TIMEOUT_CONFIG)
    start_epoch = int((datetime.now(timezone.utc) - timedelta(days=180)).timestamp())

    resp = client.get_credits(accountId=account_id, startDate=start_epoch)
    credits = resp.get("credits", [])
    promo = next(
        (c for c in credits if c.get("creditStatus") == "ENABLED" or c.get("creditType") == "Promotion"),
        None,
    )

    if not promo:
        return {
            "has_credits": False,
            "initial": 0.0,
            "remaining": 0.0,
            "estimated": 0.0,
            "expiration": "N/A",
            "description": "Nenhum credito ativo encontrado",
        }

    initial = float(promo.get("initialAmount", {}).get("currencyAmount", 0.0))
    remaining = float(promo.get("remainingAmount", {}).get("currencyAmount", 0.0))
    estimated = (
        float(promo["estimatedAmount"]["currencyAmount"])
        if "estimatedAmount" in promo
        else remaining
    )

    end_date = promo.get("endDate")
    if hasattr(end_date, "strftime"):
        exp_str = end_date.strftime("%d/%m/%Y")
    elif end_date:
        exp_str = str(end_date)[:10]
    else:
        exp_str = "Indeterminada"

    return {
        "has_credits": True,
        "initial": initial,
        "remaining": remaining,
        "estimated": estimated,
        "expiration": exp_str,
        "description": promo.get("description", "Credito Promocional AWS"),
    }


def collect_daily_costs(
    days: int = 4,
    session: boto3.Session | None = None,
) -> dict:
    """Consulta historico diario de consumo real (Usage) no Cost Explorer."""
    sess = session or get_boto3_session()
    client = sess.client("ce", region_name="us-east-1", config=_DEFAULT_TIMEOUT_CONFIG)
    hoje = datetime.now(timezone.utc).date()
    inicio = hoje - timedelta(days=days)

    resp = client.get_cost_and_usage(
        TimePeriod={"Start": inicio.isoformat(), "End": hoje.isoformat()},
        Granularity="DAILY",
        Metrics=["UnblendedCost"],
        Filter={"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Usage"]}},
    )

    records: list[tuple[str, float]] = []
    for item in resp.get("ResultsByTime", []):
        data_str = item.get("TimePeriod", {}).get("Start", "")
        amount = float(item.get("Total", {}).get("UnblendedCost", {}).get("Amount", 0.0))
        records.append((data_str, round(amount, 2)))

    yesterday_cost = records[-1][1] if records else 0.0
    avg_cost = sum(r[1] for r in records) / len(records) if records else 0.0

    return {
        "has_costs": bool(records),
        "records": records,
        "yesterday_cost": yesterday_cost,
        "avg_daily_cost": round(avg_cost, 2),
    }


def collect_sync_cost_summary(account_id: str | None = None) -> dict:
    """Coleta sincrona consolidada de creditos e custos."""
    target_account = account_id or config.AWS_ACCOUNT_ID
    sess = get_boto3_session()

    try:
        credits_info = collect_aws_credits(target_account, session=sess)
        costs_info = collect_daily_costs(days=4, session=sess)

        estimated_credits = credits_info.get("estimated", 0.0)
        avg_cost = costs_info.get("avg_daily_cost", 0.0)
        days_remaining = (
            int(estimated_credits / avg_cost) if avg_cost > 0.0 else 0
        )

        return {
            "ok": True,
            "credits": credits_info,
            "costs": costs_info,
            "days_remaining": days_remaining,
        }
    except (ClientError, NoCredentialsError) as e:
        logger.warning("Falha ao consultar billing/custos AWS: %s", e)
        return {"ok": False, "error": str(e)}
    except Exception as e:
        logger.exception("Erro inesperado ao consultar billing AWS: %s", e)
        return {"ok": False, "error": type(e).__name__}


async def get_aws_cost_summary(account_id: str | None = None) -> dict:
    """Executa a coleta em threadpool para nao travar o event loop do asyncio."""
    return await asyncio.to_thread(collect_sync_cost_summary, account_id)


def format_daily_report_section(summary: dict) -> list[str]:
    """Linhas formatadas para injecao no relatorio diario."""
    if not summary.get("ok"):
        err = summary.get("error", "Indisponivel")
        return [
            "💰 Custos e Saldo AWS:",
            f"• Dados indisponíveis ({err[:60]})",
        ]

    cr = summary.get("credits", {})
    co = summary.get("costs", {})
    dias = summary.get("days_remaining", 0)

    linhas = ["💰 Custos e Saldo AWS:"]
    if cr.get("has_credits"):
        linhas.append(
            f"• Saldo de créditos: ${cr['estimated']:.2f} restantes (de ${cr['initial']:.2f} | expira {cr['expiration']})"
        )
    else:
        linhas.append("• Sem créditos promocionais ativos")

    if co.get("has_costs"):
        linhas.append(
            f"• Consumo ontem: ${co['yesterday_cost']:.2f} | Média diária: ${co['avg_daily_cost']:.2f}/dia"
        )
        if cr.get("has_credits") and dias > 0:
            linhas.append(f"• Estimativa de autonomia: ~{dias} dias restantes de créditos")
    else:
        linhas.append("• Sem dados de consumo recente")

    return linhas


async def format_cost_report(account_id: str | None = None) -> str:
    """Gera o texto completo da resposta para o comando /saldo."""
    summary = await get_aws_cost_summary(account_id)
    tz_brt = timezone(timedelta(hours=-3))
    agora_brt = datetime.now(timezone.utc).astimezone(tz_brt).strftime("%d/%m/%Y %H:%M BRT")

    linhas = [
        "💰 Custos e Saldo AWS — Sentinela Braga",
        f"🕒 {agora_brt}",
        "",
    ]

    linhas.extend(format_daily_report_section(summary)[1:])
    return "\n".join(linhas)
