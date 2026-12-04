# Custos estimados do Sentinela (sem API de billing)

> **Resumo:** o bot não consulta mais `billing:GetCredits` nem `ce:GetCostAndUsage`.
> O custo diário/mensal é calculado a partir de um **catálogo local de serviços**
> (`src/sentinel/cost_catalog.toml`), mantido por nós. O que aparece no Telegram é
> uma **ESTIMATIVA** de tabela pública — **não é o valor faturado** pela AWS.

## Por que mudou

O SCP (Service Control Policy) da Organização **nega `billing:GetCredits`** para a
conta corporativa `314900493080`, mesmo com a policy IAM permitindo. O relatório
antigo tentava `GetCredits` primeiro e, ao receber `AccessDeniedException`,
abortava a coleta inteira e mostrava “Dados indisponíveis”.

Decisão do fundador (04/12/2026): o bot **não precisa** de acesso a billing/credits.
O custo passa a vir de um catálogo dos serviços realmente contratados, com saldo e
burndown opcionais. Vantagens:

- não depende de API que o SCP bloqueia;
- funciona mesmo sem credencial AWS no host;
- o número é previsível e explicável (dá para auditar linha por linha);
- o próprio catálogo vira o inventário de custo da infraestrutura.

## Como funciona

```
cost_catalog.toml  ->  cost_model.py  ->  relatório diário / /custos no Telegram
     (preços)            (aritmética)         (texto pt-BR)
```

1. **Catálogo** (`src/sentinel/cost_catalog.toml`): tabela `[meta]` + lista
   `[[servico]]`. Cada serviço tem `preco_usd` (preço unitário), `unidade`
   (`hora` | `dia` | `mes`), `quantidade` e `ativo`.
2. **Aritmética** (`src/sentinel/cost_model.py`, só stdlib):
   - `unidade = "hora"`: custo/dia = `preco_usd × 24 × quantidade`
   - `unidade = "dia"` : custo/dia = `preco_usd × quantidade`
   - `unidade = "mes"` : custo/mês = `preco_usd × quantidade`
   - **1 mês = 30,4 dias** (convenção documentada); `mensal = diário × 30,4`.
   - Serviço com `ativo = false` é ignorado (histórico preservado).
   - Plano gratuito usa `gratuito = true` e `preco_usd = 0.0`.
3. **Saldo e burndown** (opcional): se `[meta].balance_usd > 0` e
   `[meta].balance_as_of` preenchido, o relatório mostra saldo e autonomia:
   - `gasto_desde = custo_diário × dias_desde(balance_as_of)`
   - `restante = saldo − gasto_desde`
   - `dias_restantes = restante ÷ custo_diário`
4. **Aviso de idade**: catálogo com mais de **30 dias** gera aviso no relatório.
5. **Relatório**: o bloco do relatório diário e o comando `/saldo` são montados
   por `format_daily_report_section()` e `format_cost_report()`, em pt-BR.

Nada nesse caminho importa `boto3`: os testes novos rodam só com a stdlib.

## Como validar antes de commitar

```bash
cd ~/repos/sentinela-bot
PYTHONPATH=src python3 -m sentinel.cost_model --check    # 0 = válido, 1 = erro
PYTHONPATH=src python3 -m sentinel.cost_model --report   # texto do /custos
PYTHONPATH=src python3 -m sentinel.cost_model --json     # snapshot completo
```

O `--check` valida: `[meta]` presente, `updated_at` em ISO, campos obrigatórios de
cada `[[servico]]`, `unidade` conhecida, preço negativo/zero sem `gratuito`,
`quantidade` negativa e `id` duplicado. Mensagens de erro são em pt-BR e indicam o
serviço/linha problemática.

## Manutenção do catálogo (o processo que não pode parar)

> Regra de ouro: **contratou, alterou ou encerrou um serviço?** Edite o catálogo
> **no mesmo PR** e atualize `[meta].updated_at`. O deploy normal (`master` →
> pipeline → SSM → EC2) publica a mudança; não existe passo manual na EC2.

### 1. Contratei um serviço novo

Exemplo: contratou um segundo volume EBS gp3 de 50 GB.

