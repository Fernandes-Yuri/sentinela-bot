#!/bin/bash
# Deploy do braga-sentinel — executado SOMENTE pelo pipeline (via SSM).
# Padrão herdado do gateway-api: venv, dependencias, migrations, restart, valida.
set -e
APP_DIR="/home/ec2-user/braga-sentinel"
cd "$APP_DIR"

echo "[1/4] venv + dependencias"
python3 -m venv venv 2>/dev/null || true
./venv/bin/pip install -q -r requirements.txt

echo "[2/4] migrations no RDS (tracking em sentinel_schema_migrations)"
DBURL="$(grep '^DATABASE_URL=' /home/ec2-user/braga-gateway/.env | cut -d= -f2-)"
[ -n "$DBURL" ] || { echo "sem DATABASE_URL no .env do gateway"; exit 1; }
export PGURL="$DBURL"
./venv/bin/python - <<'PYEOF'
import glob, os, subprocess
url = os.environ["PGURL"]
subprocess.run(["psql", url, "-v", "ON_ERROR_STOP=1", "-c",
    "CREATE TABLE IF NOT EXISTS sentinel_schema_migrations(version TEXT PRIMARY KEY)"],
    check=True)
done = {r[0] for r in __import__("subprocess").run(
    ["psql", url, "-tA", "-c", "SELECT version FROM sentinel_schema_migrations"],
    check=True, capture_output=True, text=True).stdout.split()}
for f in sorted(glob.glob("migrations/*.sql")):
    name = f.split("/")[-1]
    if name in done:
        print(f"pulando {name}")
        continue
    print(f"aplicando {name}")
    subprocess.run(["psql", url, "-v", "ON_ERROR_STOP=1", "-f", f], check=True)
    subprocess.run(["psql", url, "-c",
        f"INSERT INTO sentinel_schema_migrations VALUES ('{name}')"], check=True)
PYEOF

echo "[3/4] reiniciando braga-sentinel"
sudo systemctl restart braga-sentinel.service
sleep 3
systemctl is-active braga-sentinel.service

echo "DEPLOY SENTINELA CONCLUIDO"
