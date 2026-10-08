"""Testes unitários do relatório diário e sob demanda."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from sentinel import daily_report


class TestDailyReport(unittest.TestCase):
    def test_legacy_build_summary(self):
        day_stats = {
            "vol_android": 10,
            "vol_pwa": 5,
            "vol_portal": 2,
            "vol_meta": 1,
            "scan_blocked": 0,
            "p95_ms": 12,
            "n_5xx": 0,
            "n_4xx": 1,
            "blocked": 0,
            "health_line": "RDS ok",
        }
        res = daily_report.build_summary(day_stats)
        self.assertIn("Android: 10 req", res)
        self.assertIn("PWA: 5 req", res)
        self.assertIn("p95 global: 12 ms", res)

    def test_get_disk_usage(self):
        usage = daily_report.get_disk_usage(".")
        self.assertIn("pct", usage)
        self.assertIn("text", usage)
        self.assertTrue(usage["pct"] >= 0)

    def test_get_mem_usage_fallback(self):
        usage = daily_report.get_mem_usage()
        self.assertIn("pct", usage)
        self.assertIn("text", usage)

    def test_get_uptime_text_fallback(self):
        text = daily_report.get_uptime_text()
        self.assertIsInstance(text, str)

    def test_generate_daily_report(self):
        with patch("sentinel.daily_report.check_gateway_health", new_callable=AsyncMock) as mock_gw, \
             patch("sentinel.daily_report.check_database_status", new_callable=AsyncMock) as mock_db:
            mock_gw.return_value = {"ok": True, "status": 200, "lat_ms": 3.2, "text": "✅ HTTP 200 (3.2 ms)"}
            mock_db.return_value = {"ok": True, "blocked": 0, "text": "✅ Conectado (0 bloqueios)"}

            report = asyncio.run(daily_report.generate_daily_report(title="📊 Teste"))
            self.assertIn("📊 Teste", report)
            self.assertIn("Gateway Local (8080): ✅ HTTP 200 (3.2 ms)", report)
            self.assertIn("Banco RDS: ✅ Conectado (0 bloqueios)", report)
            self.assertIn("Recursos da Instância", report)


if __name__ == "__main__":
    unittest.main()
