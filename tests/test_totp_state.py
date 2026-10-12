"""Máquina de estados do TOTP (DT-009): vínculo mensagem -> proposta persistente.

- O reply chega na proposta certa pela mensagem respondida.
- Prazo da etapa vence; vínculo expirado é descartado no startup.
- Sobrevive a restart: lê do disco a cada acesso (nada em memória).
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sentinel import config, totp_state


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = patch.object(config, "STATE_DIR", Path(self._tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)


class TestVinculo(_Base):
    def test_registrar_e_achar_por_mensagem(self):
        totp_state.registrar("n1", "restart_gateway", "gateway", "totp", "123", 77, 120)
        entry = totp_state.por_mensagem(77)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["nonce"], "n1")
        self.assertEqual(entry["nivel"], "totp")
        self.assertEqual(entry["etapa"], totp_state.ETAPA_TOTP)

    def test_mensagem_desconhecida_nao_acha_nada(self):
        self.assertIsNone(totp_state.por_mensagem(999))
        self.assertIsNone(totp_state.por_mensagem(None))

    def test_segunda_etapa_rescreve_o_vinculo_da_mesma_proposta(self):
        totp_state.registrar("n1", "stop_instance", "i-x", "totp_duplo", "123", 77, 120)
        totp_state.registrar("n1", "stop_instance", "i-x", "totp_duplo", "123", 88, 120,
                             etapa=totp_state.ETAPA_SEGUNDO)
        # a mensagem da 1ª etapa deixou de valer; só a do 2º aceite responde
        self.assertIsNone(totp_state.por_mensagem(77))
        entry = totp_state.por_mensagem(88)
        self.assertEqual(entry["etapa"], totp_state.ETAPA_SEGUNDO)

    def test_remover_limpa_o_vinculo(self):
        totp_state.registrar("n1", "restart_gateway", "gateway", "totp", "123", 77, 120)
        totp_state.remover("n1")
        self.assertIsNone(totp_state.por_mensagem(77))
        # remover de novo não levanta
        totp_state.remover("n1")


class TestPrazo(_Base):
    def test_nao_expirado_dentro_do_prazo(self):
        totp_state.registrar("n1", "restart_gateway", "gateway", "totp", "123", 77, 120)
        self.assertFalse(totp_state.expirado(totp_state.por_mensagem(77)))

    def test_expirado_apos_o_prazo(self):
        totp_state.registrar("n1", "restart_gateway", "gateway", "totp", "123", 77, -10)
        self.assertTrue(totp_state.expirado(totp_state.por_mensagem(77)))

    def test_limpar_expirados_descarta_so_os_vencidos(self):
        totp_state.registrar("n1", "restart_gateway", "gateway", "totp", "123", 77, 120)
        totp_state.registrar("n2", "isolate", "sg-x", "totp", "123", 78, -10)
        removidos = totp_state.limpar_expirados()
        self.assertEqual(removidos, 1)
        self.assertIsNotNone(totp_state.por_mensagem(77))
        self.assertIsNone(totp_state.por_mensagem(78))


class TestPersistencia(_Base):
    def test_vinculo_fica_no_disco_e_sobrevive_a_releitura(self):
        totp_state.registrar("n1", "restart_gateway", "gateway", "totp", "123", 77, 120)
        arquivo = Path(self._tmp.name) / "totp_pendentes.json"
        self.assertTrue(arquivo.exists(), "o vínculo tem de estar no disco")
        no_disco = json.loads(arquivo.read_text(encoding="utf-8"))
        self.assertEqual(no_disco["n1"]["mensagem_id"], 77)
        # "restart": nenhuma cache em memória — a releitura acha o vínculo
        self.assertEqual(totp_state.por_nonce("n1")["alvo"], "gateway")

    def test_arquivo_ausente_ou_corrompido_nao_derruba(self):
        # sem arquivo: estado vazio e funcional
        self.assertEqual(totp_state.limpar_expirados(), 0)
        # lixo no arquivo: trata como vazio em vez de explodir
        (Path(self._tmp.name) / "totp_pendentes.json").write_text("não é json{", encoding="utf-8")
        self.assertIsNone(totp_state.por_mensagem(77))
        totp_state.registrar("n1", "restart_gateway", "gateway", "totp", "123", 77, 120)
        self.assertEqual(totp_state.por_mensagem(77)["nonce"], "n1")


if __name__ == "__main__":
    unittest.main()
