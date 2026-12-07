"""Analisador de eventos e tráfego em tempo real — Sentinela Braga.

Executa a cada 60s inspecionando requisições recentes em `security_request_events`:
- Camada 1: Assinaturas de ataque conhecido (SQLi, path traversal, scans, UAs suspeitos)
- Camada 2: Desvios comportamentais (burst de requisições, picos de erro)
- Dispara sugestões de ação com botões interativos no Telegram via poller.suggest()

DT-011 — cursor e entrega (o que mudou e porquê):

- Cursor COMPOSTO (occurred_at, id) com ORDER BY coerente. Antes era
  `WHERE occurred_at > $1 ORDER BY occurred_at LIMIT 500` com o cursor
  parado no último timestamp: com mais de 500 eventos empatados no mesmo
  timestamp, o resto do empate era descartado para sempre (o `>` puro
  exclui quem tem ts == cursor).
- Checkpoint PERSISTIDO em disco (STATE_DIR/analyzer_cursor.json), no
  mesmo padrão do offset do Telegram. Antes o cursor vivia só em memória:
  um restart voltava para "agora - 5 min" e sumia com o buraco.
- O checkpoint só avança depois que TODOS os alertas da rodada foram
  GRAVADOS (proposta em sentinel_actions). A entrega no Telegram é outbox
  com retry (poller.reentregar_pendentes): cursor nunca corre na frente do
  que ainda não tem registro durável, e o que já foi confirmado não é
  reenviado.
- Falha de banco propaga como exceção. Antes virava `return []`, isto é,
  "rodada vazia saudável" — a visibilidade disso é DT-013.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg

from . import behavioral, config, heartbeat, poller, signatures

COOLDOWN_S = 900  # 15 minutos de cooldown por IP/motivo
_alert_history: dict[tuple[str, str], float] = {}

IGNORABLE_IPS = {"127.0.0.1", "::1", "localhost", "unknown", "-"}

JANELA_MIN = 5       # 1ª rodada sem checkpoint: últimos 5 minutos
LIMIT_PAGINA = 500   # eventos por consulta
MAX_PAGINAS = 10     # consultas por rodada (5000 eventos); o excedente
                     # segue na próxima rodada — sem perda, sem pressa

# Cursor composto persistido: {"ts": iso, "id": int}; None até o 1º checkpoint
_checkpoint: dict | None = None

_SQL_EVENTOS = """
    SELECT id, occurred_at, ip, route, method, status, duration_ms, signal, source
    FROM security_request_events
    WHERE (occurred_at, id) > ($1, $2)
    ORDER BY occurred_at ASC, id ASC
    LIMIT $3
