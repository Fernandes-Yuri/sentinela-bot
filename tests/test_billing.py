"""Testes unitários do módulo de billing e custos AWS."""
import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from sentinel import billing


class TestBilling(unittest.TestCase):
    def test_collect_aws_credits_com_promocao(self):
        mock_session = MagicMock()
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client

        mock_client.get_credits.return_value = {
            "credits": [
                {
                    "creditType": "Promotion",
                    "creditStatus": "ENABLED",
                    "initialAmount": {"currencyAmount": "100.00"},
                    "remainingAmount": {"currencyAmount": "55.75"},
                    "estimatedAmount": {"currencyAmount": "41.83"},
                    "endDate": datetime(2027, 9, 15, 0, 0, tzinfo=timezone.utc),
                    "description": "AWS Lambda Promo",
                }
            ]
        }

        res = billing.collect_aws_credits("397759110014", session=mock_session)
        self.assertTrue(res["has_credits"])
        self.assertEqual(res["initial"], 100.00)
        self.assertEqual(res["remaining"], 55.75)
        self.assertEqual(res["estimated"], 41.83)
        self.assertEqual(res["expiration"], "15/09/2027")
        self.assertIn("Lambda", res["description"])
        self.assertEqual(res["count"], 1)

    def test_collect_aws_credits_multiplos_bonus(self):
        mock_session = MagicMock()
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client

        mock_client.get_credits.return_value = {
            "credits": [
                {
                    "creditType": "Promotion",
                    "creditStatus": "ENABLED",
                    "initialAmount": {"currencyAmount": "100.00"},
                    "remainingAmount": {"currencyAmount": "55.75"},
                    "estimatedAmount": {"currencyAmount": "41.83"},
                    "endDate": datetime(2027, 9, 15, 0, 0, tzinfo=timezone.utc),
                    "description": "AWS Lambda Promo",
                },
                {
                    "creditType": "Promotion",
                    "creditStatus": "ENABLED",
                    "initialAmount": {"currencyAmount": "150.00"},
                    "remainingAmount": {"currencyAmount": "150.00"},
                    "estimatedAmount": {"currencyAmount": "150.00"},
                    "endDate": datetime(2027, 12, 31, 0, 0, tzinfo=timezone.utc),
                    "description": "AWS Bonus Credits",
                },
            ]
        }

        res = billing.collect_aws_credits("397759110014", session=mock_session)
        self.assertTrue(res["has_credits"])
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["initial"], 250.00)
        self.assertEqual(res["remaining"], 205.75)
        self.assertEqual(res["estimated"], 191.83)
        self.assertIn("15/09/2027", res["expiration"])
        self.assertIn("31/12/2027", res["expiration"])
        self.assertEqual(len(res["details"]), 2)

    def test_collect_aws_credits_sem_promocao(self):
        mock_session = MagicMock()
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client
        mock_client.get_credits.return_value = {"credits": []}

        res = billing.collect_aws_credits("397759110014", session=mock_session)
        self.assertFalse(res["has_credits"])
        self.assertEqual(res["estimated"], 0.0)
        self.assertEqual(res["expiration"], "N/A")

    def test_collect_daily_costs(self):
        mock_session = MagicMock()
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client

        mock_client.get_cost_and_usage.return_value = {
            "ResultsByTime": [
                {
                    "TimePeriod": {"Start": "2026-11-09", "End": "2026-11-10"},
                    "Total": {"UnblendedCost": {"Amount": "1.25"}},
                },
                {
                    "TimePeriod": {"Start": "2026-11-10", "End": "2026-11-11"},
                    "Total": {"UnblendedCost": {"Amount": "1.25"}},
                },
                {
                    "TimePeriod": {"Start": "2026-11-11", "End": "2026-11-12"},
                    "Total": {"UnblendedCost": {"Amount": "1.01"}},
                },
            ]
        }

        res = billing.collect_daily_costs(days=3, session=mock_session)
        self.assertTrue(res["has_costs"])
        self.assertEqual(res["yesterday_cost"], 1.01)
        self.assertEqual(res["avg_daily_cost"], 1.17)

    def test_collect_sync_cost_summary_success(self):
        with patch.object(billing, "collect_aws_credits") as mock_credits, \
             patch.object(billing, "collect_daily_costs") as mock_costs:
            mock_credits.return_value = {
                "has_credits": True,
                "initial": 100.0,
                "remaining": 55.75,
                "estimated": 40.0,
                "expiration": "15/09/2027",
            }
            mock_costs.return_value = {
                "has_costs": True,
                "yesterday_cost": 1.0,
                "avg_daily_cost": 2.0,
            }

            summary = billing.collect_sync_cost_summary("397759110014")
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["days_remaining"], 20)

    def test_collect_sync_cost_summary_client_error(self):
        with patch.object(billing, "collect_aws_credits") as mock_credits:
            mock_credits.side_effect = ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "Denied"}},
                "GetCredits",
            )
            summary = billing.collect_sync_cost_summary("397759110014")
            self.assertFalse(summary["ok"])
            self.assertIn("AccessDenied", summary["error"])

    def test_format_daily_report_section_ok(self):
        summary = {
            "ok": True,
            "credits": {
                "has_credits": True,
                "initial": 100.0,
                "estimated": 41.83,
                "expiration": "15/09/2027",
            },
            "costs": {
                "has_costs": True,
                "yesterday_cost": 1.01,
                "avg_daily_cost": 1.19,
            },
            "days_remaining": 35,
        }
        linhas = billing.format_daily_report_section(summary)
        texto = "\n".join(linhas)
        self.assertIn("💰 Custos e Saldo AWS:", texto)
        self.assertIn("Saldo de créditos: $41.83 restantes", texto)
        self.assertIn("Consumo ontem: $1.01", texto)
        self.assertIn("Estimativa de autonomia: ~35 dias restantes", texto)

    def test_format_daily_report_section_indisponivel(self):
        summary = {"ok": False, "error": "Credenciais ausentes"}
        linhas = billing.format_daily_report_section(summary)
        texto = "\n".join(linhas)
        self.assertIn("💰 Custos e Saldo AWS:", texto)
        self.assertIn("Dados indisponíveis", texto)

    def test_format_cost_report_async(self):
        with patch.object(billing, "get_aws_cost_summary") as mock_sum:
            mock_sum.return_value = {
                "ok": True,
                "credits": {
                    "has_credits": True,
                    "initial": 100.0,
                    "estimated": 41.83,
                    "expiration": "15/09/2027",
                },
                "costs": {
                    "has_costs": True,
                    "yesterday_cost": 1.01,
                    "avg_daily_cost": 1.19,
                },
                "days_remaining": 35,
            }
            res = asyncio.run(billing.format_cost_report())
            self.assertIn("💰 Custos e Saldo AWS — Sentinela Braga", res)
            self.assertIn("$41.83", res)
            self.assertIn("~35 dias", res)

    def test_format_cost_report_multi_credits(self):
        with patch.object(billing, "get_aws_cost_summary") as mock_sum:
            mock_sum.return_value = {
                "ok": True,
                "credits": {
                    "has_credits": True,
                    "count": 2,
                    "initial": 250.0,
                    "estimated": 191.83,
                    "expiration": "15/09/2027, 31/12/2027",
                    "details": [
                        {
                            "description": "AWS Lambda Promo",
                            "initial": 100.0,
                            "estimated": 41.83,
                            "expiration": "15/09/2027",
                        },
                        {
                            "description": "AWS Startup Bonus",
                            "initial": 150.0,
                            "estimated": 150.0,
                            "expiration": "31/12/2027",
                        },
                    ],
                },
                "costs": {
                    "has_costs": True,
                    "yesterday_cost": 1.01,
                    "avg_daily_cost": 1.19,
                },
                "days_remaining": 161,
            }
            res = asyncio.run(billing.format_cost_report())
            self.assertIn("em 2 bolsas", res)
            self.assertIn("$191.83 restantes", res)
            self.assertIn("AWS Lambda Promo", res)
            self.assertIn("AWS Startup Bonus", res)
            self.assertIn("~161 dias", res)


if __name__ == "__main__":
    unittest.main()
