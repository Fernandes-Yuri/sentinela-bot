"""Roteamento do plano de controle: estranho nunca manda, dono manda."""
import unittest

from sentinel import config, poller

config.OWNER_CHAT_ID = "123"


def _msg(chat, text="/start", reply_text=None):
    m = {"chat": {"id": chat}, "text": text}
    if reply_text is not None:
        m["reply_to_message"] = {"text": reply_text}
    return m


class TestRoteamento(unittest.TestCase):
    def test_estranho_e_estranho_mesmo_com_start(self):
        self.assertEqual(poller.route_message(_msg("999")), "estranho")

    def test_dono_comum_e_dono(self):
        self.assertEqual(poller.route_message(_msg("123")), "dono")

    def test_resposta_a_pedido_totp_e_totp_reply(self):
        self.assertEqual(
            poller.route_message(_msg("123", "482913", reply_text="🔐 TOTP — execute")),
            "totp_reply")


if __name__ == "__main__":
    unittest.main()
