"""Outbox de alertas (DT-011): gravar é obrigatório, entregar tem retry.

- Falha no Telegram NÃO perde o alerta: a proposta gravada fica 'pendente'
  e o retry tenta de novo.
- Retry NÃO duplica: o que foi confirmado (marcar_entregue) sai da fila.
- Falha de gravação devolve False para o analisador não avançar checkpoint.
"""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from sentinel import poller

_PAYLOAD = {"tipo": "ban_ip", "alvo": "198.51.100.7", "motivo": "sqli",
            "contexto": ["IP: 198.51.100.7"]}


def _linha_pendente(nonce="n1"):
    return {"nonce": nonce, "tipo": "ban_ip", "alvo": "198.51.100.7",
            "motivo": "sqli",
            "resultado": "pendente:" + json.dumps(_PAYLOAD, ensure_ascii=False)}


class TestSuggest(unittest.TestCase):
    def test_grava_e_entrega_com_sucesso(self):
        with patch("sentinel.poller.store.propose", new_callable=AsyncMock) as mock_prop, \
             patch("sentinel.poller.send_text", new_callable=AsyncMock), \
             patch("sentinel.poller.store.marcar_entregue", new_callable=AsyncMock) as mock_ok:
            mock_prop.return_value = {"id": 1, "nonce": "n1"}
            ok = asyncio.run(poller.suggest(**_PAYLOAD))

        self.assertTrue(ok, "gravou e não devolveu True")
        # o payload pendente foi registrado junto com a proposta
        _, kwargs = mock_prop.call_args
        self.assertEqual(kwargs["pendente"]["motivo"], "sqli")
        mock_ok.assert_awaited_once_with("n1")

    def test_alerta_modo_mensageiro_sem_botoes(self):
        with patch("sentinel.poller.store.propose", new_callable=AsyncMock) as mock_prop, \
             patch("sentinel.poller.send_text", new_callable=AsyncMock) as mock_send, \
             patch("sentinel.poller.store.marcar_entregue", new_callable=AsyncMock):
            mock_prop.return_value = {"id": 1, "nonce": "n1"}
            ok = asyncio.run(poller.suggest(**_PAYLOAD))
            self.assertTrue(ok)
            args, kwargs = mock_send.call_args
            self.assertIn("Alerta informativo automático", args[1])
            self.assertIsNone(kwargs.get("buttons"))

    def test_falha_no_telegram_grava_e_deixa_pendente(self):
        """Telegram fora: não perde, não levanta — fica para o retry."""
        with patch("sentinel.poller.store.propose", new_callable=AsyncMock) as mock_prop, \
             patch("sentinel.poller.send_text",
                   new_callable=AsyncMock, side_effect=Exception("429/fora")), \
             patch("sentinel.poller.store.marcar_entregue", new_callable=AsyncMock) as mock_ok:
            mock_prop.return_value = {"id": 1, "nonce": "n1"}
            ok = asyncio.run(poller.suggest(**_PAYLOAD))

        self.assertTrue(ok, "proposta gravada = alerta não perdido")
        mock_ok.assert_not_awaited()  # não confirma o que não foi entregue

    def test_falha_em_gravar_devolve_false(self):
        """Sem gravação não há cursor: o analisador tem de saber (False)."""
        with patch("sentinel.poller.store.propose",
                   new_callable=AsyncMock, side_effect=Exception("banco fora")):
            ok = asyncio.run(poller.suggest(**_PAYLOAD))
        self.assertFalse(ok)


class TestReentregarPendentes(unittest.TestCase):
    def test_entrega_pendente_e_confirma(self):
        """1º round: envia e confirma. 2º round: fila vazia = sem duplicar."""
        with patch("sentinel.poller.store.pendentes_de_entrega",
                   new_callable=AsyncMock,
                   side_effect=[[_linha_pendente()], []]), \
             patch("sentinel.poller.send_text", new_callable=AsyncMock) as mock_send, \
             patch("sentinel.poller.store.marcar_entregue",
                   new_callable=AsyncMock) as mock_ok:
            primeira = asyncio.run(poller.reentregar_pendentes())
            segunda = asyncio.run(poller.reentregar_pendentes())

        self.assertEqual(primeira, {"lidos": 1, "entregues": 1})
        mock_send.assert_awaited_once()
        mock_ok.assert_awaited_once_with("n1")
        # o confirmado não volta a aparecer na fila (store filtra entregue)
        self.assertEqual(segunda, {"lidos": 0, "entregues": 0})

    def test_envio_com_falha_permanece_pendente(self):
        """Envio falhou: não confirma — segue elegível ao retry."""
        with patch("sentinel.poller.store.pendentes_de_entrega",
                   new_callable=AsyncMock, return_value=[_linha_pendente()]), \
             patch("sentinel.poller.send_text",
                   new_callable=AsyncMock, side_effect=Exception("fora")), \
             patch("sentinel.poller.store.marcar_entregue",
                   new_callable=AsyncMock) as mock_ok:
            res = asyncio.run(poller.reentregar_pendentes())
        self.assertEqual(res, {"lidos": 1, "entregues": 0})
        mock_ok.assert_not_awaited()

    def test_fila_indisponivel_nao_derruba_a_rodada(self):
        with patch("sentinel.poller.store.pendentes_de_entrega",
                   new_callable=AsyncMock, side_effect=Exception("sem db")):
            res = asyncio.run(poller.reentregar_pendentes())
        self.assertEqual(res, {"lidos": 0, "entregues": 0})


if __name__ == "__main__":
    unittest.main()
