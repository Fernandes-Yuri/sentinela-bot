"""Fluxo TOTP do plano de controle (DT-009): callback -> reply -> execução.

Prova dos critérios do cartão:
1. callback -> reply válido -> execução ÚNICA da ação CORRETA.
2. código inválido, reply de outra mensagem, prazo vencido e replay nunca executam.
3. totp_duplo exige segundo aceite vinculado e auditado (claim próprio).
"""
import asyncio
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pyotp

from sentinel import config, poller, totp_state
from sentinel.totp import TotpGate

SECRET = pyotp.random_base32()
CHAT = "123"
NONCE = "n1"


def _action(tipo="restart_gateway", alvo="gateway", nivel="totp"):
    return {"id": 1, "tipo": tipo, "alvo": alvo, "motivo": "spike_5xx", "nivel": nivel}


def _callback(nonce=NONCE, chat=CHAT, segundo=False):
    data = {"nonce": nonce}
    if segundo:
        data["segundo"] = True
    return {"id": "cq1", "message": {"chat": {"id": chat}}, "data": json.dumps(data)}


def _reply(text, reply_to, chat=CHAT):
    return {"chat": {"id": chat}, "text": text,
            "reply_to_message": {"message_id": reply_to, "text": "🔐 TOTP — pedido"}}


class _Base(unittest.TestCase):
    def setUp(self):
        config.OWNER_CHAT_ID = CHAT
        config.TOTP_SECRET = SECRET
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p_state = patch.object(config, "STATE_DIR", Path(self._tmp.name))
        p_state.start()
        self.addCleanup(p_state.stop)
        # gate novo por teste: anti-replay e contagem de erros limpos
        p_gate = patch.object(poller, "_gate", TotpGate())
        self.gate = p_gate.start()
        self.addCleanup(p_gate.stop)

    @contextmanager
    def mocks(self):
        with patch("sentinel.poller._api", new_callable=AsyncMock, return_value={}) as api, \
             patch("sentinel.poller.send_text", new_callable=AsyncMock, return_value=77) as send, \
             patch("sentinel.poller.store.claim", new_callable=AsyncMock) as claim, \
             patch("sentinel.poller.store.claim_totp", new_callable=AsyncMock) as claim_totp, \
             patch("sentinel.poller.store.claim_segundo_aceite",
                   new_callable=AsyncMock) as claim_segundo, \
             patch("sentinel.poller.store.set_status", new_callable=AsyncMock) as set_status, \
             patch("sentinel.host.restart_gateway",
                   return_value="reiniciado, /health 200 de novo") as restart, \
             patch("sentinel.host.stop_instance",
                   return_value="stop enviado, EC2 desligando") as stop, \
             patch("sentinel.store.ban_ip",
                   new_callable=AsyncMock, return_value="IP banido") as ban:
            yield SimpleNamespace(api=api, send=send, claim=claim, claim_totp=claim_totp,
                                  claim_segundo=claim_segundo, set_status=set_status,
                                  restart=restart, stop=stop, ban=ban)

    # --- passo 1: botão de uma ação totp pede o código e vincula ---
    def _pede_totp(self, m, action):
        m.claim.return_value = action
        asyncio.run(poller.on_callback(_callback()))
        return 77  # message_id que send_text devolve por padrão


