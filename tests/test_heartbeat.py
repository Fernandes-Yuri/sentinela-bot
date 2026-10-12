"""Visibilidade do atraso do analisador (DT-011) — linha do relatório.

O /status e o relatório diário mostram heartbeat.linha(); aqui se garante
que ela nunca some com "ok" escondendo um erro.
"""
import unittest
from datetime import datetime, timezone

from sentinel import heartbeat


class TestHeartbeat(unittest.TestCase):
    def setUp(self):
        heartbeat._ESTADO.update(
            status="nunca", ultima_rodada=None, checkpoint=None,
            eventos=0, alertas=0, pendentes=0, erro="",
            erros_consecutivos=0, erros_total=0,
        )

    def test_nunca_rodou_e_visivel(self):
        self.assertIn("nunca rodou", heartbeat.linha())

    def test_rodada_ok_mostra_atraso_e_checkpoint(self):
        heartbeat.registra_rodada(eventos=120, alertas=2, pendentes=0)
        heartbeat.checkpoint("2026-10-12T10:00:00+00:00", 4321)
        texto = heartbeat.linha()
        self.assertIn("ok, última rodada há", texto)
        self.assertIn("120 evento(s), 2 alerta(s)", texto)
        self.assertIn("checkpoint 2026-10-12T10:00:00 (id 4321)", texto)
        self.assertIsNotNone(heartbeat.atraso_s())

    def test_pendentes_de_entrega_aparecem(self):
        heartbeat.registra_rodada(eventos=1, alertas=1, pendentes=3)
        self.assertIn("3 alerta(s) aguardando entrega", heartbeat.linha())

    def test_erro_nao_passa_por_ok(self):
        """Checklist DT-013 (base aqui): erro é erro, nunca 'rodada vazia'."""
        heartbeat.registra_rodada(eventos=5, alertas=0, pendentes=0)
        n = heartbeat.registra_erro("connection refused")
        self.assertEqual(n, 1)
        texto = heartbeat.linha()
        self.assertIn("ERRO", texto)
        self.assertIn("connection refused", texto)
        self.assertIn("1 seguidos", texto)
        # erros consecutivos acumulam; uma rodada ok zera
        heartbeat.registra_erro("timeout")
        self.assertEqual(heartbeat.resumo()["erros_consecutivos"], 2)
        self.assertEqual(heartbeat.resumo()["erros_total"], 2)
        heartbeat.registra_rodada(eventos=1, alertas=0, pendentes=0)
        self.assertEqual(heartbeat.resumo()["erros_consecutivos"], 0)
        self.assertEqual(heartbeat.resumo()["erros_total"], 2)

    def test_parcial_tambem_conta_como_erro(self):
        """Falha de gravação não pode ser lida como rodada saudável."""
        n = heartbeat.registra_parcial(eventos=10, alertas=1, falhas=3)
        self.assertEqual(n, 1)
        self.assertIn("PARCIAL", heartbeat.linha())
        self.assertIn("3 alerta(s) não gravado(s)", heartbeat.linha())

    def test_atraso_e_segundos_desde_a_ultima_rodada(self):
        heartbeat.registra_rodada(eventos=1, alertas=0, pendentes=0)
        # truncado ao segundo: 0 ou 1 conforme o relógio vira
        self.assertLessEqual(heartbeat.atraso_s(), 1)


if __name__ == "__main__":
    unittest.main()
