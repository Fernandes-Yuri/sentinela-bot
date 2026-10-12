#!/usr/bin/env bash
# Regenera o lock de dependencias com hashes (DT-015).
#
# input : requirements.txt (runtime — INPUT humano)
# output: requirements.lock (GERADO — nao editar)
#
# Alvo fixado: CPython 3.11 x86_64-linux, o mesmo do CI (setup-python 3.11)
# e da EC2. mudar o alvo = regenerar aqui, nunca a mao.
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON_ALVO="3.11"
PLATAFORMA="x86_64-unknown-linux-gnu"

if ! command -v uv >/dev/null 2>&1; then
    echo "erro: 'uv' nao encontrado (instale: pip install uv)" >&2
    exit 1
fi

echo "==> requirements.txt -> requirements.lock (python $PYTHON_ALVO, $PLATAFORMA)"
uv pip compile requirements.txt \
    --python-version "$PYTHON_ALVO" \
    --python-platform "$PLATAFORMA" \
    --generate-hashes \
    --quiet \
    --output-file requirements.lock

pacotes=$(grep -cE '^[a-zA-Z0-9].*==' requirements.lock || true)
hashes=$(grep -c -- '--hash=sha256:' requirements.lock || true)
echo "ok: $pacotes pacotes fixados, $hashes hashes"
