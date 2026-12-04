"""Plano de controle — polling no Telegram com whitelist e botões de uso único.

Regras duras:
- Só OWNER_CHAT_ID manda; estranho é ignorado em silêncio + gera WARN.
- Botão vale 1 vez e expira (claim atômico no banco).
- totp (DT-009): 1º toque pede código em reply; o reply é vinculado à proposta
  pela mensagem (totp_state), código válido executa; totp_duplo exige 2º toque
  com claim próprio. Replay, prazo vencido e reply de outra mensagem não executam.
- Comandos /status e /resumo geram relatório consolidado instantaneamente.
- Nenhum segredo em log; falha de executor vira 'falhou' auditado, nunca crash.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import backup_audit, catalog, config, cost_model, daily_report, host, notifier, store, totp_state
from .totp import TotpGate

API = "https://api.telegram.org/bot{token}/{method}"
POLL_TIMEOUT = 30
_gate = TotpGate(max_errors=config.TOTP_MAX_ERRORS, lock_s=config.TOTP_LOCK_S)


def _offset_path() -> str:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    return str(config.STATE_DIR / "tg_offset")


def load_offset() -> int:
    try:
        return int(open(_offset_path()).read().strip() or 0)
    except (FileNotFoundError, ValueError):
        return 0


def save_offset(offset: int) -> None:
    p = Path(_offset_path())
    tmp = p.with_suffix(".tmp")
    tmp.write_text(str(offset), encoding="utf-8")
    os.replace(tmp, p)


async def _api(client: httpx.AsyncClient, method: str, **params):  # type: ignore[no-untyped-def]
    r = await client.post(API.format(token=config.BOT_TOKEN, method=method),
                          json=params, timeout=POLL_TIMEOUT + 10)
    r.raise_for_status()
    return r.json()


async def send_text(chat: str, text: str, buttons: list[dict] | None = None) -> int | None:
    """Envia e devolve o message_id (DT-009 precisa para vincular o reply à proposta)."""
    async with httpx.AsyncClient() as client:
        payload: dict = {"chat_id": chat, "text": text, "disable_web_page_preview": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": [buttons]}
        resp = await _api(client, "sendMessage", **payload)
    try:
        return resp["result"]["message_id"]
    except (KeyError, TypeError):
        return None


def route_message(msg: dict) -> str:
    """Classificação pura (testável): dono, totp-reply, status_cmd, help_cmd ou estranho."""
    chat = str(msg.get("chat", {}).get("id", ""))
    if chat != config.OWNER_CHAT_ID:
        return "estranho"
    reply = msg.get("reply_to_message") or {}
    if "TOTP" in (reply.get("text") or "") and (msg.get("text") or "").strip():
        return "totp_reply"

    text = (msg.get("text") or "").strip().lower()
    if text in ("/status", "status", "/resumo", "resumo"):
        return "status_cmd"
    if text in ("/saldo", "saldo", "/custos", "custos", "/gastos", "gastos"):
        return "cost_cmd"
    if text in ("/backup", "backup", "/backups", "backups"):
        return "backup_cmd"
    if text in ("/help", "help", "/ajuda", "ajuda", "/start", "start"):
        return "help_cmd"

    return "dono"


async def on_callback(query: dict) -> None:
    chat = str(query.get("message", {}).get("chat", {}).get("id", ""))
    data = json.loads(query.get("data", "{}"))
    async with httpx.AsyncClient() as client:
        await _api(client, "answerCallbackQuery",
                   callback_query_id=query["id"], text="processando…")
    if chat != config.OWNER_CHAT_ID:
        await send_text(config.OWNER_CHAT_ID,
                        f"⚠️ WARN — Sentinela Braga\n\nDesconhecido cutucou o bot (chat {chat}). Ignorado.")
        return
    nonce = data.get("nonce", "")
    if data.get("segundo"):
        # DT-009: segundo aceite do totp_duplo — claim único e auditado.
        action = await store.claim_segundo_aceite(nonce)
        if not action:
            await send_text(chat, "Confirmação expirada, já usada ou cancelada. Sem efeito.")
            return
        totp_state.remover(nonce)
        await execute(action, nonce, chat)
        return
    action = await store.claim(nonce)
    if not action:
        await send_text(chat, "Botão expirado ou já usado. Sem efeito.")
        return
    spec = catalog.ACTIONS[action["tipo"]]
    if spec["nivel"] in ("totp", "totp_duplo"):
        await store.set_status(nonce, "aguardando_totp")
        mensagem_id = await send_text(
            chat,
            f"🔐 TOTP — {spec['titulo']}\n\nResponda esta mensagem com o código de 6 dígitos "
            f"({config.TOTP_WINDOW_S} s). Alvo: {action['alvo']}")
        # DT-009: o vínculo mensagem -> proposta é o que faz o reply chegar no
        # lugar certo e sobrevive a restart.
        totp_state.registrar(nonce, action["tipo"], action["alvo"], spec["nivel"],
                             chat, mensagem_id, config.TOTP_WINDOW_S)
        return
    await execute(action, nonce, chat)


async def on_totp_reply(msg: dict) -> None:
    """DT-009: resolve o reply de TOTP contra a proposta vinculada à mensagem.

    Código válido executa (totp) ou pede o segundo aceite (totp_duplo).
    Código inválido, reply de outra mensagem, prazo vencido ou proposta já
    consumida (replay) nunca executam — cada camada tem sua negação.
    """
    reply = msg.get("reply_to_message") or {}
    estado = totp_state.por_mensagem(reply.get("message_id"))
    if not estado:
        await send_text(config.OWNER_CHAT_ID,
                        "⛔ TOTP negado — nenhuma proposta aguardando código vinculada a essa mensagem.")
        return
    if totp_state.expirado(estado):
        await store.set_status(estado["nonce"], "expirada")
        totp_state.remover(estado["nonce"])
        await send_text(config.OWNER_CHAT_ID,
                        f"⛔ TOTP negado — o prazo de {config.TOTP_WINDOW_S} s dessa proposta expirou.")
        return
    ok, why = _gate.verify(config.TOTP_SECRET, msg.get("text", ""))
    if not ok:
        await send_text(config.OWNER_CHAT_ID, f"⛔ TOTP negado — {why}")
        return
    action = await store.claim_totp(estado["nonce"])
    if not action:
        # replay de reply já consumido ou proposta expirada/cancelada no meio do caminho
        totp_state.remover(estado["nonce"])
        await send_text(config.OWNER_CHAT_ID,
                        "⛔ TOTP negado — proposta já executada, expirada ou cancelada.")
        return
    spec = catalog.ACTIONS[action["tipo"]]
    if spec["nivel"] == "totp_duplo":
        # Segundo aceite vinculado: novo botão, execução só no callback dele.
        await store.set_status(estado["nonce"], "aguardando_segundo_aceite")
        mensagem_id = await send_text(
            config.OWNER_CHAT_ID,
            f"✅ Código válido — {spec['titulo']}\n\nNível totp_duplo: toque novamente "
            f"para confirmar a execução. Alvo: {action['alvo']}",
            buttons=[{"text": "🔴 Confirmar execução",
                      "callback_data": json.dumps({"nonce": estado["nonce"], "segundo": True})}])
        totp_state.registrar(estado["nonce"], action["tipo"], action["alvo"],
                             spec["nivel"], config.OWNER_CHAT_ID, mensagem_id,
                             config.TOTP_WINDOW_S, totp_state.ETAPA_SEGUNDO)
        return
    totp_state.remover(estado["nonce"])
    await execute(action, estado["nonce"], config.OWNER_CHAT_ID)


EXECUTORS = {
    "ban_ip": lambda alvo: store.ban_ip(alvo, "aprovado no chat"),
    "unban_ip": lambda alvo: store.unban_ip(alvo),
    "restart_gateway": lambda alvo: host.restart_gateway(),
    "isolate": lambda alvo: host.isolate(),
    "reopen": lambda alvo: host.reopen(),
    "stop_instance": lambda alvo: host.stop_instance(),
}


async def execute(action: dict, nonce: str, chat: str) -> None:
    fn = EXECUTORS[action["tipo"]]
    res = fn(action["alvo"])
    if asyncio.iscoroutine(res):
        res = await res
    await store.set_status(nonce, "executada" if "falh" not in res else "falhou", str(res))
    await send_text(chat, f"✅ {catalog.ACTIONS[action['tipo']]['titulo']}\n\n• Alvo: {action['alvo']}\n• {res}")


async def _entrega(nonce: str, payload: dict) -> None:
    """Manda o alerta informativo no Telegram e confirma a entrega no registro (modo mensageiro).

    Só depois do envio funcionar é que marcar_entregue roda — se o envio
    falhar, o alerta continua 'pendente' e o outbox tenta de novo.
    """
    spec = catalog.ACTIONS.get(payload["tipo"], {})
    titulo = spec.get("titulo", f"Detecção: {payload['tipo']}")
    nivel = payload.get("nivel", "WARN")
    texto = notifier.format_alert(
        nivel=nivel,
        titulo=titulo,
        quando=time.strftime("%d/%m %H:%M"),
        linhas=payload["contexto"],
        acao="Alerta informativo automático (modo mensageiro)",
    )
    # Modo mensageiro puro: sem botões de inline keyboard
    await send_text(config.OWNER_CHAT_ID, texto)
    await store.marcar_entregue(nonce)


async def suggest(tipo: str, alvo: str, motivo: str, contexto: list[str]) -> bool:
    """Publica alerta informativo no Telegram (modo mensageiro). True = gravado.

    DT-011: gravar é obrigatório (é o que segura o cursor); entregar pode
    falhar sem perder o alerta — ele fica 'pendente' e o retry acontece em
    reentregar_pendentes(). Falha de gravação devolve False e o analisador
    não avança o checkpoint.
    """
    spec = catalog.ACTIONS.get(tipo, {"expira_min": 15, "nivel": "toque"})
    nivel = "CRIT" if any("CRIT" in str(x) or "SQLi" in str(x) or "varredura" in str(x) for x in (motivo, str(contexto))) else "WARN"
    payload = {"tipo": tipo, "nivel": nivel, "alvo": alvo, "motivo": motivo,
               "contexto": list(contexto)}
    try:
        prop = await store.propose(tipo, spec.get("nivel", "toque"), alvo, motivo,
                                   ttl_s=spec.get("expira_min", 15) * 60,
                                   pendente=payload)
    except Exception:
        return False
    try:
        await _entrega(prop["nonce"], payload)
    except Exception:
        pass  # fica pendente; reentregar_pendentes() tenta na próxima rodada
    return True


async def reentregar_pendentes() -> dict:
    """Outbox: entrega alertas já gravados sem entrega confirmada.

    Nunca regrava (SELECT puro): o que virou 'entregue' não aparece na
    fila — retry sem duplicar o confirmado. Devolve {lidos, entregues}.
    """
    try:
        linhas = await store.pendentes_de_entrega()
    except Exception:
        return {"lidos": 0, "entregues": 0}
    entregues = 0
    for linha in linhas:
        try:
            payload = json.loads(linha["resultado"].split(":", 1)[1])
            await _entrega(linha["nonce"], payload)
            entregues += 1
        except Exception:
            continue
    return {"lidos": len(linhas), "entregues": entregues}


async def daily_report_loop(target_hour: int = 7, target_minute: int = 0) -> None:
    """Dispara o relatório diário todos os dias às 07:00 BRT (UTC-3)."""
    tz_brt = timezone(timedelta(hours=-3))
    while True:
        try:
            now_brt = datetime.now(timezone.utc).astimezone(tz_brt)
            target_brt = now_brt.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
            if now_brt >= target_brt:
                target_brt += timedelta(days=1)

            wait_s = (target_brt - now_brt).total_seconds()
            await asyncio.sleep(wait_s)

            if config.OWNER_CHAT_ID:
                relatorio = await daily_report.generate_daily_report(title="📊 Relatório Diário — 07h BRT")
                await send_text(config.OWNER_CHAT_ID, relatorio)

            # Evita re-disparo no mesmo minuto
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(60)


async def run_forever() -> None:
    # DT-009: descarta vínculos de TOTP cujo prazo já passou antes de cair.
    totp_state.limpar_expirados()
    offset = load_offset()
    async with httpx.AsyncClient() as client:
        while True:
            try:
                data = await _api(client, "getUpdates",
                                  offset=offset, timeout=POLL_TIMEOUT,
                                  allowed_updates=["message", "callback_query"])
                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    save_offset(offset)
                    if "callback_query" in upd:
                        await on_callback(upd["callback_query"])
                    elif "message" in upd:
                        kind = route_message(upd["message"])
                        if kind == "estranho":
                            await send_text(
                                config.OWNER_CHAT_ID,
                                "⚠️ WARN — Sentinela Braga\n\nDesconhecido falou com o bot. Ignorado em silêncio.")
                        elif kind == "totp_reply":
                            await send_text(
                                config.OWNER_CHAT_ID,
                                "🛡️ O Sentinela opera em modo mensageiro puro. Aprovações interativas foram desativadas.")
                        elif kind == "status_cmd":
                            relatorio = await daily_report.generate_daily_report(
                                title="📊 Relatório sob Demanda — Sentinela Braga"
                            )
                            await send_text(config.OWNER_CHAT_ID, relatorio)
                        elif kind == "cost_cmd":
                            # Catálogo local de serviços: síncrono, sem boto3/billing API.
                            relatorio_custos = cost_model.format_cost_report()
                            await send_text(config.OWNER_CHAT_ID, relatorio_custos)
                        elif kind == "backup_cmd":
                            relatorio_backup = await backup_audit.get_backup_status_report()
                            await send_text(config.OWNER_CHAT_ID, relatorio_backup)
                        elif kind == "help_cmd":
                            ajuda = (
                                "🛡️ Sentinela Braga — Mensageiro & Vigia da Gateway API\n\n"
                                "Opero em modo puramente observador e mensageiro. Notifico anomalias "
                                "e ameaças em tempo real e consolido a saúde da infraestrutura.\n\n"
                                "Comandos disponíveis:\n"
                                "• /status ou /resumo : Gera o relatório consolidado de saúde e tráfego agora\n"
                                "• /saldo, /custos ou /gastos : Exibe o custo diário/mensal estimado pelo catálogo local de serviços (sem API de billing) e, se configurado, saldo e autonomia\n"
                                "• /backup ou /backups : Audita os backups soberanos no Cloudflare R2 e integridade\n"
                                "• /help ou /ajuda : Exibe esta mensagem explicativa\n\n"
                                "O relatório diário também é enviado automaticamente todos os dias às 07:00 BRT."
                            )
                            await send_text(config.OWNER_CHAT_ID, ajuda)
                        elif kind == "dono":
                            info = (
                                "🛡️ Sentinela Braga — Modo Mensageiro\n\n"
                                "Sou o vigia automático da Gateway API. Envie /status para verificar a saúde, "
                                "/backup para auditoria do R2 ou /help para ajuda."
                            )
                            await send_text(config.OWNER_CHAT_ID, info)
                await store.expire_overdue()
            except Exception:
                await asyncio.sleep(5)
