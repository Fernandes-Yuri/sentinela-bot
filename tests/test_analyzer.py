"""Testes unitários do analisador em tempo real (DT-003 original + DT-011).

DT-011: cursor composto (ts,id), checkpoint persistido e checkpoint que só
avança depois de gravar todos os alertas.
"""
import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from sentinel import analyzer, config

# Recente o bastante para a janela de 5 min da 1ª rodada — o filtro de
# _ponto_inicial é honesto até nos testes.
_TS = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=30)


def _evento(id_: int, ts=_TS, ip="198.51.100.9", route="/api/v1/consulta"):
    return {
        "id": id_, "occurred_at": ts, "ip": ip, "route": route,
        "method": "GET", "status": 200, "duration_ms": 3,
        "signal": "normal", "source": "gateway",
    }


class _FakeConn:
    """Espelho da semântica do SQL: (ts, id) > cursor, ORDER BY ts,id, LIMIT.

    É o que deixa o teste de empate de timestamp unitário; a prova contra o
    Postgres de verdade está em test_cursor_postgres.py.
    """

    def __init__(self, eventos):
        self.eventos = sorted(eventos, key=lambda e: (e["occurred_at"], e["id"]))
        self.chamadas = []

    async def fetch(self, sql, ts, id_, limit):
        self.chamadas.append((ts, id_, limit))
        resto = [e for e in self.eventos if (e["occurred_at"], e["id"]) > (ts, id_)]
        return resto[:limit]

    async def close(self):
        pass


