"""Ações no host/rede — escopo mínimo, tudo auditado em sentinel_actions.

Todas as chamadas bloqueantes (urlopen, subprocess.run, boto3) rodam em
asyncio.to_thread com timeout explícito: o watchdog do sentinela continua
vivo enquanto uma ação é executada.

Pré-requisitos de deploy (fora do código, com aceite do fundador):
- sudoers: `ec2-user NOPASSWD: /bin/systemctl restart braga-gateway`
  (e nada mais) — sem isso o restart falha em negação, nunca em escalada.
- IAM no profile da instância, escopo fechado:
  `ec2:RevokeSecurityGroupIngress` só em sg-0d05f11a4220a4224,
  `ec2:AuthorizeSecurityGroupIngress` só em sg-0d05f11a4220a4224,
  `ec2:StopInstances` só em i-04728dd8094ed0e78, mais `ec2:Describe*`.
"""
from __future__ import annotations

import asyncio
import subprocess
import urllib.request

import boto3

from . import config

HEALTH_URL = "http://127.0.0.1:8080/health"
HEALTH_TIMEOUT_S = 5.0
RESTART_TIMEOUT_S = 60.0
RESTART_POLL_S = 5.0
RESTART_POLLS = 12
AWS_TIMEOUT_S = 15.0


def _health() -> bool:
    """Leitura sincrona; sempre invocada via asyncio.to_thread."""
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=HEALTH_TIMEOUT_S) as r:
            return r.status == 200
    except Exception:
        return False


async def health() -> bool:
    """Checagem de saude sem travar o event loop."""
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_health), timeout=HEALTH_TIMEOUT_S + 2.0
        )
    except Exception:
        return False


async def restart_gateway() -> str:
    before = await health()
    cmd = ["sudo", "-n", "systemctl", "restart", "braga-gateway"]
    try:
        p = await asyncio.wait_for(
            asyncio.to_thread(
                subprocess.run, cmd, capture_output=True, text=True,
                timeout=RESTART_TIMEOUT_S,
            ),
            timeout=RESTART_TIMEOUT_S + 5.0,
        )
    except Exception as e:
        # Zero-PHI: tipo da excecao basta; str(e) pode carregar output do host.
        return f"restart negado/falhou (tipo={type(e).__name__})"
    if p.returncode != 0:
        return f"restart negado/falhou (rc={p.returncode})"
    for _ in range(RESTART_POLLS):
        await asyncio.sleep(RESTART_POLL_S)
        if await health():
            return "reiniciado, /health 200 (antes: %s)" % ("ok" if before else "falho")
    return "reiniciado mas /health NÃO voltou em 60s — intervir manual"


def _ec2():
    return boto3.client("ec2", region_name=config.AWS_REGION)


async def _ec2_call(method: str, **kwargs) -> None:
    ec2 = await asyncio.wait_for(asyncio.to_thread(_ec2), timeout=AWS_TIMEOUT_S)
    await asyncio.wait_for(
        asyncio.to_thread(getattr(ec2, method), **kwargs), timeout=AWS_TIMEOUT_S
    )


async def isolate() -> str:
    """Revoga 443 público: cala entrada/saída, preserva forense e o próprio bot."""
    try:
        await _ec2_call(
            "revoke_security_group_ingress",
            GroupId=config.SG_ID,
            IpPermissions=[{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
                            "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
        )
        return "443 público revogado — EC2 isolada, bot segue vivo"
    except Exception as e:
        if "InvalidPermission.NotFound" in str(e):
            return "443 já estava revogado — EC2 já isolada"
        return f"falha ao isolar: {str(e)[:200]}"


async def reopen() -> str:
    try:
        await _ec2_call(
            "authorize_security_group_ingress",
            GroupId=config.SG_ID,
            IpPermissions=[{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
                            "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
        )
        return "443 público reaberto"
    except Exception as e:
        if "InvalidPermission.Duplicate" in str(e):
            return "443 já estava aberto"
        return f"falha ao reabrir: {str(e)[:200]}"


async def stop_instance() -> str:
    """AVISO: mata o próprio bot junto. Volta só pelo console AWS."""
    try:
        await _ec2_call("stop_instances", InstanceIds=[config.INSTANCE_ID])
        return "stop enviado — EC2 desligando, bot morre junto; religar no console"
    except Exception as e:
        return f"falha ao desligar: {str(e)[:200]}"
