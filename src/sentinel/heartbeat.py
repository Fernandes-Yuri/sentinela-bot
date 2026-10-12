"""Coração do analisador — estado da última rodada, visível no relatório.

Motivo (DT-011): o atraso do analisador tinha de ficar visível — checkpoint
onde parou e quando a última rodada terminou. Depois (DT-013) vira aqui
também a contagem de erros, para banco fora do ar não passar por "rodada
vazia saudável".

Módulo próprio (e não estado dentro do analyzer) para não criar ciclo:
analyzer -> poller -> daily_report -> analyzer.
"""
from __future__ import annotations

from datetime import datetime, timezone

_ESTADO: dict = {
    # nunca | ok | parcial | erro
    "status": "nunca",
    "ultima_rodada": None,   # ISO (UTC) da última tentativa de rodada
    "checkpoint": None,      # {"ts": iso, "id": int} do cursor persistido
    "eventos": 0,            # vistos na última rodada
    "alertas": 0,            # gravados na última rodada
    "pendentes": 0,          # alertas ainda não entregues no Telegram
    "erro": "",
    "erros_consecutivos": 0,
    "erros_total": 0,
}


def _agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def registra_rodada(eventos: int, alertas: int, pendentes: int) -> None:
    """Rodada completa: busca, gravação e checkpoint sem falha."""
    _ESTADO.update(
        status="ok", ultima_rodada=_agora_iso(), eventos=eventos,
        alertas=alertas, pendentes=pendentes, erro="",
        erros_consecutivos=0,
    )


def registra_parcial(eventos: int, alertas: int, falhas: int) -> int:
    """Nem todo o alerta foi gravado: checkpoint NÃO avançou (DT-011).

    Falha de escrita é falha de banco — conta como erro consecutivo.
    Devolve a contagem para o alerta de cegueira.
    """
    _ESTADO.update(
        status="parcial", ultima_rodada=_agora_iso(), eventos=eventos,
        alertas=alertas, erro=f"{falhas} alerta(s) não gravado(s)",
        erros_consecutivos=_ESTADO["erros_consecutivos"] + 1,
        erros_total=_ESTADO["erros_total"] + 1,
    )
    return _ESTADO["erros_consecutivos"]


def registra_erro(msg: str) -> int:
    """Rodada falhou (banco fora do ar, etc). Devolve os consecutivos."""
    _ESTADO.update(
        status="erro", ultima_rodada=_agora_iso(), erro=str(msg)[:300],
        erros_consecutivos=_ESTADO["erros_consecutivos"] + 1,
        erros_total=_ESTADO["erros_total"] + 1,
    )
    return _ESTADO["erros_consecutivos"]


def checkpoint(ts: str, id_evento: int) -> None:
    """Anuncia o checkpoint recém-gravado pelo analisador."""
    _ESTADO["checkpoint"] = {"ts": ts, "id": int(id_evento)}


def atraso_s() -> int | None:
    """Segundos desde a última tentativa de rodada (None se nunca rodou)."""
    ult = _ESTADO.get("ultima_rodada")
    if not ult:
        return None
    desde = datetime.fromisoformat(ult)
    return max(0, int((datetime.now(timezone.utc) - desde).total_seconds()))


def resumo() -> dict:
    """Cópia do estado (testes e consumidores externos)."""
    return dict(_ESTADO)


def linha() -> str:
    """Uma linha para o relatório — nunca esconde um erro atrás de 'ok'."""
    if _ESTADO["status"] == "nunca":
        return "⚠️ analisador nunca rodou"
    atraso = atraso_s()
    ck = _ESTADO.get("checkpoint")
    ck_txt = f"checkpoint {ck['ts'][:19]} (id {ck['id']})" if ck else "sem checkpoint"
    if _ESTADO["status"] == "erro":
        return (
            f"❌ ERRO há {atraso}s — {_ESTADO['erro'][:80]} "
            f"({_ESTADO['erros_consecutivos']} seguidos, "
            f"{_ESTADO['erros_total']} total) · {ck_txt}"
        )
    if _ESTADO["status"] == "parcial":
        return (
            f"⚠️ PARCIAL há {atraso}s — {_ESTADO['erro']} "
            f"({_ESTADO['erros_consecutivos']} seguidos) · {ck_txt}"
        )
    pend = f" · {_ESTADO['pendentes']} alerta(s) aguardando entrega" \
        if _ESTADO.get("pendentes") else ""
    return (
        f"✅ ok, última rodada há {atraso}s · {_ESTADO['eventos']} evento(s), "
        f"{_ESTADO['alertas']} alerta(s){pend} · {ck_txt}"
    )
