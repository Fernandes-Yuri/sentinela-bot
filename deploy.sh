#!/bin/bash
# Deploy do braga-sentinel — executado SOMENTE pelo pipeline (via SSM).
# Padrão herdado do gateway-api: venv, dependencias, migrations, restart, valida.
set -e
APP_DIR="/home/ec2-user/braga-sentinel"
cd "$APP_DIR"

echo "[1/4] venv + dependencias"
# DT-015: venv no MESMO runtime do lock (CPython 3.12). O `python3` default
# da EC2 e 3.9 (pip 21.3.1, nao enxerga wheels recentes); se o venv existente
# nao for 3.12, recria do zero.
PY_ALVO="python3.12"
VERSAO_VENV=""
if [ -x "./venv/bin/python" ]; then
    VERSAO_VENV=$(./venv/bin/python -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")' 2>/dev/null || echo "")
fi
if [ "$VERSAO_VENV" != "3.12" ]; then
    echo "venv era '$VERSAO_VENV' — recriando com $PY_ALVO"
    rm -rf venv
    $PY_ALVO -m venv venv
fi
./venv/bin/python -m pip install --upgrade pip -q
# DT-015: lock com hashes e a unica fonte de versoes em producao; o mesmo
# que o CI instala. --require-hashes recusa pacote fora do lock.
if [ -f "requirements.lock" ]; then
    ./venv/bin/pip install --require-hashes -r requirements.lock -q
else
    echo "AVISO: requirements.lock ausente — instalando sem lock (nao reproduzivel)."
    ./venv/bin/pip install -q -r requirements.txt
fi

echo "[2/4] verificando tabelas (DDL vive na migration 039 do gateway)"
RUNTIME_ENV=/run/braga-saude/gateway.env
[ -r "$RUNTIME_ENV" ] || { echo "ambiente runtime do gateway ausente"; exit 1; }
# O bundle e normalizado com quoting POSIX antes de chegar a /run. Carrega-lo
# pelo shell remove as aspas sem expor o valor nos logs.
set -a
# shellcheck disable=SC1090
source "$RUNTIME_ENV"
set +a
DBURL="${DATABASE_URL:-}"
[ -n "$DBURL" ] || { echo "sem DATABASE_URL no ambiente runtime do gateway"; exit 1; }
export PGURL="$DBURL"
./venv/bin/python - <<'PYEOF'
import asyncio, asyncpg, os
class _Rollback(Exception):
    pass
async def main():
    c = await asyncpg.connect(os.environ["PGURL"])
    try:
        want = {"sentinel_events", "sentinel_ip_state",
                "sentinel_daily_summary", "sentinel_actions"}
        have = {r[0] for r in await c.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename LIKE 'sentinel_%'")}
        missing = want - have
        if missing:
            raise SystemExit(f"tabelas ausentes (migration 039 do gateway pendente?): {sorted(missing)}")
        # prova de DML com ROLLBACK: escreve e desfaz, sem efeito
        async with c.transaction():
            await c.execute("INSERT INTO sentinel_actions (tipo, alvo, motivo, nivel) "
                            "VALUES ('_probe','-','deploy check','toque')")
            raise _Rollback()
    except _Rollback:
        pass
    print("tabelas ok + DML ok (probe com rollback)")
asyncio.run(main())
PYEOF

echo "[3/4] reiniciando braga-sentinel"
sudo cp braga-sentinel.service /etc/systemd/system/braga-sentinel.service
sudo systemctl daemon-reload
sudo systemctl enable braga-sentinel.service
sudo systemctl restart braga-sentinel.service
sleep 5
systemctl is-active braga-sentinel.service

echo "DEPLOY SENTINELA CONCLUIDO"
