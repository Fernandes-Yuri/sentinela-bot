"""DT-015: CI e deploy consomem o MESMO lock de dependências com hashes.

Antes: o CI instalava `pip install httpx asyncpg boto3 pyotp` — lista avulsa,
sem pin, e diferente do requirements.txt (faltava APScheduler). O comentário
"tudo fixado" também não correspondia ao arquivo: 4 dos 5 eram intervalos.

O mesmo commit podia, portanto, resolver bibliotecas diferentes entre o que
os testes corriam e o que a EC2 executava.
"""
import re
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
LINHA_REQ = re.compile(r"^([A-Za-z0-9_.\[\]-]+)==([A-Za-z0-9_.-]+)")


def _pacotes(lock: Path) -> dict[str, str]:
    """Nome normalizado -> versão, de um lock."""
    pacotes: dict[str, str] = {}
    for linha in lock.read_text(encoding="utf-8").splitlines():
        m = LINHA_REQ.match(linha)
        if m:
            nome = re.sub(r"[-_.]+", "-", m.group(1)).lower()
            pacotes[nome] = m.group(2)
    return pacotes


class LockDeDependencias(unittest.TestCase):
    def test_lock_existe_com_versao_exata_e_hash(self):
        lock = RAIZ / "requirements.lock"
        self.assertTrue(lock.exists(), "requirements.lock ausente")
        linhas = lock.read_text(encoding="utf-8").splitlines()
        reqs = [l for l in linhas if LINHA_REQ.match(l)]
        self.assertTrue(reqs, "lock não declara nenhum pacote")
        sem_hash = []
        for i, linha in enumerate(linhas):
            if LINHA_REQ.match(linha) and "--hash=sha256:" not in " ".join(linhas[i:i + 4]):
                sem_hash.append(linha.strip())
        self.assertEqual(sem_hash, [], f"pacotes sem hash: {sem_hash}")

    def test_lock_cobre_o_input(self):
        """Todo pacote declarado no requirements.txt tem de estar no lock."""
        entrada = RAIZ / "requirements.txt"
        declara = {
            re.sub(r"[-_.]+", "-", m.group(1)).lower()
            for m in (LINHA_REQ.match(l) for l in entrada.read_text(encoding="utf-8").splitlines())
            if m
        }
        faltam = sorted(declara - set(_pacotes(RAIZ / "requirements.lock")))
        self.assertEqual(faltam, [], f"requirements.txt declara mas o lock não contém: {faltam}")

    def test_ci_instala_pelo_lock_com_hashes(self):
        conteudo = (RAIZ / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        instalas = [
            l.strip() for l in conteudo.splitlines()
            # comentário/documentação não é passo de instalação
            if "pip install" in l and not l.strip().startswith("#")
        ]
        self.assertTrue(instalas, "CI não instala dependências?")
        for linha in instalas:
            if "--upgrade" in linha:
                continue
            with self.subTest(linha=linha):
                self.assertIn("--require-hashes", linha,
                              f"instalação sem verificação de hash: {linha}")
                self.assertIn("requirements.lock", linha,
                              f"instalação avulsa — tem de vir do lock: {linha}")

    def test_deploy_consome_o_lock_com_hashes(self):
        deploy = (RAIZ / "deploy.sh").read_text(encoding="utf-8")
        self.assertIn("--require-hashes", deploy)
        self.assertIn("requirements.lock", deploy)


if __name__ == "__main__":
    unittest.main()
