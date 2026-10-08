"""Testes unitários do analisador em tempo real."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from sentinel import analyzer


class TestAnalyzer(unittest.TestCase):
    def setUp(self):
        analyzer._alert_history.clear()
        analyzer._last_processed_ts = None

    def test_should_alert_cooldown_and_loopback(self):
        self.assertFalse(analyzer.should_alert("127.0.0.1", "scan"))
        self.assertFalse(analyzer.should_alert("localhost", "scan"))
        self.assertFalse(analyzer.should_alert("unknown", "scan"))

        self.assertTrue(analyzer.should_alert("203.0.113.1", "scan_sistema"))
        # Segundo alerta dentro do cooldown deve retornar False
        self.assertFalse(analyzer.should_alert("203.0.113.1", "scan_sistema"))
        # Alerta para outro motivo no mesmo IP é aceito
        self.assertTrue(analyzer.should_alert("203.0.113.1", "sqli"))

    def test_check_recent_events_with_signature(self):
        mock_events = [
            {
                "id": 1,
                "occurred_at": "2026-10-08T00:00:00Z",
                "ip": "198.51.100.2",
                "route": "/.env",
                "method": "GET",
                "status": 404,
                "duration_ms": 2,
                "signal": "not_found",
                "source": "gateway",
            }
        ]

        with patch("sentinel.config.database_url", return_value="postgresql://mock"), \
             patch("asyncpg.connect", new_callable=AsyncMock) as mock_conn:
            mock_inst = AsyncMock()
            mock_inst.fetch.return_value = mock_events
            mock_inst.close = AsyncMock()
            mock_conn.return_value = mock_inst

            findings = asyncio.run(analyzer.check_recent_events())
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["alvo"], "198.51.100.2")
            self.assertEqual(findings[0]["tipo"], "ban_ip")
            self.assertIn("varredura", findings[0]["motivo"])

    def test_process_and_notify_dispatches_suggestions(self):
        mock_findings = [
            {
                "nivel": "CRIT",
                "tipo": "ban_ip",
                "alvo": "198.51.100.5",
                "motivo": "padrão SQLi",
                "contexto": ["IP: 198.51.100.5", "Rota: /api/v1?id=1'--"],
            }
        ]

        with patch("sentinel.analyzer.check_recent_events", new_callable=AsyncMock) as mock_check, \
             patch("sentinel.poller.suggest", new_callable=AsyncMock) as mock_suggest:
            mock_check.return_value = mock_findings

            count = asyncio.run(analyzer.process_and_notify())
            self.assertEqual(count, 1)
            mock_suggest.assert_called_once_with(
                tipo="ban_ip",
                alvo="198.51.100.5",
                motivo="padrão SQLi",
                contexto=["IP: 198.51.100.5", "Rota: /api/v1?id=1'--"],
            )


if __name__ == "__main__":
    unittest.main()
