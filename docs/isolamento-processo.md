# DT-010: Isolamento de Processo e Menor Privilégio do Sentinela Bot

## Contexto e Escopo
O `sentinela-bot` opera como um serviço em segundo plano na mesma instância EC2 do Braga Saúde, monitorando eventos e permitindo comandos de controle via Telegram com dupla confirmação.

## Diretrizes de Isolamento
1. **Credenciais do Cloudflare Tunnel:** O bot não necessita de acesso às chaves ou arquivos de configuração do Cloudflare Tunnel (`/etc/cloudflared/`). O systemd impõe `InaccessiblePaths=/etc/cloudflared`.
2. **Sistema de Arquivos:** `ProtectSystem=full` monta `/usr`, `/boot` e `/etc` como somente leitura para o processo, impedindo adulteração de arquivos de configuração do sistema ou de outros serviços.
3. **Isolamento de Temporários:** `PrivateTmp=true` garante um espaço de nomes de `/tmp` isolado, evitando que o processo visualize ou interaja com arquivos temporários criados pelo gateway ou pelo túnel.
4. **Sem Elevação de Privilégios:** `NoNewPrivileges=yes` impede que o processo obtenha privilégios escalados via executáveis setuid.
