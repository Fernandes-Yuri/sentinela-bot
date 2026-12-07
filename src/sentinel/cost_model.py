"""Custo diário estimado a partir de catálogo local — sem API de billing AWS.

O SCP da Organização nega ``billing:GetCredits``; em vez de depender de APIs de
faturamento, o Sentinela calcula o custo a partir de ``cost_catalog.toml``
(serviços realmente contratados) e, opcionalmente, acompanha saldo e burndown.

Os preços do catálogo são ESTIMATIVAS de tabela pública (AWS Pricing,
us-east-2); não são valores faturados. Ver ``docs/CUSTOS-ESTIMADOS.md``.

Aritmética (convenção documentada e testável):
- ``unidade = "hora"``: custo/dia = preço * 24 * quantidade
- ``unidade = "dia"`` : custo/dia = preço * quantidade
- ``unidade = "mes"`` : custo/mês = preço * quantidade
- 1 mês = 30,4 dias; portanto mensal = diário * 30,4.

CLI::

    PYTHONPATH=src python3 -m sentinel.cost_model --check
    PYTHONPATH=src python3 -m sentinel.cost_model --report
    PYTHONPATH=src python3 -m sentinel.cost_model --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

CATALOG_PATH = Path(__file__).with_name("cost_catalog.toml")

DAYS_PER_MONTH = 30.4
HOURS_PER_DAY = 24
CATALOG_MAX_AGE_DAYS = 30
UNIDADES = ("hora", "dia", "mes")
_CAMPOS_SERVICO = ("id", "descricao", "preco_usd", "unidade", "quantidade", "ativo", "notas")
_ENV_CATALOGO = "SENTINEL_COST_CATALOG"
_ENV_SALDO = "SENTINEL_AWS_BALANCE_USD"
_ENV_SALDO_DESDE = "SENTINEL_AWS_BALANCE_AS_OF"
_ENV_SALDO_EXPIRA = "SENTINEL_AWS_BALANCE_EXPIRES_AT"

_DOC = "docs/CUSTOS-ESTIMADOS.md"
_TZ_BRT = timezone(timedelta(hours=-3))


class CatalogError(ValueError):
    """Catálogo de custos ausente, ilegível ou fora do contrato exigido."""


@dataclass(frozen=True)
class Servico:
    """Um serviço contratado (ou de plano gratuito) do catálogo."""

    id: str
    descricao: str
    preco_usd: float
    unidade: str
    quantidade: float
    ativo: bool
    notas: str
    gratuito: bool = False


@dataclass(frozen=True)
class Catalogo:
    """Catálogo validado, pronto para o cálculo de custos."""

    atualizado_em: date
    moeda: str
    regiao: str
    saldo_usd: float
    saldo_desde: date | None
    servicos: tuple[Servico, ...]
    origem: str = "<memória>"
    saldo_expira_em: date | None = None

    def ativos(self) -> tuple[Servico, ...]:
        return tuple(s for s in self.servicos if s.ativo)


# ---------------------------------------------------------------------------
# Leitura e validação
# ---------------------------------------------------------------------------


def catalog_path(path: str | Path | None = None) -> Path:
    """Resolve o caminho do catálogo (argumento > env > pacote)."""
    if path is not None:
        return Path(path)
    env_path = os.environ.get(_ENV_CATALOGO, "").strip()
    return Path(env_path) if env_path else CATALOG_PATH


def _parse_data(valor: Any, campo: str) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, str) and valor.strip():
        try:
            return date.fromisoformat(valor.strip())
        except ValueError as e:
            raise CatalogError(
                f"Catálogo inválido: campo '{campo}' deve ser uma data ISO AAAA-MM-DD "
                f"(recebido {valor!r})."
            ) from e
    raise CatalogError(
        f"Catálogo inválido: campo '{campo}' deve ser uma data ISO AAAA-MM-DD "
        f"(recebido {valor!r})."
    )


def _parse_numero(valor: Any, campo: str) -> float:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise CatalogError(
            f"Catálogo inválido: campo '{campo}' deve ser numérico (recebido {valor!r})."
        )
    return float(valor)


def _parse_bool(valor: Any, campo: str) -> bool:
    if not isinstance(valor, bool):
        raise CatalogError(
            f"Catálogo inválido: campo '{campo}' deve ser booleano true/false "
            f"(recebido {valor!r})."
        )
    return valor


def _parse_servico(bruto: Any, indice: int) -> Servico:
    if not isinstance(bruto, dict):
        raise CatalogError(f"Catálogo inválido: [[servico]] #{indice} não é uma tabela TOML.")
    faltando = [campo for campo in _CAMPOS_SERVICO if campo not in bruto]
    if faltando:
        sid = bruto.get("id", "?")
        raise CatalogError(
            f"Catálogo inválido: [[servico]] #{indice} (id={sid!r}) sem os campos "
            f"obrigatórios: {', '.join(faltando)}."
        )

    sid = str(bruto["id"]).strip()
    if not sid:
        raise CatalogError(f"Catálogo inválido: [[servico]] #{indice} com 'id' vazio.")
    descricao = str(bruto["descricao"]).strip()
    if not descricao:
        raise CatalogError(f"Catálogo inválido: serviço '{sid}' com 'descricao' vazia.")
    notas = str(bruto["notas"]).strip()
    if not notas:
        raise CatalogError(
            f"Catálogo inválido: serviço '{sid}' sem 'notas' (fonte do preço + data da revisão)."
        )

    unidade = str(bruto["unidade"]).strip().lower()
    if unidade not in UNIDADES:
        raise CatalogError(
            f"Catálogo inválido: serviço '{sid}' com unidade {unidade!r} desconhecida; "
            f"use uma de: {', '.join(UNIDADES)}."
        )

    preco = _parse_numero(bruto["preco_usd"], f"servico '{sid}'.preco_usd")
    if preco < 0:
        raise CatalogError(
            f"Catálogo inválido: serviço '{sid}' com preco_usd negativo ({preco}); "
            "o preço deve ser >= 0."
        )
    gratuito = _parse_bool(bruto.get("gratuito", False), f"servico '{sid}'.gratuito")
    if gratuito and preco != 0:
        raise CatalogError(
            f"Catálogo inválido: serviço '{sid}' com gratuito = true exige preco_usd = 0.0 "
            f"(recebido {preco})."
        )
    if preco == 0 and not gratuito:
        raise CatalogError(
            f"Catálogo inválido: serviço '{sid}' com preco_usd = 0.0 sem gratuito = true. "
            "Para preço zero use 'gratuito = true'; caso contrário informe o preço estimado."
        )

    quantidade = _parse_numero(bruto["quantidade"], f"servico '{sid}'.quantidade")
    if quantidade < 0:
        raise CatalogError(
            f"Catálogo inválido: serviço '{sid}' com quantidade negativa ({quantidade})."
        )

    ativo = _parse_bool(bruto["ativo"], f"servico '{sid}'.ativo")
    return Servico(
        id=sid,
        descricao=descricao,
        preco_usd=preco,
        unidade=unidade,
        quantidade=quantidade,
        ativo=ativo,
        notas=notas,
        gratuito=gratuito,
    )


def validate_catalog(dados: Any, origem: str = "<memória>") -> Catalogo:
    """Valida o dicionário TOML e devolve um :class:`Catalogo` imutável.

    Levanta :class:`CatalogError` com mensagem clara (pt-BR) para: ``[meta]``
    ausente, ``updated_at`` inválido, unidade desconhecida, preço negativo ou
    zero sem ``gratuito = true``, id duplicado e serviço sem os campos
    obrigatórios.
    """
    if not isinstance(dados, dict):
        raise CatalogError(f"Catálogo inválido ({origem}): a raiz deve ser uma tabela TOML.")
    meta = dados.get("meta")
    if not isinstance(meta, dict):
        raise CatalogError(f"Catálogo inválido ({origem}): falta a tabela [meta].")
    if "updated_at" not in meta:
        raise CatalogError(
            f"Catálogo inválido ({origem}): [meta] sem 'updated_at' "
            "(data ISO da última revisão dos preços)."
        )

    atualizado_em = _parse_data(meta["updated_at"], "meta.updated_at")
    moeda = str(meta.get("currency", "USD")).strip().upper() or "USD"
    regiao = str(meta.get("region", "")).strip()

    saldo_usd = _parse_numero(meta.get("balance_usd", 0.0), "meta.balance_usd")
    if saldo_usd < 0:
        raise CatalogError(
            f"Catálogo inválido ({origem}): meta.balance_usd negativo ({saldo_usd})."
        )
    saldo_desde_bruto = meta.get("balance_as_of", "")
    saldo_desde: date | None = None
    if saldo_desde_bruto not in (None, ""):
        saldo_desde = _parse_data(saldo_desde_bruto, "meta.balance_as_of")
    saldo_expira_bruto = meta.get("balance_expires_at", "")
    saldo_expira_em: date | None = None
    if saldo_expira_bruto not in (None, ""):
        saldo_expira_em = _parse_data(saldo_expira_bruto, "meta.balance_expires_at")

    servicos_brutos = dados.get("servico", [])
    if not isinstance(servicos_brutos, list):
        raise CatalogError(f"Catálogo inválido ({origem}): 'servico' deve ser uma lista [[servico]].")
    if not servicos_brutos:
        raise CatalogError(
            f"Catálogo inválido ({origem}): nenhum [[servico]] cadastrado; "
            "o catálogo precisa listar os serviços em uso."
        )

    vistos: set[str] = set()
    servicos: list[Servico] = []
    for indice, bruto in enumerate(servicos_brutos, start=1):
        servico = _parse_servico(bruto, indice)
        if servico.id in vistos:
            raise CatalogError(
                f"Catálogo inválido ({origem}): id duplicado {servico.id!r} "
                "— cada serviço deve ter id único."
            )
        vistos.add(servico.id)
        servicos.append(servico)

    return Catalogo(
        atualizado_em=atualizado_em,
        moeda=moeda,
        regiao=regiao,
        saldo_usd=saldo_usd,
        saldo_desde=saldo_desde,
        servicos=tuple(servicos),
        origem=str(origem),
        saldo_expira_em=saldo_expira_em,
    )


_CACHE: dict[str, tuple[float, Catalogo]] = {}


def load_catalog(path: str | Path | None = None, *, use_cache: bool = True) -> Catalogo:
    """Carrega e valida o catálogo; cacheia por caminho + mtime."""
    alvo = catalog_path(path)
    try:
        mtime = alvo.stat().st_mtime
    except FileNotFoundError as e:
        raise CatalogError(
            f"Catálogo de custos não encontrado: {alvo}. "
            f"Restaurar de src/sentinel/cost_catalog.toml ou ajustar {_ENV_CATALOGO}."
        ) from e
    except OSError as e:
        raise CatalogError(f"Catálogo de custos ilegível ({alvo}): {e}") from e

    chave = str(alvo.resolve())
    if use_cache:
        cacheado = _CACHE.get(chave)
        if cacheado is not None and cacheado[0] == mtime:
            return cacheado[1]

    try:
        texto = alvo.read_text(encoding="utf-8")
        dados = tomllib.loads(texto)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise CatalogError(f"Falha ao ler o catálogo {alvo}: {e}") from e

    catalogo = validate_catalog(dados, origem=str(alvo))
    if use_cache:
        _CACHE[chave] = (mtime, catalogo)
    return catalogo


def limpar_cache() -> None:
    """Limpa o cache de catálogo (útil em testes e depois de editar no processo)."""
    _CACHE.clear()


# ---------------------------------------------------------------------------
# Aritmética de custos
# ---------------------------------------------------------------------------


def servico_daily_usd(servico: Servico) -> float:
    """Custo diário estimado do serviço, zero se inativo ou gratuito."""
    if not servico.ativo or servico.preco_usd == 0:
        return 0.0
    if servico.unidade == "hora":
        return servico.preco_usd * HOURS_PER_DAY * servico.quantidade
    if servico.unidade == "dia":
        return servico.preco_usd * servico.quantidade
    return servico.preco_usd * servico.quantidade / DAYS_PER_MONTH


def servico_monthly_usd(servico: Servico) -> float:
    """Custo mensal estimado do serviço (convenção de 30,4 dias)."""
    if not servico.ativo or servico.preco_usd == 0:
        return 0.0
    if servico.unidade == "hora":
        return (
            servico.preco_usd
            * HOURS_PER_DAY
            * DAYS_PER_MONTH
            * servico.quantidade
        )
    if servico.unidade == "dia":
        return servico.preco_usd * DAYS_PER_MONTH * servico.quantidade
    return servico.preco_usd * servico.quantidade


def daily_usd(catalogo: Catalogo) -> float:
    """Custo diário estimado somando os serviços ativos do catálogo."""
    return sum(servico_daily_usd(s) for s in catalogo.servicos)


def monthly_usd(catalogo: Catalogo) -> float:
    """Custo mensal estimado somando os serviços ativos do catálogo."""
    return sum(servico_monthly_usd(s) for s in catalogo.servicos)


def catalog_age_days(catalogo: Catalogo, today: date | None = None) -> int:
    """Quantos dias desde a última revisão do catálogo (0 se data futura)."""
    hoje = today or date.today()
    return max(0, (hoje - catalogo.atualizado_em).days)


# ---------------------------------------------------------------------------
# Saldo e burndown
# ---------------------------------------------------------------------------


def balance_info(catalogo: Catalogo) -> dict:
    """Saldo configurado no catálogo, sobrescrevível pelo ambiente.

    ``SENTINEL_AWS_BALANCE_USD`` sobrepõe ``[meta].balance_usd`` e
    ``SENTINEL_AWS_BALANCE_AS_OF`` sobrepõe ``[meta].balance_as_of`` — assim o
    saldo pode ser atualizado na EC2 sem editar o arquivo.
    """
    saldo = catalogo.saldo_usd
    desde = catalogo.saldo_desde
    expira_em = catalogo.saldo_expira_em
    fonte = "catálogo"

    env_saldo = os.environ.get(_ENV_SALDO, "").strip()
    if env_saldo:
        try:
            saldo = _parse_numero(float(env_saldo.replace(",", ".")), _ENV_SALDO)
        except ValueError as e:
            raise CatalogError(
                f"{_ENV_SALDO} inválido ({env_saldo!r}): informe um valor numérico em US$."
            ) from e
        if saldo < 0:
            raise CatalogError(f"{_ENV_SALDO} inválido ({env_saldo!r}): não pode ser negativo.")
        fonte = "ambiente"

    env_desde = os.environ.get(_ENV_SALDO_DESDE, "").strip()
    if env_desde:
        desde = _parse_data(env_desde, _ENV_SALDO_DESDE)
        fonte = "ambiente"

    env_expira = os.environ.get(_ENV_SALDO_EXPIRA, "").strip()
    if env_expira:
        expira_em = _parse_data(env_expira, _ENV_SALDO_EXPIRA)
        fonte = "ambiente"

    return {
        "configured": saldo > 0,
        "balance_usd": saldo,
        "balance_as_of": desde,
        "balance_expires_at": expira_em,
        "source": fonte,
    }


def burndown(catalogo: Catalogo, today: date | None = None) -> dict:
    """Queima do saldo a partir da data de referência.

    ``spent_since_as_of`` = custo diário estimado * dias decorridos;
    ``remaining`` = saldo - gasto; ``days_left`` = dias inteiros de autonomia.
    Tudo calculado a partir do catálogo — sem consultar a AWS.
    """
    info = balance_info(catalogo)
    diario = daily_usd(catalogo)
    hoje = today or date.today()

    resultado: dict[str, Any] = {
        "configured": info["configured"],
        "balance_usd": info["balance_usd"],
        "balance_as_of": info["balance_as_of"],
        "balance_expires_at": info["balance_expires_at"],
        "days_until_expiry": (
            max(0, (info["balance_expires_at"] - hoje).days)
            if info["balance_expires_at"] is not None
            else None
        ),
        "daily_avg": diario,
        "days_elapsed": None,
        "spent_since_as_of": None,
        "remaining": None,
        "days_left": None,
        "source": info["source"],
    }
    if not info["configured"]:
        return resultado
    if info["balance_as_of"] is None:
        # Saldo informado sem data: mostra o saldo, mas não há burndown confiável.
        resultado["remaining"] = info["balance_usd"]
        return resultado

    dias_decorridos = max(0, (hoje - info["balance_as_of"]).days)
    gasto = diario * dias_decorridos
    restante = info["balance_usd"] - gasto
    dias_restantes = int(restante / diario) if diario > 0 and restante > 0 else 0

    resultado.update(
        days_elapsed=dias_decorridos,
        spent_since_as_of=gasto,
        remaining=restante,
        days_left=dias_restantes,
    )
    return resultado


# ---------------------------------------------------------------------------
# Formatação pt-BR
# ---------------------------------------------------------------------------


def _usd(valor: float) -> str:
    """Formata US$ no padrão pt-BR (1.234,56)."""
    texto = f"{valor:,.2f}"
    return "US$ " + texto.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _data_br(valor: date) -> str:
    return valor.strftime("%d/%m/%Y")


def _cabecalho_custos() -> str:
    return "💰 Custos estimados (catálogo de serviços):"


def _linhas_secao(catalogo: Catalogo, today: date | None = None) -> list[str]:
    hoje = today or date.today()
    diario = daily_usd(catalogo)
    mensal = monthly_usd(catalogo)
    idade = catalog_age_days(catalogo, hoje)

    linhas = [
        _cabecalho_custos(),
        f"• Gasto estimado: {_usd(diario)}/dia · {_usd(mensal)}/mês",
    ]

    info = balance_info(catalogo)
    if info["configured"] and info["balance_as_of"] is not None:
        queima = burndown(catalogo, today=hoje)
        restante = max(0.0, queima["remaining"])
        partes = [
            f"• Créditos: {_usd(restante)} est."
            if queima["days_elapsed"] > 0
            else f"• Créditos: {_usd(info['balance_usd'])}",
            f"(ref. {_data_br(info['balance_as_of'])})",
            f"· autonomia ~{queima['days_left']} dias",
        ]
        if info["balance_expires_at"] is not None:
            partes.append(
                f"· expira {_data_br(info['balance_expires_at'])} ({queima['days_until_expiry']}d)"
            )
        linhas.append(" ".join(partes))
    elif info["configured"]:
        linhas.append(
            f"• Saldo: {_usd(info['balance_usd'])} "
            "· autonomia indisponível (preencha balance_as_of)"
        )
    else:
        linhas.append("• Saldo não configurado — preencha [meta] em cost_catalog.toml")

    linhas.append(f"• Catálogo atualizado há {idade} dias (ver {_DOC})")
    if idade > CATALOG_MAX_AGE_DAYS:
        linhas.append(
            f"• ⚠️ Catálogo com mais de {CATALOG_MAX_AGE_DAYS} dias — "
            f"revise os preços e atualize [meta].updated_at em cost_catalog.toml"
        )
    return linhas


def format_daily_report_section(
    catalogo: Catalogo | None = None, today: date | None = None
) -> list[str]:
    """Linhas do bloco de custos para o relatório diário (nunca levanta erro)."""
    try:
        cat = catalogo or load_catalog()
        return _linhas_secao(cat, today)
    except CatalogError as e:
        mensagem = str(e)
        if len(mensagem) > 180:
            mensagem = mensagem[:177] + "..."
        return [
            _cabecalho_custos(),
            f"• ⚠️ Catálogo inválido: {mensagem}",
            f"• Corrija src/sentinel/cost_catalog.toml e valide com: "
            f"PYTHONPATH=src python3 -m sentinel.cost_model --check",
        ]


def _corpo_relatorio(catalogo: Catalogo, today: date | None = None) -> str:
    hoje = today or date.today()
    agora_brt = datetime.now(timezone.utc).astimezone(_TZ_BRT).strftime("%d/%m/%Y %H:%M BRT")

    linhas = [
        "💰 Custos estimados — Sentinela Braga",
        f"🕒 {agora_brt}",
        "",
        *_linhas_secao(catalogo, hoje),
        "",
        f"📋 Serviços ativos ({len(catalogo.ativos())}):",
    ]
    for servico in catalogo.ativos():
        if servico.gratuito or servico.preco_usd == 0:
            linhas.append(f"• {servico.descricao}: gratuito (US$ 0,00)")
        else:
            linhas.append(
                f"• {servico.descricao}: {_usd(servico_daily_usd(servico))}/dia"
            )

    linhas.extend(
        [
            "",
            f"ℹ️ Estimativa por catálogo local ({catalogo.regiao or 'região não informada'}, "
            f"revisado em {_data_br(catalogo.atualizado_em)}). Não são valores faturados.",
            f"ℹ️ Mantenha o catálogo em dia ao contratar/alterar/encerrar serviços — ver {_DOC}.",
        ]
    )
    return "\n".join(linhas)


def format_cost_report(
    catalogo: Catalogo | None = None, today: date | None = None
) -> str:
    """Texto completo do comando /saldo,/custos,/gastos (nunca levanta erro)."""
    try:
        cat = catalogo or load_catalog()
        return _corpo_relatorio(cat, today)
    except CatalogError as e:
        return "\n".join(
            [
                "💰 Custos estimados — Sentinela Braga",
                "",
                f"⚠️ Catálogo de custos inválido: {e}",
                "",
                "Corrija src/sentinel/cost_catalog.toml e valide com:",
                "PYTHONPATH=src python3 -m sentinel.cost_model --check",
            ]
        )


# ---------------------------------------------------------------------------
# Snapshot JSON e CLI
# ---------------------------------------------------------------------------


def snapshot(catalogo: Catalogo, today: date | None = None) -> dict:
    """Representação serializável (JSON) do estado de custos."""
    hoje = today or date.today()
    diario = daily_usd(catalogo)
    queima = burndown(catalogo, today=hoje)
    return {
        "meta": {
            "updated_at": catalogo.atualizado_em.isoformat(),
            "age_days": catalog_age_days(catalogo, hoje),
            "currency": catalogo.moeda,
            "region": catalogo.regiao,
            "origem": catalogo.origem,
        },
        "daily_usd": round(diario, 6),
        "monthly_usd": round(monthly_usd(catalogo), 6),
        "balance": {
            "configured": queima["configured"],
            "balance_usd": queima["balance_usd"],
            "balance_as_of": (
                queima["balance_as_of"].isoformat() if queima["balance_as_of"] else None
            ),
            "balance_expires_at": (
                queima["balance_expires_at"].isoformat()
                if queima["balance_expires_at"]
                else None
            ),
            "days_until_expiry": queima["days_until_expiry"],
            "source": queima["source"],
        },
        "burndown": {
            "days_elapsed": queima["days_elapsed"],
            "spent_since_as_of": (
                round(queima["spent_since_as_of"], 6)
                if queima["spent_since_as_of"] is not None
                else None
            ),
            "remaining": (
                round(queima["remaining"], 6) if queima["remaining"] is not None else None
            ),
            "days_left": queima["days_left"],
        },
        "servicos": [
            {
                "id": s.id,
                "descricao": s.descricao,
                "ativo": s.ativo,
                "gratuito": s.gratuito,
                "preco_usd": s.preco_usd,
                "unidade": s.unidade,
                "quantidade": s.quantidade,
                "daily_usd": round(servico_daily_usd(s), 6),
                "monthly_usd": round(servico_monthly_usd(s), 6),
                "notas": s.notas,
            }
            for s in catalogo.servicos
        ],
    }


def main(argv: list[str] | None = None) -> int:
    """CLI de validação/relatório. Códigos: 0 ok, 1 catálogo inválido, 2 uso."""
    parser = argparse.ArgumentParser(
        prog="python -m sentinel.cost_model",
        description="Custo estimado do Sentinela a partir do catálogo local (sem API de billing).",
    )
    grupo = parser.add_mutually_exclusive_group()
    grupo.add_argument("--check", action="store_true", help="valida o catálogo (exit 0 ok / 1 erro)")
    grupo.add_argument("--report", action="store_true", help="imprime o relatório pt-BR do /custos")
    grupo.add_argument("--json", action="store_true", help="imprime o snapshot em JSON")
    args = parser.parse_args(argv)

    if not any((args.check, args.report, args.json)):
        parser.print_help()
        return 2

    try:
        if args.check:
            catalogo = load_catalog(use_cache=False)
            diario = daily_usd(catalogo)
            mensal = monthly_usd(catalogo)
            print(
                f"OK: catálogo válido — {len(catalogo.servicos)} serviços "
                f"({len(catalogo.ativos())} ativos), atualizado em "
                f"{catalogo.atualizado_em.isoformat()} "
                f"(há {catalog_age_days(catalogo)} dias) — "
                f"{_usd(diario)}/dia · {_usd(mensal)}/mês"
            )
            return 0
        if args.report:
            catalogo = load_catalog()
            print(_corpo_relatorio(catalogo))
            return 0
        catalogo = load_catalog()
        print(json.dumps(snapshot(catalogo), ensure_ascii=False, indent=2))
        return 0
    except CatalogError as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
