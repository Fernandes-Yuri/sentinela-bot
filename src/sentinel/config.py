"""Config do sentinela — tudo por ambiente, zero default sensível."""
from __future__ import annotations

import os
from pathlib import Path

SENTINEL_DIR = Path(os.environ.get("SENTINEL_DIR", "/home/ec2-user/braga-sentinel"))
ENV_FILE = Path(os.environ.get("SENTINEL_ENV_FILE", SENTINEL_DIR / ".env"))
STATE_DIR = Path(os.environ.get("SENTINEL_STATE_DIR", SENTINEL_DIR / "state"))


def _parse_env_file(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return data


FILE_ENV = _parse_env_file(ENV_FILE)


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, FILE_ENV.get(name, default))


BOT_TOKEN = env("TELEGRAM_BOT_TOKEN")
OWNER_CHAT_ID = env("TELEGRAM_CHAT_ID")
TOTP_SECRET = env("SENTINEL_TOTP_SECRET")

# Escopo fechado da emergência: só a própria instância e o próprio SG.
INSTANCE_ID = "i-04728dd8094ed0e78"
AWS_REGION = "us-east-2"
SG_ID = "sg-0d05f11a4220a4224"

# Escopo de monitoramento de custos e créditos AWS
AWS_ACCOUNT_ID = env("AWS_ACCOUNT_ID", "397759110014")
AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID", "")
AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY", "")

BUTTON_TTL_S = 900       # botão de uso único expira em 15 min
TOTP_WINDOW_S = 120      # 120 s para responder com o código
TOTP_MAX_ERRORS = 5      # 5 erros seguidos travam aprovações
TOTP_LOCK_S = 900        # trava por 15 min


def database_url() -> str:
    """DATABASE_URL exclusiva do sentinela (SENTINEL_DATABASE_URL).

    Auditoria de isolamento: nao ha mais fallback para o .env do gateway.
    A variavel pode vir do ambiente ou do proprio .env do sentinela. Sem
    ela, retorna vazio e os consumidores falham fechado (analise/estoque)
    ou reportam indisponibilidade (status).
    """
    return env("SENTINEL_DATABASE_URL")
