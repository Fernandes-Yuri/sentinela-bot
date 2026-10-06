"""Cerimônia de cadastro do TOTP — rode UMA vez no servidor via SSM.

Gera o segredo, grava no .env (600) e imprime a chave manual UMA vez para
cadastrar no app autenticador. A saída fica no histórico do SSM (visível só
ao root da conta) — se isso um dia incomodar, rode `/revoke`-like: apague a
linha e cadastre de novo.
"""
from __future__ import annotations

import pyotp

from . import config


def main() -> None:
    secret = pyotp.random_base32()
    lines = []
    try:
        lines = config.ENV_FILE.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        pass
    lines = [ln for ln in lines if not ln.startswith("SENTINEL_TOTP_SECRET=")]
    lines.append(f"SENTINEL_TOTP_SECRET={secret}")
    config.SENTINEL_DIR.mkdir(parents=True, exist_ok=True)
    config.ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        import os as _os
        _os.chmod(config.ENV_FILE, 0o600)
    except OSError:
        pass
    print("CADASTRE NO APP AUTENTICADOR (chave manual, conta: Sentinela Braga):")
    print(secret)
    print("Valide com: python3 -c \"import pyotp; print(pyotp.TOTP('<chave>').now())\"")


if __name__ == "__main__":
    main()
