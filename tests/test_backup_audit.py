"""Testes unitários para auditoria de Backup Soberano Cloudflare R2 e telemetria."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

from sentinel import backup_audit, config, poller


class TestBackupAudit(unittest.IsolatedAsyncioTestCase):

    def test_route_message_backup(self) -> None:
        """Valida que mensagens de comando /backup e variações são roteadas para backup_cmd."""
        msg = lambda t: {"chat": {"id": config.OWNER_CHAT_ID}, "text": t}
        self.assertEqual(poller.route_message(msg("/backup")), "backup_cmd")
        self.assertEqual(poller.route_message(msg("backup")), "backup_cmd")
        self.assertEqual(poller.route_message(msg("/backups")), "backup_cmd")
        self.assertEqual(poller.route_message(msg("backups")), "backup_cmd")
        self.assertEqual(poller.route_message(msg("  /BACKUP  ")), "backup_cmd")

    def test_load_r2_credentials_from_env(self) -> None:
        """Verifica se credenciais configuradas em ambiente são carregadas corretamente."""
        with patch.dict("os.environ", {
            "CF_R2_ACCESS_KEY_ID": "test_id",
            "CF_R2_SECRET_ACCESS_KEY": "test_secret",
            "CF_R2_ENDPOINT_URL": "https://test.r2.cloudflarestorage.com",
            "CF_R2_BUCKET_NAME": "test-bucket",
            "BACKUP_PREFIX": "backups",
        }):
            creds = backup_audit.load_r2_credentials()
            self.assertEqual(creds["access_key"], "test_id")
            self.assertEqual(creds["secret_key"], "test_secret")
            self.assertEqual(creds["endpoint_url"], "https://test.r2.cloudflarestorage.com")
            self.assertEqual(creds["bucket_name"], "test-bucket")
            self.assertEqual(creds["prefix"], "backups")

    def test_fetch_r2_backups_sync_missing_creds(self) -> None:
        """Quando não há credenciais, deve retornar erro sem explodir exceção."""
        with patch.object(backup_audit, "load_r2_credentials", return_value={
            "access_key": "", "secret_key": "", "endpoint_url": "", "bucket_name": "b", "prefix": "p"
        }):
            res = backup_audit.fetch_r2_backups_sync()
            self.assertIn("não configuradas", res["error"])
            self.assertEqual(res["backups"], [])

    @patch("sentinel.backup_audit.boto3.client")
    def test_fetch_r2_backups_sync_with_mock_s3(self, mock_boto_client: MagicMock) -> None:
        """Valida listagem, associação de sha256 e ordenação decrescente por data."""
        mock_s3 = MagicMock()
        mock_boto_client.return_value = mock_s3

        t1 = datetime(2026, 11, 11, 6, 30, tzinfo=timezone.utc)
        t2 = datetime(2026, 11, 12, 6, 30, tzinfo=timezone.utc)

        mock_s3.list_objects_v2.return_value = {
            "Contents": [
                {
                    "Key": "backups/braga_backup_20261111_063000.dump.enc",
                    "Size": 35 * 1024 * 1024,
                    "LastModified": t1,
                },
                {
                    "Key": "backups/braga_backup_20261111_063000.dump.enc.sha256",
                    "Size": 65,
                    "LastModified": t1,
                },
                {
                    "Key": "backups/braga_backup_20261112_063000.dump.enc",
                    "Size": 38 * 1024 * 1024,
                    "LastModified": t2,
                },
                {
                    "Key": "backups/braga_backup_20261112_063000.dump.enc.sha256",
                    "Size": 65,
                    "LastModified": t2,
                },
            ]
        }

        with patch.object(backup_audit, "load_r2_credentials", return_value={
            "access_key": "k", "secret_key": "s", "endpoint_url": "https://r2", "bucket_name": "b", "prefix": "backups"
        }):
            res = backup_audit.fetch_r2_backups_sync()
            self.assertIsNone(res["error"])
            self.assertEqual(len(res["backups"]), 2)
            # O mais recente deve vir primeiro
            self.assertEqual(res["backups"][0]["filename"], "braga_backup_20261112_063000.dump.enc")
            self.assertTrue(res["backups"][0]["has_sha256"])
            self.assertEqual(res["backups"][0]["size_mb"], 38.0)
            self.assertEqual(res["backups"][1]["filename"], "braga_backup_20261111_063000.dump.enc")

    async def test_get_backup_status_report_formatting(self) -> None:
        """Valida a formatação em Markdown da mensagem gerada para o Telegram."""
        t2 = datetime(2026, 11, 12, 6, 30, tzinfo=timezone.utc)
        mock_data = {
            "error": None,
            "bucket": "braga-saude",
            "prefix": "backups",
            "backups": [
                {
                    "filename": "braga_backup_20261112_063000.dump.enc",
                    "size_bytes": 38 * 1024 * 1024,
                    "size_mb": 38.0,
                    "last_modified": t2,
                    "has_sha256": True,
                }
            ],
            "local_telemetry": None,
        }
        with patch.object(backup_audit, "fetch_r2_backups_sync", return_value=mock_data):
            report = await backup_audit.get_backup_status_report()
            self.assertIn("Auditoria de Backup Soberano", report)
            self.assertIn("s3://braga-saude/backups/", report)
            self.assertIn("braga_backup_20261112_063000.dump.enc", report)
            self.assertIn("38.00 MB", report)
            self.assertIn("Todos os hashes SHA-256 conferidos", report)

    async def test_get_backup_summary_for_daily_report_ok(self) -> None:
        """Valida sumário para o relatório diário quando o backup está recente e íntegro."""
        agora = datetime.now(timezone.utc) - timedelta(hours=2)
        mock_data = {
            "error": None,
            "backups": [
                {
                    "filename": "braga_backup_recente.dump.enc",
                    "size_bytes": 40 * 1024 * 1024,
                    "size_mb": 40.0,
                    "last_modified": agora,
                    "has_sha256": True,
                }
            ],
        }
        with patch.object(backup_audit, "fetch_r2_backups_sync", return_value=mock_data):
            summary = await backup_audit.get_backup_summary_for_daily_report()
            self.assertEqual(summary["status"], "ok")
            self.assertIn("40.0 MB", summary["text"])
            self.assertIn("1 cópias", summary["text"])
            self.assertIn("Integridade OK", summary["text"])

    async def test_get_backup_summary_for_daily_report_stale(self) -> None:
        """Valida sumário emitindo alerta de defasagem quando último backup tem mais de 26h."""
        antigo = datetime.now(timezone.utc) - timedelta(hours=30)
        mock_data = {
            "error": None,
            "backups": [
                {
                    "filename": "braga_backup_antigo.dump.enc",
                    "size_bytes": 40 * 1024 * 1024,
                    "size_mb": 40.0,
                    "last_modified": antigo,
                    "has_sha256": True,
                }
            ],
        }
        with patch.object(backup_audit, "fetch_r2_backups_sync", return_value=mock_data):
            summary = await backup_audit.get_backup_summary_for_daily_report()
            self.assertEqual(summary["status"], "warn")
            self.assertIn("alerta: >24h", summary["text"])


if __name__ == "__main__":
    unittest.main()
