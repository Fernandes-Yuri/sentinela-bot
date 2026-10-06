# Inventário F0 — 06/10/2026 (somente leitura, nada alterado)

Sessão: `arn:aws:iam::397759110014:root`, região `us-east-2`.
Inspeção EC2 via SSM Run Command (comandos de leitura).

## EC2 + rede

- Instância `i-04728dd8094ed0e78`, `t3.micro`, `running`, IP público `18.220.67.189`,
  privada `172.31.46.217`, SSM `Online` (agente 3.3.4624.0),
  profile `BragaSaudeEC2SSM`.
- SG `launch-wizard-1`: **22 restrito** a 2 /32 do fundador, **443 aberto** `0.0.0.0/0`.
  **8080 e 80 não aparecem mais liberados** — evolução positiva vs auditoria antiga
  que registrava 22/80/443/8080 abertos.
- `default`: só tráfego interno do próprio grupo. `ec2-rds-1`/`rds-ec2-1`:
  só 5432 EC2→RDS. RDS `braga-saude-database` (postgres 18.3, `available`,
  privado, storage criptografado, backup 1 dia, sem deletion protection).

## O que escuta (ss na EC2)

- `0.0.0.0:8080` → uvicorn (gateway). Binda em todas as interfaces mas o SG
  barra externo: defesa em profundidade ok, endurecer futuro = bindar `127.0.0.1`.
- `127.0.0.1:20241` → cloudflared (métricas locais). Serviço `cloudflared` ativo,
  roda com `--token-file /etc/cloudflared/token` (segredo, não lido).
- `127.0.0.1:15432` → `python3 /tmp/pg_relay.py` (resolvido 06/10): relay TCP cru
  para o RDS:5432, 912 bytes, sem senha no código, só localhost, root sem unit
  systemd, criado 30/09 — resíduo provável da validação de SQL daquela sessão.
  Removido em 06/10/2026 com autorização do fundador (processo morto, porta
  livre, arquivos apagados, gateway 200 após). O sentinela não depende dele.
- `:::22` sshd. Disco 19% (5.7G/30G). Mem 913MB, 489MB disponíveis, swap 2GB.

## Aplicação

- `braga-gateway` ativo. `/health` local 200 em ~3ms:
  `groq_qwen_gateway_with_neural_tts_and_postgresql`, model `qwen/qwen3.8-27b`,
  scheduler/FCM/WhatsApp presentes, `otp_paused=true`.
- `/api/app/latest` = **v1.3.11/25**, SHA-256 `66D868B2…`, download servido em
  `https://api.bragasaude.online/api/app/download`.

## Implicações para o sentinela

1. Entrada pública real = **443 via Cloudflare Tunnel** → o carimbo deve ler
   IP real do header do túnel/proxy (sem confiar em `X-Forwarded-For` forjável —
   mesma lição do `get_client_ip`).
2. Bypass direto `IP:8080` hoje é barrado no SG — manter a assinatura como
   canário (se um dia voltar a responder, é CRIT).
3. `security_defense.py` (rate limit, bloqueios persistidos, migs 035/036) já
   existe: o sentinela consome, não duplica. O e-mail do `server_monitor.py`
   está morto (`/etc/braga-saude/` não existe na EC2) — relatório diário sai
   só no Telegram.
4. Pendente F1: remover/oficializar o relay 15432, teste de `Host` direto,
   confirmar origens que cada frontend envia (`X-App-Version`, `Origin`).