class TestFluxoTotp(_Base):
    """Critério 1: callback -> reply válido -> execução única da ação correta."""

    def test_callback_totp_ped_codigo_e_vincula(self):
        with self.mocks() as m:
            mid = self._pede_totp(m, _action())
            m.set_status.assert_awaited_once_with(NONCE, "aguardando_totp")
            self.assertIn("TOTP", m.send.call_args.args[1])
            estado = totp_state.por_mensagem(mid)
            self.assertEqual(estado["nonce"], NONCE)
            self.assertEqual(estado["etapa"], totp_state.ETAPA_TOTP)

    def test_reply_valido_executa_a_acao_correta_uma_vez(self):
        with self.mocks() as m:
            mid = self._pede_totp(m, _action(tipo="restart_gateway"))
            m.claim_totp.return_value = _action(tipo="restart_gateway")
            asyncio.run(poller.on_totp_reply(_reply(pyotp.TOTP(SECRET).now(), mid)))

            m.restart.assert_called_once_with()
            m.set_status.assert_awaited_with(
                NONCE, "executada", "reiniciado, /health 200 de novo")
            self.assertIsNone(totp_state.por_mensagem(mid),
                              "vínculo consumido: reply de novo não executa")

    def test_acao_de_toque_executa_direto_sem_totp(self):
        """Regressão: nível 'toque' continua sem pedir código."""
        with self.mocks() as m:
            m.claim.return_value = _action(tipo="ban_ip", alvo="198.51.100.7", nivel="toque")
            asyncio.run(poller.on_callback(_callback()))
            m.ban.assert_awaited_once()
            m.set_status.assert_awaited_with(NONCE, "executada", "IP banido")
            m.claim_totp.assert_not_awaited()

    def test_send_text_sem_message_id_nao_quebra_o_vinculo(self):
        with self.mocks() as m:
            m.claim.return_value = _action()
            m.send.return_value = None  # Telegram não devolveu id
            asyncio.run(poller.on_callback(_callback()))
            m.set_status.assert_awaited_once_with(NONCE, "aguardando_totp")
            self.assertEqual(len(list(totp_state._load())), 0)


class TestNaoExecuta(_Base):
    """Critério 2: negações em cada camada — nada executa."""

    def test_codigo_invalido_nao_executa_e_mantem_janela(self):
        with self.mocks() as m:
            mid = self._pede_totp(m, _action())
            asyncio.run(poller.on_totp_reply(_reply("000000", mid)))
            m.restart.assert_not_called()
            m.claim_totp.assert_not_awaited()
            # proposta segue aguardando: um código certo ainda vale dentro do prazo
            self.assertIsNotNone(totp_state.por_mensagem(mid))

    def test_reply_de_outra_mensagem_nao_executa(self):
        with self.mocks() as m:
            mid = self._pede_totp(m, _action())
            asyncio.run(poller.on_totp_reply(_reply(pyotp.TOTP(SECRET).now(), 999)))
            m.restart.assert_not_called()
            m.claim_totp.assert_not_awaited()
            self.assertEqual(m.send.call_args.args[1], self._denial(0))
            # a proposta certa continua pendente e vinculada
            self.assertEqual(totp_state.por_mensagem(mid)["nonce"], NONCE)

    def test_prazo_vencido_nao_executa(self):
        with self.mocks() as m:
            # vínculo já nascido vencido (prazo da etapa < agora)
            totp_state.registrar(NONCE, "restart_gateway", "gateway", "totp", CHAT, 77, -10)
            asyncio.run(poller.on_totp_reply(_reply(pyotp.TOTP(SECRET).now(), 77)))
            m.restart.assert_not_called()
            m.claim_totp.assert_not_awaited()
            m.set_status.assert_awaited_once_with(NONCE, "expirada")
            self.assertIsNone(totp_state.por_mensagem(77))

    def test_replay_de_reply_consumido_nao_executa_de_novo(self):
        with self.mocks() as m:
            mid = self._pede_totp(m, _action())
            m.claim_totp.return_value = _action()
            asyncio.run(poller.on_totp_reply(_reply(pyotp.TOTP(SECRET).now(), mid)))
            # segunda chegada do mesmo reply
            asyncio.run(poller.on_totp_reply(_reply(pyotp.TOTP(SECRET).now(), mid)))
            m.restart.assert_called_once_with()
            self.assertEqual(m.send.call_args.args[1], self._denial(0))

    def test_proposta_consumida_no_banco_nao_executa(self):
        """claim_totp não acha linha (status já mudou): execução negada."""
        with self.mocks() as m:
            mid = self._pede_totp(m, _action())
            m.claim_totp.return_value = None
            asyncio.run(poller.on_totp_reply(_reply(pyotp.TOTP(SECRET).now(), mid)))
            m.restart.assert_not_called()
            self.assertEqual(m.send.call_args.args[1], self._denial(2))

    @staticmethod
    def _denial(idx):
        return [
            "⛔ TOTP negado — nenhuma proposta aguardando código vinculada a essa mensagem.",
            "⛔ TOTP negado — código invalido",
            "⛔ TOTP negado — proposta já executada, expirada ou cancelada.",
        ][idx]


