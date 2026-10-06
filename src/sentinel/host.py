"""Ações no host/rede — escopo mínimo, tudo auditado em sentinel_actions.

Pré-requisitos de deploy (fora do código, com aceite do fundador):
- sudoers: `ec2-user NOPASSWD: /bin/systemctl restart braga-gateway`
  (e nada mais) — sem isso o restart falha em negação, nunca em escalada.
- IAM no profile da instância, escopo fechado:
  `ec2:RevokeSecurityGroupIngress` só em sg-0d05f11a4220a4224,
  `ec2:AuthorizeSecurityGroupIngress` só em sg-0d05f11a4220a4224,
  `ec2:StopInstances` só em i-04728dd8094ed0e78, mais `ec2:Describe*`.
"""
from __future__ import annotations

import subprocess
import urllib.request

import boto3

from . import config

HEALTH_URL = "http://127.0.0.1:8080/health"


def _health() -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def restart_gateway() -> str:
    before = _health()
    p = subprocess.run(
        ["sudo", "-n", "systemctl", "restart", "braga-gateway"],
        capture_output=True, text=True, timeout=60,
    )
    if p.returncode != 0:
        return f"restart negado/falhou (rc={p.returncode}): {p.stderr.strip()[:200]}"
    import time as _t
    for _ in range(12):
        _t.sleep(5)
        if _health():
            return "reiniciado, /health 200 (antes: %s)" % ("ok" if before else "falho")
    return "reiniciado mas /health NÃO voltou em 60s — intervir manual"


def _ec2():
    return boto3.client("ec2", region_name=config.AWS_REGION)


def isolate() -> str:
    """Revoga 443 público: cala entrada/saída, preserva forense e o próprio bot."""
    ec2 = _ec2()
    try:
        ec2.revoke_security_group_ingress(
            GroupId=config.SG_ID,
            IpPermissions=[{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
                             "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
        )
        return "443 público revogado — EC2 isolada, bot segue vivo"
    except Exception as e:
        if "InvalidPermission.NotFound" in str(e):
            return "443 já estava revogado — EC2 já isolada"
        return f"falha ao isolar: {str(e)[:200]}"


def reopen() -> str:
    ec2 = _ec2()
    try:
        ec2.authorize_security_group_ingress(
            GroupId=config.SG_ID,
            IpPermissions=[{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
                             "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
        )
        return "443 público reaberto"
    except Exception as e:
        if "InvalidPermission.Duplicate" in str(e):
            return "443 já estava aberto"
        return f"falha ao reabrir: {str(e)[:200]}"


def stop_instance() -> str:
    """AVISO: mata o próprio bot junto. Volta só pelo console AWS."""
    ec2 = _ec2()
    try:
        ec2.stop_instances(InstanceIds=[config.INSTANCE_ID])
        return "stop enviado — EC2 desligando, bot morre junto; religar no console"
    except Exception as e:
        return f"falha ao desligar: {str(e)[:200]}"
