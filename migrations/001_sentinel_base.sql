-- 001 — base do sentinela (mesmo RDS do gateway, tabelas próprias).
-- Aplica pelo pipeline do braga-sentinel. TTL: purge diário, reter 90 dias.
CREATE TABLE IF NOT EXISTS sentinel_events (
  id BIGSERIAL PRIMARY KEY,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  nivel TEXT NOT NULL CHECK (nivel IN ('INFO','WARN','CRIT')),
  origem TEXT NOT NULL DEFAULT 'desconhecida',
  ip TEXT NOT NULL DEFAULT '-',
  rota TEXT NOT NULL DEFAULT '-',
  motivo TEXT NOT NULL DEFAULT '',
  detalhe TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sentinel_events_ts ON sentinel_events (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentinel_events_ip ON sentinel_events (ip, created_at DESC);

CREATE TABLE IF NOT EXISTS sentinel_ip_state (
  ip TEXT PRIMARY KEY,
  first_seen TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_seen TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  strikes INT NOT NULL DEFAULT 0,
  blocked_until TIMESTAMPTZ NULL,
  motivo TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sentinel_daily_summary (
  dia DATE PRIMARY KEY,
  stats JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