class _Base(unittest.TestCase):
    def setUp(self):
        analyzer._alert_history.clear()
        analyzer.limpa_checkpoint()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = patch.object(config, "STATE_DIR", Path(self._tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)


class TestShouldAlert(_Base):
    def test_cooldown_and_loopback(self):
        self.assertFalse(analyzer.should_alert("127.0.0.1", "scan"))
        self.assertFalse(analyzer.should_alert("localhost", "scan"))
        self.assertFalse(analyzer.should_alert("unknown", "scan"))

        self.assertTrue(analyzer.should_alert("203.0.113.1", "scan_sistema"))
        # Segundo alerta dentro do cooldown deve retornar False
        self.assertFalse(analyzer.should_alert("203.0.113.1", "scan_sistema"))
        # Alerta para outro motivo no mesmo IP é aceito
        self.assertTrue(analyzer.should_alert("203.0.113.1", "sqli"))


class TestCheckRecentEvents(_Base):
    def test_check_recent_events_with_signature(self):
        mock_events = [{
            "id": 1,
            "occurred_at": datetime.now(timezone.utc).replace(microsecond=0)
                           - timedelta(seconds=30),
            "ip": "198.51.100.2",
            "route": "/.env",
            "method": "GET",
            "status": 404,
            "duration_ms": 2,
            "signal": "not_found",
            "source": "gateway",
        }]

        fake = _FakeConn(mock_events)
        with patch("sentinel.config.database_url", return_value="postgresql://mock"), \
             patch("sentinel.analyzer.asyncpg.connect", new_callable=AsyncMock) as mock_conn:
            mock_conn.return_value = fake

            lote = asyncio.run(analyzer.check_recent_events())
            self.assertEqual(len(lote["eventos"]), 1)
            self.assertEqual(len(lote["findings"]), 1)
            self.assertEqual(lote["findings"][0]["alvo"], "198.51.100.2")
            self.assertEqual(lote["findings"][0]["tipo"], "ban_ip")
            self.assertIn("varredura", lote["findings"][0]["motivo"])
            # não avança checkpoint (isso é decisão de process_and_notify)
            self.assertIsNone(analyzer.carrega_checkpoint())

    def test_normal_route_without_ua_generates_no_findings(self):
        """Rotas normais sem UA não devem gerar alertas falso-positivos nem sugestão de banimento."""
        mock_events = [{
            "id": 1,
            "occurred_at": datetime.now(timezone.utc).replace(microsecond=0)
                           - timedelta(seconds=30),
            "ip": "2804:dec:507:9900:3f35:cf8:9e5:b7db",
            "route": "/api/catalog/grocery-ingredients",
            "method": "GET",
            "status": 200,
            "duration_ms": 15,
            "signal": "normal",
            "source": "gateway",
        }]

        fake = _FakeConn(mock_events)
        with patch("sentinel.config.database_url", return_value="postgresql://mock"), \
             patch("sentinel.analyzer.asyncpg.connect", new_callable=AsyncMock) as mock_conn:
            mock_conn.return_value = fake

            lote = asyncio.run(analyzer.check_recent_events())
            self.assertEqual(len(lote["eventos"]), 1)
            self.assertEqual(len(lote["findings"]), 0)

    def test_sem_banco_propaga_em_vez_de_vazio(self):
        """Sem DATABASE_URL não é 'rodada vazia saudável' (base do DT-013)."""
        with patch("sentinel.config.database_url", return_value=""):
            with self.assertRaises(RuntimeError):
                asyncio.run(analyzer.check_recent_events())


class TestCursorComposto(_Base):
    def test_empate_de_timestamp_nao_perde_eventos(self):
        """600 eventos no MESMO instante: o `>` puro perdia os 100 do fim."""
        eventos = [_evento(i) for i in range(1, 601)]
        fake = _FakeConn(eventos)

        with patch("sentinel.config.database_url", return_value="postgresql://mock"), \
             patch("sentinel.analyzer.asyncpg.connect", new_callable=AsyncMock) as mock_conn:
            mock_conn.return_value = fake
            lote = asyncio.run(analyzer.check_recent_events())

        self.assertEqual(len(lote["eventos"]), 600, "perdeu eventos do empate")
        ids = [e["id"] for e in lote["eventos"]]
        self.assertEqual(ids, list(range(1, 601)), "duplicou ou reordenou")
        ts, id_ = lote["cursor"]
        self.assertEqual((ts, id_), (_TS, 600))
        # duas páginas: 500 + 100 (a 2ª devolve < LIMIT e encerra)
        self.assertEqual([c[2] for c in fake.chamadas], [500, 500])

        # com o checkpoint em (ts, 600), a rodada seguinte não reprocessa nada
        analyzer.grava_checkpoint(ts, id_)
        fake2 = _FakeConn(eventos)
        with patch("sentinel.config.database_url", return_value="postgresql://mock"), \
             patch("sentinel.analyzer.asyncpg.connect", new_callable=AsyncMock) as mock_conn:
            mock_conn.return_value = fake2
            lote2 = asyncio.run(analyzer.check_recent_events())
        self.assertEqual(lote2["eventos"], [], "reprocessou a partir do checkpoint")
        self.assertIsNone(lote2["cursor"])

    def test_pagina_intermediaria_continua_do_ultimo_id(self):
        """Quando a 1ª página fecha no limite, a 2ª parte de (ts, id) exato."""
        eventos = [_evento(i) for i in range(1, 501)]
        fake = _FakeConn(eventos)
        with patch("sentinel.config.database_url", return_value="postgresql://mock"), \
             patch("sentinel.analyzer.asyncpg.connect", new_callable=AsyncMock) as mock_conn:
            mock_conn.return_value = fake
            lote = asyncio.run(analyzer.check_recent_events())
        self.assertEqual(len(lote["eventos"]), 500)
        # a 2ª chamada parte do último id lido, não do começo
        self.assertEqual(fake.chamadas[1][:2], (_TS, 500))


class TestCheckpoint(_Base):
    def test_avanca_depois_de_gravar_e_restart_retoma(self):
        """Checkpoint só depois da gravação; restart lê o mesmo ponto."""
        with patch("sentinel.analyzer.check_recent_events", new_callable=AsyncMock) as mock_check, \
             patch("sentinel.poller.suggest", new_callable=AsyncMock) as mock_suggest, \
             patch("sentinel.poller.reentregar_pendentes", new_callable=AsyncMock) as mock_re:
            mock_check.return_value = {
                "eventos": [_evento(7)], "findings": [], "cursor": (_TS, 7)}
            mock_suggest.return_value = True
            mock_re.return_value = {"lidos": 0, "entregues": 0}
            res = asyncio.run(analyzer.process_and_notify())

        self.assertEqual(res["status"], "ok")
        self.assertEqual(analyzer.carrega_checkpoint(), {"ts": _TS.isoformat(), "id": 7})

        # "restart": zera a memória (o arquivo fica) e ve da onde retoma
        analyzer._checkpoint = None
        self.assertEqual(analyzer.carrega_checkpoint(), {"ts": _TS.isoformat(), "id": 7})
        self.assertEqual(analyzer._ponto_inicial(5), (_TS, 7))

    def test_nao_avanca_se_algum_alerta_falhar_em_gravar(self):
        """Escrita falhou: checkpoint fica — a próxima rodada refaz o lote."""
        f_ok = {"nivel": "CRIT", "tipo": "ban_ip", "alvo": "198.51.100.1",
                "motivo": "sqli", "contexto": ["IP: 198.51.100.1"]}
        f_falha = {"nivel": "WARN", "tipo": "ban_ip", "alvo": "198.51.100.2",
                   "motivo": "path traversal", "contexto": ["IP: 198.51.100.2"]}

        def _analisa(**_kw):
            # a análise roda DENTRO de check_recent_events e popula o
            # cooldown antes de qualquer gravação — é o cenário real
            analyzer._alert_history[("198.51.100.1", "sqli")] = 1.0
            analyzer._alert_history[("198.51.100.2", "path traversal")] = 1.0
            return {"eventos": [_evento(1), _evento(2)],
                    "findings": [f_ok, f_falha], "cursor": (_TS, 2)}

        with patch("sentinel.analyzer.check_recent_events", new_callable=AsyncMock) as mock_check, \
             patch("sentinel.poller.suggest", new_callable=AsyncMock) as mock_suggest, \
             patch("sentinel.poller.reentregar_pendentes", new_callable=AsyncMock) as mock_re:
            mock_check.side_effect = _analisa
            mock_suggest.side_effect = [True, False]
            mock_re.return_value = {"lidos": 0, "entregues": 0}
            res = asyncio.run(analyzer.process_and_notify())

        self.assertEqual(res["status"], "parcial")
        self.assertEqual(res["falhas"], 1)
        self.assertIsNone(analyzer.carrega_checkpoint(),
                          "checkpoint avançou com alerta não gravado")
        # alerta gravado segue protegido (não duplica); o falho volta ao
        # cooldown para ser tentado de novo na próxima rodada
        self.assertIn(("198.51.100.1", "sqli"), analyzer._alert_history)
        self.assertNotIn(("198.51.100.2", "path traversal"), analyzer._alert_history)


class TestProcessAndNotify(_Base):
    def test_dispatches_suggestions(self):
        mock_findings = [{
            "nivel": "CRIT", "tipo": "ban_ip", "alvo": "198.51.100.5",
            "motivo": "padrão SQLi",
            "contexto": ["IP: 198.51.100.5", "Rota: /api/v1?id=1'--"],
        }]

        with patch("sentinel.analyzer.check_recent_events", new_callable=AsyncMock) as mock_check, \
             patch("sentinel.poller.suggest", new_callable=AsyncMock) as mock_suggest, \
             patch("sentinel.poller.reentregar_pendentes", new_callable=AsyncMock) as mock_re:
            mock_check.return_value = {
                "eventos": [], "findings": mock_findings, "cursor": None}
            mock_suggest.return_value = True
            mock_re.return_value = {"lidos": 0, "entregues": 0}

            res = asyncio.run(analyzer.process_and_notify())
            self.assertEqual(res["alertas"], 1)
            mock_suggest.assert_called_once_with(
                tipo="ban_ip", alvo="198.51.100.5", motivo="padrão SQLi",
                contexto=["IP: 198.51.100.5", "Rota: /api/v1?id=1'--"],
            )

    def test_analyzer_loop_registra_erro_em_excecao(self):
        with patch("sentinel.analyzer.process_and_notify", new_callable=AsyncMock) as mock_p, \
             patch("sentinel.analyzer.heartbeat.registra_erro") as mock_hb, \
             patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            mock_p.side_effect = [RuntimeError("falha no banco"), asyncio.CancelledError()]
            mock_sleep.return_value = None

            asyncio.run(analyzer.analyzer_loop(interval_s=1))

            mock_hb.assert_called_once_with("falha no banco")


if __name__ == "__main__":
    unittest.main()