```diff
 [[servico]]
 id = "ebs-gp3-webservice"
 descricao = "EBS gp3 20 GB criptografado — webservice"
 preco_usd = 0.08
 unidade = "mes"
 quantidade = 20
 ativo = true
 notas = "US$ 0,08/GB-mês x 20 GB. AWS Pricing EBS us-east-2, revisado 04/12/2026."
+
+[[servico]]
+id = "ebs-gp3-backups"
+descricao = "EBS gp3 50 GB — volume de backups locais"
+preco_usd = 0.08
+unidade = "mes"
+quantidade = 50
+ativo = true
+notas = "US$ 0,08/GB-mês x 50 GB. AWS Pricing EBS us-east-2, revisado 04/12/2026."
```

Atualize também `updated_at`:

```diff
 [meta]
-updated_at = "2026-12-04"
+updated_at = "2027-01-15"
```

### 2. Fiz downgrade/upgrade (mudou preço ou quantidade)

Edite os campos do serviço existente — **não** crie um id novo (o id é a chave
estável do serviço). Exemplo: RDS mudou de `db.t4g.micro` para `db.t4g.small`.

```diff
 [[servico]]
 id = "rds-postgres-instancia"
-descricao = "RDS PostgreSQL db.t4g.micro Single-AZ (braga-saude-database)"
-preco_usd = 0.016
+descricao = "RDS PostgreSQL db.t4g.small Single-AZ (braga-saude-database)"
+preco_usd = 0.032
 unidade = "hora"
 quantidade = 1
 ativo = true
-notas = "Estimativa on-demand us-east-2 (postgres 18.3). AWS Pricing RDS, revisado 04/12/2026."
+notas = "Estimativa on-demand us-east-2 (postgres 18.3), t4g.small. AWS Pricing RDS, revisado 15/01/2027."
```

Se o volume cresceu, ajuste `quantidade` (ex.: EBS de 20 → 30 GB) e a nota.

### 3. Encerrei um serviço (ou adotei o plano gratuito)

**Não apague a entrada** — marque `ativo = false`. Assim o histórico e a nota de
por que foi encerrado ficam registrados, e o total deixa de contar o serviço.

```diff
 [[servico]]
 id = "ipv4-publico-gateway"
 descricao = "IPv4 público — gateway"
 preco_usd = 0.005
 unidade = "hora"
 quantidade = 1
-ativo = true
-notas = "AWS Pricing VPC (public IPv4), revisado 04/12/2026."
+ativo = false
+notas = "Encerrado em 15/01/2027 (gateway atrás do Cloudflare Tunnel). Histórico mantido."
```

Se o serviço passou a ser gratuito, troque para `gratuito = true` e
`preco_usd = 0.0` (sem a flag, preço zero é erro de catálogo).

### 4. Cadastrei um serviço que ainda não existia no catálogo

Adicione o bloco `[[servico]]` no fim, com todos os campos obrigatórios, e rode o
`--check`. Sempre cite em `notas` **a fonte do preço e a data da revisão**.

## De onde vêm os preços (e como revalidar)

- **Fonte:** páginas públicas de preço da AWS para **us-east-2 (Ohio)**:
  - EC2: <https://aws.amazon.com/ec2/pricing/on-demand/> (t4g.micro on-demand)
  - EBS: <https://aws.amazon.com/ebs/pricing/> (gp3 US$ 0,08/GB-mês)
  - IPv4 público: <https://aws.amazon.com/vpc/pricing/> (US$ 0,005/h)
  - RDS: <https://aws.amazon.com/rds/postgresql/pricing/> (db.t4g.micro, gp3)
  - Secrets Manager: <https://aws.amazon.com/secrets-manager/pricing/> (US$ 0,40/segredo-mês)
  - KMS: <https://aws.amazon.com/kms/pricing/> (US$ 1,00/chave-mês)
  - S3: <https://aws.amazon.com/s3/pricing/> (Standard US$ 0,023/GB-mês)
  - Cloudflare R2 / Tunnel: <https://developers.cloudflare.com/r2/pricing/> e
    <https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/>
- **Preços atuais no catálogo:** revisados em **04/12/2026** (ver `[meta].updated_at`
  e o campo `notas` de cada serviço).
- **Revalidar mensalmente** (ou quando a AWS anunciar mudança de preço):
  1. abra as páginas acima na região us-east-2;
  2. confira cada `preco_usd`/`quantidade` do catálogo;
  3. ajuste o que mudou e atualize `updated_at`;
  4. rode `PYTHONPATH=src python3 -m sentinel.cost_model --check`;
  5. abra PR — o aviso de “mais de 30 dias” no Telegram é o lembrete.

