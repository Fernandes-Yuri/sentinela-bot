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
        self.assertEqual(poller.route_message(_msg("123", text="olá bot")), "dono")

    def test_resposta_a_pedido_totp_e_totp_reply(self):
        self.assertEqual(
            poller.route_message(_msg("123", "482913", reply_text="🔐 TOTP — execute")),
            "totp_reply",
        )

    def test_comandos_de_status_e_resumo(self):
        self.assertEqual(poller.route_message(_msg("123", text="/status")), "status_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="status")), "status_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="/resumo")), "status_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="resumo")), "status_cmd")

    def test_comandos_de_custos_e_saldo(self):
        self.assertEqual(poller.route_message(_msg("123", text="/saldo")), "cost_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="saldo")), "cost_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="/custos")), "cost_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="custos")), "cost_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="/gastos")), "cost_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="gastos")), "cost_cmd")

    def test_comandos_de_ajuda(self):
        self.assertEqual(poller.route_message(_msg("123", text="/help")), "help_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="/ajuda")), "help_cmd")
        self.assertEqual(poller.route_message(_msg("123", text="/start")), "help_cmd")


if __name__ == "__main__":
    unittest.main()