class TestTotpDuplo(_Base):
    """Critério 3: totp_duplo exige segundo aceite vinculado e auditado."""

    def _pede_totp(self, m, action):
        return super()._pede_totp(m, action)

    def test_primeiro_codigo_valido_nao_executa_ped_segundo_aceite(self):
        with self.mocks() as m:
            mid = self._pede_totp(m, _action(tipo="stop_instance", alvo="i-x", nivel="totp_duplo"))
            m.claim_totp.return_value = _action(tipo="stop_instance", alvo="i-x", nivel="totp_duplo")
            # id da NOVA mensagem de confirmação (Telegram devolve outro message_id)
            m.send.return_value = 88
            asyncio.run(poller.on_totp_reply(_reply(pyotp.TOTP(SECRET).now(), mid)))

            m.stop.assert_not_called(), "1º aceite NÃO executa ação totp_duplo"
            m.set_status.assert_awaited_with(NONCE, "aguardando_segundo_aceite")
            # botão de confirmação carrega o marcador do segundo aceite
            botoes = m.send.call_args.kwargs["buttons"]
            self.assertIn('"segundo": true', botoes[0]["callback_data"])
            # vínculo mudou para a mensagem do 2º aceite; a do 1º não vale mais
            self.assertIsNone(totp_state.por_mensagem(mid))
            self.assertEqual(totp_state.por_mensagem(88)["etapa"], totp_state.ETAPA_SEGUNDO)

    def test_segundo_aceite_executa_uma_vez(self):
        with self.mocks() as m:
            totp_state.registrar(NONCE, "stop_instance", "i-x", "totp_duplo", CHAT, 88, 120,
                                 etapa=totp_state.ETAPA_SEGUNDO)
            m.claim_segundo.return_value = _action(tipo="stop_instance", alvo="i-x", nivel="totp_duplo")
            asyncio.run(poller.on_callback(_callback(segundo=True)))

            m.stop.assert_called_once_with()
            m.set_status.assert_awaited_with(NONCE, "executada", "stop enviado, EC2 desligando")
            self.assertIsNone(totp_state.por_nonce(NONCE), "vínculo consumido")

    def test_segundo_aceite_repetido_nao_executa(self):
        """Dois toques na confirmação: claim único -> uma execução só."""
        with self.mocks() as m:
            totp_state.registrar(NONCE, "stop_instance", "i-x", "totp_duplo", CHAT, 88, 120,
                                 etapa=totp_state.ETAPA_SEGUNDO)
            m.claim_segundo.side_effect = [_action(tipo="stop_instance", nivel="totp_duplo"), None]
            asyncio.run(poller.on_callback(_callback(segundo=True)))
            asyncio.run(poller.on_callback(_callback(segundo=True)))

            m.stop.assert_called_once_with()
            self.assertEqual(m.send.call_args.args[1],
                             "Confirmação expirada, já usada ou cancelada. Sem efeito.")

    def test_segundo_aceite_sem_estado_no_banco_nao_executa(self):
        """Nonce que nunca esteve aguardando_segundo_aceite é negado."""
        with self.mocks() as m:
            m.claim_segundo.return_value = None
            asyncio.run(poller.on_callback(_callback(segundo=True)))
            m.stop.assert_not_called()
            self.assertEqual(m.send.call_args.args[1],
                             "Confirmação expirada, já usada ou cancelada. Sem efeito.")


if __name__ == "__main__":
    unittest.main()
