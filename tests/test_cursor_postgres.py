"""Prova contra Postgres de verdade (DT-011) — pula sem TEST_POSTGRES_URL.

CI sobe um postgres:16 (ver .github/workflows/ci.yml, env TEST_POSTGRES_URL).
Local sobe um pgserver e exporta a URL. Aqui não há mock: é o SQL real do
análise — cursor composto (occurred_at, id) e outbox em sentinel_actions.
"""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import asyncpg

from sentinel import analyzer, config, store

URL = os.environ.get("TEST_POSTGRES_URL", "")

# Mesma forma da migration 039 do gateway (mig 039_sentinel_tables.sql),
# que é quem cria a tabela de verdade — aqui só para o banco descartável
# do teste.
_DDL_EVENTOS = """
CREATE TABLE security_request_events (
  id BIGSERIAL PRIMARY KEY,
  occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  ip TEXT, route TEXT, method TEXT, status INT,
  duration_ms INT, signal TEXT, source TEXT
)
"""

_DDL_ACTIONS = """
CREATE TABLE sentinel_actions (
  id BIGSERIAL PRIMARY KEY,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  tipo TEXT NOT NULL,
  alvo TEXT NOT NULL DEFAULT '-',
  motivo TEXT NOT NULL DEFAULT '',
  nivel TEXT NOT NULL CHECK (nivel IN ('toque','totp','totp_duplo')),
  status TEXT NOT NULL DEFAULT 'proposta'
    CHECK (status IN ('proposta','aguardando_totp','aprovada','negada',
                      'expirada','executada','falhou')),
  nonce TEXT UNIQUE,
  expires_at TIMESTAMPTZ,
  decided_at TIMESTAMPTZ,
  resultado TEXT NOT NULL DEFAULT ''
)
"""


@unittest.skipUnless(URL, "sem TEST_POSTGRES_URL (CI/local com Postgres)")
class TestCursorReal(unittest.TestCase):
    def setUp(self):
        analyzer.limpa_checkpoint()
        analyzer._alert_history.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p1 = patch.object(config, "STATE_DIR", Path(self._tmp.name))
        p1.start()
        self.addCleanup(p1.stop)
        p2 = patch("sentinel.config.database_url", return_value=URL)
        p2.start()
        self.addCleanup(p2.stop)
        asyncio.run(self._cria_banco())

    async def _cria_banco(self):
        conn = await asyncpg.connect(URL)
        try:
            await conn.execute("DROP TABLE IF EXISTS security_request_events, sentinel_actions")
            await conn.execute(_DDL_EVENTOS)
            await conn.execute(_DDL_ACTIONS)
        finally:
            await conn.close()

    async def _insere_empate(self, n: int):
        """n eventos com o MESMO occurred_at — o cenário que perdia eventos."""
        conn = await asyncpg.connect(URL)
        try:
            await conn.execute(
                """
                INSERT INTO security_request_events
                  (occurred_at, ip, route, method, status, duration_ms, signal, source)
                SELECT NOW() - interval '1 minute', '203.0.113.9',
                       '/api/v1/consulta', 'GET', 200, 5, 'normal', 'gateway'
                FROM generate_series(1, $1)
                """,
                n,
            )
        finally:
            await conn.close()

    def test_600_empatados_sem_perda_e_sem_duplicacao(self):
        """Checklist DT-011: +500 eventos com o mesmo timestamp."""
        asyncio.run(self._insere_empate(600))

        lote = asyncio.run(analyzer.check_recent_events())
        ids = [e["id"] for e in lote["eventos"]]
        self.assertEqual(len(ids), 600, "perdeu eventos do empate")
        self.assertEqual(sorted(ids), list(range(1, 601)), "duplicou")
        ts, id_ = lote["cursor"]
        self.assertEqual(id_, 600)

        # checkpoint no meio do empate: a próxima rodada pega o resto,
        # nem mais (não reprocessa) nem menos (não descarta)
        analyzer.grava_checkpoint(ts, 500)
        resto = asyncio.run(analyzer.check_recent_events())
        self.assertEqual([e["id"] for e in resto["eventos"]],
                         list(range(501, 601)), "cortou o meio do empate")

        # do fim do empate em diante: nada novo (sem reprocessar)
        analyzer.grava_checkpoint(ts, 600)
        vazio = asyncio.run(analyzer.check_recent_events())
        self.assertEqual(vazio["eventos"], [], "reprocessou após o checkpoint")

    def test_outbox_grava_confirma_e_nao_duplica(self):
        """Checklist DT-011: retry sem duplicar o alerta confirmado."""
        payload = {"tipo": "ban_ip", "alvo": "198.51.100.1",
                   "motivo": "sqli", "contexto": ["IP: 198.51.100.1"]}
        prop = asyncio.run(store.propose("ban_ip", "toque", "198.51.100.1",
                                         "sqli", 900, pendente=payload))
        # gravado => na fila de entrega
        fila = asyncio.run(store.pendentes_de_entrega())
        self.assertEqual(len(fila), 1)
        self.assertTrue(fila[0]["resultado"].startswith("pendente:"))
        self.assertEqual(json.loads(fila[0]["resultado"].split(":", 1)[1]),
                         payload, "payload do alerta não sobreviveu intacto")

        # confirmado => sai da fila para sempre (o retry não duplica)
        asyncio.run(store.marcar_entregue(prop["nonce"]))
        self.assertEqual(asyncio.run(store.pendentes_de_entrega()), [])

        # proposta antiga sem marcador (pré-DT-011) também não é reenviada
        # às cegas: só o que tem 'pendente:' volta
        asyncio.run(store.propose("ban_ip", "toque", "198.51.100.2", "scan", 900))
        self.assertEqual(asyncio.run(store.pendentes_de_entrega()), [])

        # expirada sai da fila: o botão já não vale nada
        asyncio.run(store.propose("ban_ip", "toque", "198.51.100.3", "scan",
                                  -10, pendente=payload))
        self.assertEqual(asyncio.run(store.pendentes_de_entrega()), [])


if __name__ == "__main__":
    unittest.main()