O relatório **não** é fatura: descontos, créditos, free tier parcial, impostos,
câmbio e arredondamento da AWS não entram. Use-o como ordem de grandeza e
tendência; para o valor oficial, veja o console.

## Saldo e burndown (opcional)

O bot **não lê** saldo de créditos pela API (SCP nega). Se houver saldo/pré-pago
que você queira acompanhar, informe-o manualmente:

```toml
[meta]
balance_usd = 120.50          # saldo total em US$ (0.0 = não configurado)
balance_as_of = "2026-12-01"  # data a que o saldo se refere
```

Com isso, o relatório mostra `Saldo: US$ 120,50 (desde 01/12/2026) · autonomia
~N dias`, calculado como descrito acima. Sem os dois campos, mostra
“Saldo não configurado — preencha [meta] em cost_catalog.toml” e segue
mostrando o custo diário normalmente.

**Atualizar sem editar o arquivo (aceito pelo módulo, via ambiente):**

```bash
SENTINEL_AWS_BALANCE_USD=98.20 SENTINEL_AWS_BALANCE_AS_OF=2026-12-10 \
  PYTHONPATH=src python3 -m sentinel.cost_model --report
```

- `SENTINEL_AWS_BALANCE_USD` sobrepõe `[meta].balance_usd`;
- `SENTINEL_AWS_BALANCE_AS_OF` sobrepõe `[meta].balance_as_of`;
- se o saldo for informado sem data, o relatório mostra o saldo mas **não**
  calcula autonomia (não há como saber quantos dias já queimaram).
- variáveis inválidas (texto não numérico/data malformada) geram erro claro na
  validação, nunca um número inventado.

## Reconciliação mensal com o console AWS

Uma vez por mês (sugestão: dia 1º ou quando o aviso de 30 dias aparecer):

1. abra **Billing and Cost Management → Bills** da conta `314900493080` e filtre
   pela região us-east-2;
2. compare o total do mês com `PYTHONPATH=src python3 -m sentinel.cost_model --report`
   (linha “Gasto estimado … US$ X/mês”);
3. se a diferença passar de ~20% ou algum serviço aparecer no console e não no
   catálogo, **corrija o catálogo** (novo serviço, quantidade ou preço) e abra PR;
4. registre a data da revisão em `[meta].updated_at`.

Diferenças esperadas: créditos/free tier, cobrança parcial de horas, variação de
câmbio e arredondamento. Diferença estrutural (serviço sem entrada no catálogo)
é bug de manutenção — corrigir.

## Por que o bot não precisa mais de IAM de billing/CE

- A policy IAM `SentinelOperations` ainda lista `billing:GetCredits`,
  `ce:GetCostAndUsage` e `ce:GetCostForecast`, mas o **SCP da Organização nega**
  `billing:GetCredits`; o código antigo tentava essa chamada primeiro e abortava.
- Com o catálogo, o caminho de custo do bot **não faz nenhuma chamada AWS**:
  nenhum `boto3` é importado por `cost_model.py` e `daily_report.py`/`poller.py`
  não importam mais `billing`.
- Consequência: é seguro (e recomendado em limpeza futura) remover as permissões
  de billing/CE da policy do Sentinela. Nada no bot quebra sem elas. As permissões
  de EC2/SG continuam necessárias para o kill switch (`host.py`).

## Deploy

Não há passo especial: alterações em `cost_catalog.toml` (e em qualquer código)
seguem o pipeline normal — merge em `master` → GitHub Actions → SSM → rsync na
EC2 → `deploy.sh`. O `rsync` do workflow preserva `.env` e `state/` no host
(credenciais de runtime e offset do Telegram não são apagados no deploy).

Validação no host, se necessário:

```bash
cd /home/ec2-user/braga-sentinel
PYTHONPATH=src ./venv/bin/python -m sentinel.cost_model --check
```

## Arquivos relacionados

- `src/sentinel/cost_catalog.toml` — catálogo (fonte da verdade dos preços).
- `src/sentinel/cost_model.py` — leitura, validação, aritmética, saldo/burndown, CLI.
- `src/sentinel/daily_report.py` — bloco “💰 Custos estimados” do relatório diário.
- `src/sentinel/poller.py` — comandos `/saldo`, `/custos`, `/gastos`.
- `tests/test_cost_model.py` — testes da aritmética, validação, burndown e CLI.
