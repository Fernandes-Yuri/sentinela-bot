"""Testes unitários do relatório diário e sob demanda."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from sentinel import daily_report


class TestDailyReport(unittest.TestCase):
    def test_check_database_status_sem_url_com_gateway_ready(self):
        with patch("sentinel.config.database_url", return_value=""):
            res = asyncio.run(daily_report.check_database_status(gateway_db_ready=True))
            self.assertTrue(res["ok"])
            self.assertIn("OK via gateway", res["text"])
            self.assertIn("SENTINEL_DATABASE_URL", res["text"])

    def test_check_database_status_sem_url_sem_gateway_ready(self):
        with patch("sentinel.config.database_url", return_value=""):
            res = asyncio.run(daily_report.check_database_status(gateway_db_ready=False))
            self.assertFalse(res["ok"])
            self.assertIn("SENTINEL_DATABASE_URL não configurada", res["text"])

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

    def test_collect_traffic_metrics_sem_db(self):
        with patch("sentinel.config.database_url", return_value=""):
            metrics = asyncio.run(daily_report.collect_traffic_metrics())
            self.assertFalse(metrics["has_data"])
            self.assertEqual(metrics["error"], "sem_db")

    def test_generate_daily_report_com_metricas(self):
        with patch("sentinel.daily_report.check_gateway_health", new_callable=AsyncMock) as mock_gw, \
             patch("sentinel.daily_report.check_ec2_instance_status", new_callable=AsyncMock) as mock_ws_ec2, \
             patch("sentinel.daily_report.check_webservice_health", new_callable=AsyncMock) as mock_ws, \
             patch("sentinel.daily_report.check_database_status", new_callable=AsyncMock) as mock_db, \
             patch("sentinel.daily_report.collect_traffic_metrics", new_callable=AsyncMock) as mock_traffic, \
             patch("sentinel.cost_model.format_daily_report_section") as mock_cost:
            mock_gw.return_value = {"ok": True, "status": 200, "lat_ms": 3.2, "text": "✅ HTTP 200 (3.2 ms)"}
            mock_ws_ec2.return_value = {
                "ok": True,
                "state": "running",
                "private_ip": "172.31.9.200",
                "uptime": "9 dias, 16 h, 31 min",
                "text": "✅ running · Uptime: 9 dias, 16 h, 31 min",
            }
            mock_ws.return_value = {"ok": True, "status": 200, "lat_ms": 8.4, "text": "✅ HTTP 200 (8.4 ms)"}
            mock_db.return_value = {"ok": True, "blocked": 0, "text": "✅ Conectado (0 bloqueios)"}
            mock_cost.return_value = [
                "💰 Custos estimados (catálogo de serviços):",
                "• Gasto estimado: US$ 1,29/dia · US$ 39,33/mês",
                "• Saldo não configurado — preencha [meta] em cost_catalog.toml",
                "• Catálogo atualizado há 0 dias",
            ]
            mock_traffic.return_value = {
                "has_data": True,
                "total": 1500,
                "n_2xx": 1490,
                "n_4xx": 10,
                "n_5xx": 0,
                "p95_ms": 5,
                "sources": {"gateway": 1495, "portal": 5},
                "top_routes": ["/api/app/latest (1400)"],
                "anomalies": ["not_found: 10"],
            }

            report = asyncio.run(daily_report.generate_daily_report(title="📊 Teste"))
            self.assertIn("📊 Teste", report)
            self.assertIn("Gateway Local (8080): ✅ HTTP 200 (3.2 ms)", report)
            self.assertIn("Webservice Admin (3000): ✅ HTTP 200 (8.4 ms)", report)
            self.assertIn("Banco RDS: ✅ Conectado (0 bloqueios)", report)
            self.assertIn("🖥️ Recursos das Instâncias:", report)
            self.assertIn("Webservice: ✅ running · Uptime: 9 dias, 16 h, 31 min", report)
            self.assertIn("Total: 1500 req | p95: 5 ms", report)
            self.assertIn("Status: 2xx: 1490 | 4xx: 10 | 5xx: 0", report)
            self.assertIn("gateway: 1495", report)
            self.assertIn("Top rotas: /api/app/latest (1400)", report)
            self.assertIn("Sinais fora do padrão: not_found: 10", report)
            self.assertIn("💰 Custos estimados (catálogo de serviços):", report)
            self.assertIn("Gasto estimado: US$ 1,29/dia", report)
            self.assertIn("Saldo não configurado", report)
            self.assertIn("Backup Soberano (Cloudflare R2):", report)
            mock_cost.assert_called_once()
            mock_ws.assert_awaited_once_with("http://172.31.9.200:3000/")

    def test_daily_report_nao_depende_mais_de_billing(self):
        self.assertFalse(hasattr(daily_report, "billing"))
        self.assertTrue(hasattr(daily_report, "cost_model"))


if __name__ == "__main__":
    unittest.main()
