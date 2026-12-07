"""Testes do modelo de custos estimados por catálogo local (sem API de billing).

Stdlib only: não importa boto3/botocore/asyncpg. Cobre aritmética por unidade,
exclusão de serviço inativo, burndown com data fixa, caminho sem saldo, aviso
de catálogo antigo, validação de catálogo inválido e códigos de saída da CLI.
"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from sentinel import cost_model

META_BASE = {
    "updated_at": "2026-12-04",
    "currency": "USD",
    "region": "us-east-2",
    "balance_usd": 0.0,
    "balance_as_of": "",
}


def _servico(**sobrescreve):
    base = {
        "id": "servico-teste",
        "descricao": "Serviço de teste",
        "preco_usd": 1.0,
        "unidade": "dia",
        "quantidade": 1,
        "ativo": True,
        "notas": "Preço de teste, revisado 04/12/2026.",
    }
    base.update(sobrescreve)
    return base


def _catalogo(servicos=None, **meta):
    meta_final = dict(META_BASE)
    meta_final.update(meta)
    dados = {
        "meta": meta_final,
        "servico": servicos if servicos is not None else [_servico()],
    }
    return cost_model.validate_catalog(dados, origem="<teste>")


class TestMatematicaCustos(unittest.TestCase):
    def test_horaria_duas_ec2_0084(self):
        catalogo = _catalogo(
            [
                _servico(id="ec2-a", preco_usd=0.0084, unidade="hora"),
                _servico(id="ec2-b", preco_usd=0.0084, unidade="hora"),
            ]
        )
        esperado_dia = 0.0084 * 24 * 2
        self.assertAlmostEqual(cost_model.daily_usd(catalogo), esperado_dia, places=9)
        self.assertAlmostEqual(
            cost_model.monthly_usd(catalogo),
            esperado_dia * cost_model.DAYS_PER_MONTH,
            places=9,
        )

    def test_unidade_mensal_gp3(self):
        catalogo = _catalogo(
            [_servico(id="ebs", preco_usd=0.08, unidade="mes", quantidade=20)]
        )
        self.assertAlmostEqual(cost_model.monthly_usd(catalogo), 1.6, places=9)
        self.assertAlmostEqual(
            cost_model.daily_usd(catalogo), 1.6 / cost_model.DAYS_PER_MONTH, places=9
        )

    def test_unidade_diaria(self):
        catalogo = _catalogo(
            [_servico(id="diario", preco_usd=0.5, unidade="dia", quantidade=2)]
        )
        self.assertAlmostEqual(cost_model.daily_usd(catalogo), 1.0, places=9)
        self.assertAlmostEqual(
            cost_model.monthly_usd(catalogo), 1.0 * cost_model.DAYS_PER_MONTH, places=9
        )

    def test_servico_inativo_nao_entra_no_total(self):
        catalogo = _catalogo(
            [
                _servico(id="ativo", preco_usd=1.0, unidade="dia"),
                _servico(id="encerrado", preco_usd=99.0, unidade="dia", ativo=False),
            ]
        )
        self.assertAlmostEqual(cost_model.daily_usd(catalogo), 1.0, places=9)
        self.assertAlmostEqual(cost_model.monthly_usd(catalogo), 30.4, places=9)

    def test_gratuito_com_preco_zero(self):
        catalogo = _catalogo(
            [_servico(id="gratis", preco_usd=0.0, unidade="mes", gratuito=True)]
        )
        self.assertEqual(cost_model.daily_usd(catalogo), 0.0)
        self.assertEqual(cost_model.monthly_usd(catalogo), 0.0)

    def test_preco_zero_sem_gratuito_e_erro(self):
        with self.assertRaises(cost_model.CatalogError):
            _catalogo([_servico(id="zero", preco_usd=0.0, unidade="mes")])


class TestSaldoEBurndown(unittest.TestCase):
    def test_burndown_exato_com_data_fixa(self):
        catalogo = _catalogo(
            [_servico(id="um-dolar-dia", preco_usd=1.0, unidade="dia")],
            balance_usd=100.0,
            balance_as_of="2026-11-24",
        )
        queima = cost_model.burndown(catalogo, today=date(2026, 12, 4))
        self.assertTrue(queima["configured"])
        self.assertEqual(queima["days_elapsed"], 10)
        self.assertAlmostEqual(queima["spent_since_as_of"], 10.0, places=9)
        self.assertAlmostEqual(queima["remaining"], 90.0, places=9)
        self.assertEqual(queima["days_left"], 90)
        self.assertAlmostEqual(queima["daily_avg"], 1.0, places=9)

    def test_sem_saldo_configurado(self):
        catalogo = _catalogo([_servico(preco_usd=1.0, unidade="dia")])
        info = cost_model.balance_info(catalogo)
        self.assertFalse(info["configured"])
        queima = cost_model.burndown(catalogo, today=date(2026, 12, 4))
        self.assertFalse(queima["configured"])
        self.assertIsNone(queima["remaining"])
        self.assertIsNone(queima["days_left"])

        secao = cost_model.format_daily_report_section(catalogo, today=date(2026, 12, 4))
        texto = "\n".join(secao)
        self.assertIn("Saldo não configurado", texto)
        self.assertIn("cost_catalog.toml", texto)

    def test_env_sobrescreve_saldo_do_catalogo(self):
        catalogo = _catalogo([_servico(preco_usd=1.0, unidade="dia")])
        with patch.dict(
            os.environ,
            {
                "SENTINEL_AWS_BALANCE_USD": "50",
                "SENTINEL_AWS_BALANCE_AS_OF": "2026-12-01",
            },
        ):
            info = cost_model.balance_info(catalogo)
            self.assertTrue(info["configured"])
            self.assertAlmostEqual(info["balance_usd"], 50.0, places=9)
            self.assertEqual(info["balance_as_of"], date(2026, 12, 1))
            self.assertEqual(info["source"], "ambiente")

            queima = cost_model.burndown(catalogo, today=date(2026, 12, 4))
            self.assertEqual(queima["days_elapsed"], 3)
            self.assertAlmostEqual(queima["spent_since_as_of"], 3.0, places=9)
            self.assertAlmostEqual(queima["remaining"], 47.0, places=9)
            self.assertEqual(queima["days_left"], 47)

    def test_saldo_sem_data_nao_calcula_autonomia(self):
        catalogo = _catalogo(
            [_servico(preco_usd=1.0, unidade="dia")], balance_usd=30.0
        )
        queima = cost_model.burndown(catalogo, today=date(2026, 12, 4))
        self.assertTrue(queima["configured"])
        self.assertIsNone(queima["days_left"])
        self.assertAlmostEqual(queima["remaining"], 30.0, places=9)


class TestIdadeDoCatalogo(unittest.TestCase):
    def test_idade_e_aviso_de_catalogo_antigo(self):
        antigo = _catalogo(updated_at="2026-01-01")
        idade = cost_model.catalog_age_days(antigo, today=date(2026, 12, 4))
        self.assertEqual(idade, 337)

        texto = "\n".join(
            cost_model.format_daily_report_section(antigo, today=date(2026, 12, 4))
        )
        self.assertIn("Catálogo atualizado há 337 dias", texto)
        self.assertIn("mais de 30 dias", texto)

    def test_catalogo_recente_nao_avisa(self):
        recente = _catalogo(updated_at="2026-12-04")
        texto = "\n".join(
            cost_model.format_daily_report_section(recente, today=date(2026, 12, 4))
        )
        self.assertIn("Catálogo atualizado há 0 dias", texto)
        self.assertNotIn("mais de 30 dias", texto)

    def test_data_futura_nao_gera_idade_negativa(self):
        futuro = _catalogo(updated_at="2027-01-01")
        self.assertEqual(
            cost_model.catalog_age_days(futuro, today=date(2026, 12, 4)), 0
        )


class TestValidacaoCatalogo(unittest.TestCase):
    def _dados(self, servicos=None, meta=None):
        meta_final = dict(META_BASE)
        if meta is not None:
            meta_final.update(meta)
        return {
            "meta": meta_final,
            "servico": servicos if servicos is not None else [_servico()],
        }

    def test_catalogo_valido(self):
        catalogo = cost_model.validate_catalog(self._dados(), origem="<teste>")
        self.assertEqual(len(catalogo.servicos), 1)
        self.assertEqual(catalogo.ativos(), catalogo.servicos)

    def test_catalogo_sem_meta_e_erro(self):
        with self.assertRaises(cost_model.CatalogError):
            cost_model.validate_catalog({"servico": [_servico()]})

    def test_updated_at_invalido_e_erro(self):
        with self.assertRaises(cost_model.CatalogError):
            cost_model.validate_catalog(
                self._dados(meta={"updated_at": "ontem"})
            )

    def test_unidade_desconhecida_e_erro(self):
        with self.assertRaises(cost_model.CatalogError) as ctx:
            cost_model.validate_catalog(
                self._dados([_servico(unidade="semana")])
            )
        self.assertIn("semana", str(ctx.exception))

    def test_preco_negativo_e_erro(self):
        with self.assertRaises(cost_model.CatalogError):
            cost_model.validate_catalog(self._dados([_servico(preco_usd=-1.0)]))

    def test_id_duplicado_e_erro(self):
        with self.assertRaises(cost_model.CatalogError) as ctx:
            cost_model.validate_catalog(
                self._dados(
                    [
                        _servico(id="dup", unidade="dia"),
                        _servico(id="dup", unidade="mes"),
                    ]
                )
            )
        self.assertIn("duplicado", str(ctx.exception))

    def test_servico_sem_campo_obrigatorio_e_erro(self):
        incompleto = _servico()
        del incompleto["notas"]
        with self.assertRaises(cost_model.CatalogError):
            cost_model.validate_catalog(self._dados([incompleto]))

    def test_catalogo_sem_servico_e_erro(self):
        with self.assertRaises(cost_model.CatalogError):
            cost_model.validate_catalog(self._dados(servicos=[]))

    def test_gratuito_com_preco_positivo_e_erro(self):
        with self.assertRaises(cost_model.CatalogError):
            cost_model.validate_catalog(
                self._dados([_servico(preco_usd=1.0, gratuito=True)])
            )


class TestCatalogoRealDoPacote(unittest.TestCase):
    """Garante que o catálogo publicado no pacote está válido e cobre a infra."""

    def test_seed_do_pacote_carrega_e_tem_infra_real(self):
        catalogo = cost_model.load_catalog(use_cache=False)
        self.assertGreaterEqual(len(catalogo.servicos), 13)
        self.assertEqual(len(catalogo.ativos()), len(catalogo.servicos))
        notas = "\n".join(s.notas for s in catalogo.servicos)
        descricoes = "\n".join(s.descricao for s in catalogo.servicos)
        self.assertIn("i-08ac800113348b28a", descricoes)
        self.assertIn("i-0f59a452c1f8d4331", descricoes)
        self.assertIn("db.t4g.micro", descricoes)
        self.assertIn("04/12/2026", notas)

        diario = cost_model.daily_usd(catalogo)
        self.assertAlmostEqual(
            cost_model.monthly_usd(catalogo),
            diario * cost_model.DAYS_PER_MONTH,
            places=6,
        )
        self.assertGreater(diario, 1.0)
        self.assertLess(diario, 2.0)

    def test_relatorio_do_comando_usa_palavra_estimativa(self):
        catalogo = cost_model.load_catalog(use_cache=False)
        relatorio = cost_model.format_cost_report(catalogo, today=date(2026, 12, 7))
        self.assertIn("Custos estimados", relatorio)
        self.assertIn("Estimativa", relatorio)
        self.assertIn("Não são valores faturados", relatorio)
        self.assertIn("Serviços ativos", relatorio)
        self.assertIn("US$", relatorio)
        self.assertIn("US$ 189,26", relatorio)
        self.assertIn("24/05/2027", relatorio)


class TestCli(unittest.TestCase):
    def _arquivo(self, diretorio: str, nome: str, conteudo: str) -> str:
        caminho = Path(diretorio) / nome
        caminho.write_text(conteudo, encoding="utf-8")
        return str(caminho)

    def _toml_valido(self) -> str:
        return (
            '[meta]\nupdated_at = "2026-12-04"\ncurrency = "USD"\n'
            'region = "us-east-2"\nbalance_usd = 0.0\nbalance_as_of = ""\n\n'
            "[[servico]]\n"
            'id = "svc"\ndescricao = "Serviço"\npreco_usd = 1.0\n'
            'unidade = "dia"\nquantidade = 1\nativo = true\n'
            'notas = "teste, 04/12/2026"\n'
        )

    def _toml_invalido(self) -> str:
        return (
            '[meta]\nupdated_at = "2026-12-04"\n\n'
            "[[servico]]\n"
            'id = "svc"\ndescricao = "Serviço"\npreco_usd = 1.0\n'
            'unidade = "dia"\nquantidade = 1\nativo = true\n'
            'notas = "teste"\n\n'
            "[[servico]]\n"
            'id = "svc"\ndescricao = "Duplicado"\npreco_usd = 1.0\n'
            'unidade = "mes"\nquantidade = 1\nativo = true\n'
            'notas = "teste"\n'
        )

    def test_check_ok_e_json(self):
        with tempfile.TemporaryDirectory() as diretorio:
            caminho = self._arquivo(diretorio, "custo.toml", self._toml_valido())
            with patch.dict(os.environ, {"SENTINEL_COST_CATALOG": caminho}):
                saida = io.StringIO()
                with contextlib.redirect_stdout(saida):
                    self.assertEqual(cost_model.main(["--check"]), 0)
                self.assertIn("OK: catálogo válido", saida.getvalue())

                saida = io.StringIO()
                with contextlib.redirect_stdout(saida):
                    self.assertEqual(cost_model.main(["--json"]), 0)
                snapshot = json.loads(saida.getvalue())
                self.assertAlmostEqual(snapshot["daily_usd"], 1.0, places=6)
                self.assertIn("servicos", snapshot)
                self.assertFalse(snapshot["balance"]["configured"])

    def test_check_invalido_sai_com_1(self):
        with tempfile.TemporaryDirectory() as diretorio:
            caminho = self._arquivo(diretorio, "ruim.toml", self._toml_invalido())
            with patch.dict(os.environ, {"SENTINEL_COST_CATALOG": caminho}):
                erro = io.StringIO()
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(erro):
                    self.assertEqual(cost_model.main(["--check"]), 1)
                self.assertIn("ERRO:", erro.getvalue())

    def test_sem_argumento_sai_com_2(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cost_model.main([]), 2)

    def test_catalogo_ausente_sai_com_1(self):
        with tempfile.TemporaryDirectory() as diretorio:
            caminho = str(Path(diretorio) / "nao-existe.toml")
            with patch.dict(os.environ, {"SENTINEL_COST_CATALOG": caminho}):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(cost_model.main(["--check"]), 1)


class TestFormatoRelatorio(unittest.TestCase):
    def test_secao_diaria_tem_linhas_esperadas(self):
        catalogo = _catalogo([_servico(preco_usd=1.293655, unidade="dia")])
        secao = cost_model.format_daily_report_section(catalogo, today=date(2026, 12, 4))
        texto = "\n".join(secao)
        self.assertEqual(secao[0], "💰 Custos estimados (catálogo de serviços):")
        self.assertIn("Gasto estimado: US$ 1,29/dia", texto)
        self.assertIn("US$ 39,33/mês", texto)
        self.assertIn("Catálogo atualizado há 0 dias", texto)
        self.assertNotIn("docs/CUSTOS-ESTIMADOS.md", texto)

    def test_catalogo_invalido_nao_quebra_a_secao(self):
        with tempfile.TemporaryDirectory() as diretorio:
            caminho = str(Path(diretorio) / "quebrado.toml")
            Path(caminho).write_text("[meta]\n", encoding="utf-8")
            with patch.dict(os.environ, {"SENTINEL_COST_CATALOG": caminho}):
                secao = cost_model.format_daily_report_section()
                texto = "\n".join(secao)
                self.assertIn("Catálogo inválido", texto)
                self.assertIn("cost_model --check", texto)

    def test_cache_por_mtime(self):
        with tempfile.TemporaryDirectory() as diretorio:
            caminho = Path(diretorio) / "cache.toml"
            caminho.write_text(
                '[meta]\nupdated_at = "2026-12-04"\n\n'
                "[[servico]]\n"
                'id = "svc"\ndescricao = "Serviço"\npreco_usd = 1.0\n'
                'unidade = "dia"\nquantidade = 1\nativo = true\n'
                'notas = "teste"\n',
                encoding="utf-8",
            )
            primeiro = cost_model.load_catalog(caminho)
            segundo = cost_model.load_catalog(caminho)
            self.assertIs(primeiro, segundo)  # cache por caminho + mtime

            conteudo_novo = caminho.read_text(encoding="utf-8").replace(
                'updated_at = "2026-12-04"', 'updated_at = "2026-12-05"'
            )
            caminho.write_text(conteudo_novo, encoding="utf-8")
            stat = caminho.stat()
            os.utime(caminho, (stat.st_atime + 10, stat.st_mtime + 10))
            terceiro = cost_model.load_catalog(caminho)
            self.assertEqual(terceiro.atualizado_em, date(2026, 12, 5))


if __name__ == "__main__":
    unittest.main()
