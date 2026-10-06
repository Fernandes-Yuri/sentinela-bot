"""TOTP: válido aceita, replay nega, errado nega, 5 erros travam."""
import time
import unittest

import pyotp

from sentinel.totp import TotpGate

SECRET = pyotp.random_base32()
NOW = 1_700_000_000.0


class TestTotp(unittest.TestCase):
    def test_codigo_valido_aceita_e_nao_reusa(self):
        g = TotpGate()
        code = pyotp.TOTP(SECRET).at(int(NOW))
        ok, _ = g.verify(SECRET, code, NOW)
        self.assertTrue(ok)
        ok2, _ = g.verify(SECRET, code, NOW)
        self.assertFalse(ok2, "replay do mesmo passo deve negar")

    def test_codigo_com_espaco_aceita_e_errado_nega(self):
        g = TotpGate()
        code = pyotp.TOTP(SECRET).at(int(NOW))
        ok, _ = g.verify(SECRET, code[:3] + " " + code[3:], NOW)
        self.assertTrue(ok)
        g2 = TotpGate()
        ok, _ = g2.verify(SECRET, "000000", NOW)
        self.assertFalse(ok)

    def test_cinco_erros_travam(self):
        g = TotpGate(max_errors=5, lock_s=900)
        for _ in range(5):
            g.verify(SECRET, "000000", NOW)
        self.assertTrue(g.locked(NOW))
        ok, why = g.verify(SECRET, pyotp.TOTP(SECRET).at(int(NOW)), NOW)
        self.assertFalse(ok)
        self.assertIn("travadas", why)


if __name__ == "__main__":
    unittest.main()
