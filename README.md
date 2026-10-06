# Braga Sentinela — bot de monitoramento da gateway

> Vigia da `gateway-api` morando na mesma EC2 (`i-04728dd8094ed0e78`, `us-east-2`).
> Analisa requisições (Android, PWA, site, portal, webhook Meta), detecta risco
> de ataque e comportamento fora do padrão, alerta via Telegram e publica o
> relatório diário de saúde dos endpoints.

## O que é / o que não é

- **É:** middleware de carimbo (leve, nunca quebra request) + analisador em
  job separado + notificador Telegram + relatório diário. Consome as tabelas
  de blocklist/atividade suspeita que já existem no gateway (migrações 035/036),
  não cria ban paralelo.
- **Não é:** WAF de borda, MITM/TLS intercept, log de corpo/PHI/OTP/token.
  Nunca registra `Authorization`, corpo de prontuário, OTP ou senha.

## Estrutura

```text
src/sentinel/
  middleware_snippet.py  # carimbo por request (para importar no gateway)
  signatures.py          # regex leves de scan/ataque conhecido
  behavioral.py          # baseline por endpoint+origem, score fora do padrão
  notifier.py            # Telegram via httpx, com dedup/cooldown
  daily_report.py        # consolida sentinel_daily_summary e envia 07h BRT
migrations/
  001_sentinel_base.sql  # sentinel_events, sentinel_ip_state, sentinel_daily_summary
docs/
  INVENTARIO_F0_2026_10_06.md
```

## Deploy (mesmo padrão da casa)

Toda mudança chega à EC2 pelo pipeline: `git push origin master` dispara
`.github/workflows/deploy.yml` → SSM Run Command → `deploy.sh`
(venv, pip, **verifica tabelas** + DML com rollback, instala a unit do repo,
restart, `is-active`).
**Nunca** subir código por SSM/SSH manual. SSM só para inspeção
(`systemctl is-active`, logs, saúde).

> Convenção de DDL: as tabelas `sentinel_*` são criadas pela migration **039
> do gateway-api** (pipeline privilegiado). Este deploy só verifica + faz DML
> com a role limitada. Ver `Contexto/braga-sentinel/03_OPERACAO_E_RUNBOOKS.md`.

Segredos (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DATABASE_URL`) vivem
só no `.env` do servidor (modo 600). Nunca em código, commit, log ou doc.
Ver base interna em `Contexto/braga-sentinel/`.

## Estado

F0 (inventário) concluído em 06/10/2026 — ver `docs/INVENTARIO_F0_2026_10_06.md`.
F1 (middleware shadow + alerta CRIT de assinatura) é o próximo passo,
em branch `feat/...`, sem auto-ban nas 2 primeiras semanas.
