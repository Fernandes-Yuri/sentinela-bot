"""Isolamento de credenciais e nao-bloqueio do event loop (auditoria)."""
from __future__ import annotations

import asyncio
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sentinel import config, host, notifier


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestDatabaseUrlIsolation(unittest.TestCase):
    def test_gateway_env_is_not_a_database_fallback(self):
        # O arquivo do gateway nao faz mais parte da config do sentinela.
        self.assertFalse(hasattr(config, "GATEWAY_ENV_FILE"))
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(config, "FILE_ENV", {"DATABASE_URL": "postgresql://gateway"}):
            self.assertEqual(config.database_url(), "")

    def test_requires_dedicated_sentinel_database_url(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(config, "FILE_ENV", {"SENTINEL_DATABASE_URL": "postgresql://sentinela"}):
            self.assertEqual(config.database_url(), "postgresql://sentinela")
        with patch.dict(os.environ, {"SENTINEL_DATABASE_URL": "postgresql://ambiente"}), \
                patch.object(config, "FILE_ENV", {}):
            self.assertEqual(config.database_url(), "postgresql://ambiente")


class TestHostAsyncIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_health_and_subprocess_run_in_threads_with_timeouts(self):
        main = threading.get_ident()
        seen = []

        def fake_urlopen(url, timeout=None):
            seen.append(("urlopen", threading.get_ident(), timeout))
            return FakeResponse()

        def fake_run(cmd, **kwargs):
            seen.append(("run", threading.get_ident(), kwargs.get("timeout")))
            return SimpleNamespace(returncode=0, stderr="")

        with patch.object(host.urllib.request, "urlopen", fake_urlopen), \
                patch.object(host.subprocess, "run", fake_run), \
                patch.object(host, "RESTART_POLL_S", 0.0):
            result = await host.restart_gateway()

        self.assertIn("reiniciado", result)
        self.assertEqual([item[0] for item in seen], ["urlopen", "run", "urlopen"])
        self.assertTrue(all(item[1] != main for item in seen), "chamada bloqueou a thread do event loop")
        self.assertEqual(seen[0][2], host.HEALTH_TIMEOUT_S)
        self.assertEqual(seen[1][2], host.RESTART_TIMEOUT_S)

    async def test_sync_subprocess_does_not_block_the_event_loop(self):
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.001)

        def slow_run(*args, **kwargs):
            time.sleep(0.05)
            return SimpleNamespace(returncode=0, stderr="")

        task = asyncio.create_task(ticker())
        try:
            with patch.object(host.urllib.request, "urlopen", lambda *a, **k: FakeResponse()), \
                    patch.object(host.subprocess, "run", slow_run), \
                    patch.object(host, "RESTART_POLL_S", 0.0):
                await host.restart_gateway()
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.assertGreater(ticks, 0, "subprocess.run travou o event loop")

    async def test_subprocess_timeout_is_reported_without_output(self):
        def timeout_run(*args, **kwargs):
            raise TimeoutError("output sensivel nao deve vazar")

        with patch.object(host.urllib.request, "urlopen", lambda *a, **k: FakeResponse()), \
                patch.object(host.subprocess, "run", timeout_run):
            result = await host.restart_gateway()
        self.assertIn("tipo=TimeoutError", result)
        self.assertNotIn("output sensivel", result)


class TestNotifierAsyncIsolation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        notifier._last_sent.clear()

    def tearDown(self):
        notifier._last_sent.clear()

    async def test_send_async_runs_sync_httpx_in_thread_with_timeout(self):
        main = threading.get_ident()
        seen = {}

        class FakeHttpResponse:
            status_code = 200

        def fake_get(url, *, timeout, params):
            seen.update(thread=threading.get_ident(), timeout=timeout)
            return FakeHttpResponse()

        with patch.dict(os.environ, {
                "TELEGRAM_BOT_TOKEN": "token-ficticio",
                "TELEGRAM_CHAT_ID": "123456",
        }), patch.object(notifier.httpx, "get", fake_get):
            ok = await notifier.send_async("WARN", "titulo", "detalhe")

        self.assertTrue(ok)
        self.assertNotEqual(seen["thread"], main, "httpx.get bloqueou o event loop")
        self.assertEqual(seen["timeout"], notifier._TIMEOUT)


if __name__ == "__main__":
    unittest.main()