"""


def should_alert(ip: str, motivo: str) -> bool:
    """Garante cooldown de 15 minutos e ignora IPs locais ou desconhecidos."""
    if ip in IGNORABLE_IPS:
        return False
    key = (ip, motivo)
    now = time.time()
    last = _alert_history.get(key, 0)
    if now - last < COOLDOWN_S:
        return False
    _alert_history[key] = now
    return True


def _checkpoint_path() -> Path:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    return config.STATE_DIR / "analyzer_cursor.json"


def carrega_checkpoint() -> dict | None:
    """Cursor persistido; None só antes da primeira rodada gravada."""
    global _checkpoint
    if _checkpoint is None:
        try:
            dados = json.loads(_checkpoint_path().read_text(encoding="utf-8"))
            if isinstance(dados, dict) and dados.get("ts") and dados.get("id") is not None:
                _checkpoint = {"ts": str(dados["ts"]), "id": int(dados["id"])}
        except (OSError, ValueError, TypeError):
            _checkpoint = None
    return dict(_checkpoint) if _checkpoint else None


def grava_checkpoint(ts: datetime, id_evento: int) -> dict:
    """Persiste o cursor — chamado SÓ depois de gravar todos os alertas."""
    global _checkpoint
    _checkpoint = {"ts": ts.isoformat(), "id": int(id_evento)}
    _checkpoint_path().write_text(json.dumps(_checkpoint), encoding="utf-8")
    heartbeat.checkpoint(_checkpoint["ts"], _checkpoint["id"])
    return dict(_checkpoint)


def limpa_checkpoint() -> None:
    """Estado de primeira execução (testes e recuperação)."""
    global _checkpoint
    _checkpoint = None
    try:
        _checkpoint_path().unlink()
    except OSError:
        pass


def _ponto_inicial(window_minutes: int) -> tuple[datetime, int]:
    """De onde a busca começa: do checkpoint, senão da janela recente.

    Com checkpoint, um restart retoma de onde parou (inclusive dias atrás)
    em vez de pular o buraco; sem checkpoint, janela de 5 min.
    """
    ck = carrega_checkpoint()
    if ck:
        return datetime.fromisoformat(ck["ts"]), ck["id"]
    return datetime.now(timezone.utc) - timedelta(minutes=window_minutes), -1


async def _pagina(conn, desde: tuple[datetime, int]) -> list[dict]:
    """Uma página com o cursor composto: (occurred_at, id) > desde."""
    rows = await conn.fetch(_SQL_EVENTOS, desde[0], desde[1], LIMIT_PAGINA)
    return [dict(r) for r in rows]


def avalia_eventos(events: list[dict]) -> list[dict]:
    """Camadas 1 e 2 — pura sobre a lista de eventos (sem banco, sem envio)."""
    findings: list[dict] = []

    # 1. Camada 1: Assinaturas estáticas em rotas
    for ev in events:
        ip = ev.get("ip") or "-"
        route = ev.get("route") or ""
        signal = ev.get("signal") or "normal"
        status = int(ev.get("status", 200))

        match = signatures.match_signature(route)
        if match:
            nivel, motivo = match
            if nivel in ("CRIT", "WARN") and should_alert(ip, motivo):
                findings.append({
                    "nivel": nivel,
                    "tipo": "ban_ip",
                    "alvo": ip,
                    "motivo": motivo,
                    "contexto": [
                        f"IP: {ip}",
                        f"Rota: {route} (HTTP {status})",
                        f"Sinal: {signal}",
                    ],
                })

        # Alertas para sinais críticos de segurança
        if signal in ("uid_mismatch", "forbidden_resource"):
            motivo = f"Sinal crítico: {signal} em {route}"
            if should_alert(ip, motivo):
                findings.append({
                    "nivel": "CRIT",
                    "tipo": "ban_ip",
                    "alvo": ip,
                    "motivo": motivo,
                    "contexto": [
                        f"IP: {ip}",
                        f"Rota: {route}",
                        f"Status: HTTP {status}",
                    ],
                })

    # 2. Camada 2: Análise comportamental em lote
    behavioral_findings = behavioral.score_window(events)
    for bf in behavioral_findings:
        ip = bf.get("ip") or "-"
        motivo = bf.get("motivo") or "comportamento anômalo"
        if should_alert(ip, motivo):
            findings.append({
                "nivel": bf.get("nivel", "WARN"),
                "tipo": "ban_ip",
                "alvo": ip,
                "motivo": motivo,
                "contexto": [
                    f"IP: {ip}",
                    f"Detecção: {motivo}",
                    f"Total requisições: {bf.get('n', 0)}",
                ],
            })

    return findings


async def check_recent_events(window_minutes: int = 5) -> dict:
    """Busca os eventos da rodada (cursor composto + páginas) e avalia.

    NÃO mexe no checkpoint — quem decide o avanço é process_and_notify,
    e só depois de gravar todos os alertas (DT-011).

    Falha de banco propaga (antes: `except Exception: return []`, que
    mascarava cegueira como rodada vazia — a visibilidade é DT-013).
    Sem SENTINEL_DATABASE_URL também propaga: sem banco o analisador está cego,
    não "vazio".
    """
    url = config.database_url()
    if not url:
        raise RuntimeError("sem SENTINEL_DATABASE_URL para o analisador")

    desde = _ponto_inicial(window_minutes)
    eventos: list[dict] = []
    cursor: tuple[datetime, int] | None = None

    conn = await asyncpg.connect(url, timeout=4.0)
    try:
        atual = desde
        while True:
            pagina = await _pagina(conn, atual)
            if not pagina:
                break
            eventos.extend(pagina)
            atual = (pagina[-1]["occurred_at"], int(pagina[-1]["id"]))
            cursor = atual
            # Empate de timestamp não corta a leitura: a próxima página
            # parte de (ts, id) do último lido e pega o resto do empate.
            if len(pagina) < LIMIT_PAGINA or len(eventos) >= LIMIT_PAGINA * MAX_PAGINAS:
                break
    finally:
        await conn.close()

    findings = avalia_eventos(eventos) if eventos else []
    return {"eventos": eventos, "findings": findings, "cursor": cursor}


async def process_and_notify() -> dict:
    """Uma rodada completa:

    1. busca com cursor composto (sem tocar no checkpoint);
    2. grava cada alerta como proposta durável (outbox);
    3. reentrega o que ficou pendente no Telegram;
    4. avança o checkpoint SÓ se tudo foi gravado — senão a próxima
       rodada refaz o lote, devolvendo ao cooldown apenas os alertas
       que falharam (os gravados não duplicam e seguem pelo outbox).
    """
    snapshot = dict(_alert_history)
    lote = await check_recent_events()
    findings = lote["findings"]

    gravados = 0
    nao_gravados: list[dict] = []
    for f in findings:
        ok = await poller.suggest(
            tipo=f["tipo"],
            alvo=f["alvo"],
            motivo=f["motivo"],
            contexto=f["contexto"],
        )
        if ok:
            gravados += 1
        else:
            nao_gravados.append(f)

    # Outbox: entrega pendências de rodadas anteriores. Nunca regrava —
    # só envia o que ainda está 'pendente' e confirma com marcar_entregue.
    fila = await poller.reentregar_pendentes()
    pendentes = max(0, fila["lidos"] - fila["entregues"])

    if nao_gravados:
        # Checkpoint fica onde estava. Só os alertas NÃO gravados voltam a
        # ficar elegíveis; os gravados mantêm o cooldown e chegam pelo retry.
        for f in nao_gravados:
            chave = (f["alvo"], f["motivo"])
            if chave not in snapshot:
                _alert_history.pop(chave, None)
        heartbeat.registra_parcial(len(lote["eventos"]), gravados, len(nao_gravados))
        return {
            "status": "parcial", "eventos": len(lote["eventos"]),
            "alertas": gravados, "falhas": len(nao_gravados),
            "entregues": fila["entregues"], "pendentes": pendentes,
        }

    if lote["cursor"] is not None:
        grava_checkpoint(*lote["cursor"])

    heartbeat.registra_rodada(len(lote["eventos"]), gravados, pendentes)
    return {
        "status": "ok", "eventos": len(lote["eventos"]),
        "alertas": gravados, "falhas": 0,
        "entregues": fila["entregues"], "pendentes": pendentes,
    }


async def analyzer_loop(interval_s: int = 60) -> None:
    """Loop contínuo que roda a cada 60s monitorando anomalias na API."""
    while True:
        try:
            await process_and_notify()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            heartbeat.registra_erro(str(exc))
        await asyncio.sleep(interval_s)
