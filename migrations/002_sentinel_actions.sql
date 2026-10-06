-- 002 — auditoria das ações do sentinela (proposta, decisão, resultado).
-- Botão de uso único: nonce + expires_at; TOTP: tentativas no log.
CREATE TABLE IF NOT EXISTS sentinel_actions (
  id BIGSERIAL PRIMARY KEY,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  tipo TEXT NOT NULL,
  alvo TEXT NOT NULL DEFAULT '-',
  motivo TEXT NOT NULL DEFAULT '',
  nivel TEXT NOT NULL CHECK (nivel IN ('toque','totp','totp_duplo')),
  status TEXT NOT NULL DEFAULT 'proposta'
    CHECK (status IN ('proposta','aguardando_totp','aprovada','negada','expirada','executada','falhou')),
  nonce TEXT UNIQUE,
  expires_at TIMESTAMPTZ,
  decided_at TIMESTAMPTZ,
  resultado TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sentinel_actions_status ON sentinel_actions (status, expires_at);
