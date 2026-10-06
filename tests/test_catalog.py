"""Toda ação tem nível válido, título e recomendação; stop exige totp_duplo."""
import unittest

from sentinel import catalog


class TestCatalogo(unittest.TestCase):
    def test_toda_acao_tem_nivel_valido_e_recomendacao(self):
        for aid, spec in catalog.ACTIONS.items():
            with self.subTest(acao=aid):
                self.assertIn(spec["nivel"], catalog.NIVEIS)
                self.assertTrue(spec["titulo"])
                self.assertTrue(spec["recomendado"])
                self.assertTrue(spec["ignorar_quando"])
                self.assertGreater(spec["expira_min"], 0)

    def test_ban_desban_sao_toque_e_stop_e_duplo(self):
        self.assertEqual(catalog.ACTIONS["ban_ip"]["nivel"], "toque")
        self.assertEqual(catalog.ACTIONS["unban_ip"]["nivel"], "toque")
        self.assertEqual(catalog.ACTIONS["restart_gateway"]["nivel"], "totp")
        self.assertEqual(catalog.ACTIONS["isolate"]["nivel"], "totp")
        self.assertEqual(catalog.ACTIONS["stop_instance"]["nivel"], "totp_duplo")

    def test_sugestoes_apontam_para_acoes_existentes(self):
        for sinal, aid in catalog.SUGGESTIONS.items():
            with self.subTest(sinal=sinal):
                self.assertTrue(aid is None or aid in catalog.ACTIONS)


if __name__ == "__main__":
    unittest.main()
