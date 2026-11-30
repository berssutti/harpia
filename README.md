# Harpia

Radar de threat intelligence auto-hospedado que monitora grupos do Telegram
configurados e persiste apenas mensagens que batem com a watchlist.

## Arquitetura

O Harpia roda com três aplicações e um arquivo SQLite:

- `harpia-web`: dashboard Nuxt na porta `3000`. O navegador fala apenas com o
  proxy same-origin em `/api`, que injeta a API key no servidor.
- `harpia-backend`: API FastAPI na porta `8000`. É a fonte de verdade das
  configurações, o único processo que escreve no SQLite e o distribuidor do SSE.
- `harpia-worker`: processo Telethon que mantém a conexão com o Telegram,
  consulta a configuração periodicamente e envia as ocorrências para a API.
- `SQLite`: banco em `harpia-backend/db/harpia.db`, montado como volume.

```text
Telegram <-> harpia-worker --HTTP--> harpia-backend <--> SQLite
                                          ^
                                          | /api (proxy + Basic auth)
                                       harpia-web
```

### Fluxo de ingestão

1. O worker busca um snapshot completo de `/internal/monitoring-config` a cada
   30 segundos. Uma resposta válida substitui a watchlist e os grupos em
   memória; em caso de falha, a última configuração válida é mantida.
2. Mensagens das fontes resolvidas são comparadas com a watchlist. E-mails e
   domínios usam busca por substring sem diferenciar maiúsculas de minúsculas;
   CPFs são identificados com ou sem a pontuação `123.456.789-01`. Mensagens
   sem match são descartadas.
3. Apenas o primeiro alvo encontrado em cada mensagem gera um alerta. O worker
   grava o hit em um spool local e o envia para `POST /internal/alerts`.
4. O backend valida, deduplica por `(telegram_group_id, telegram_message_id)` e
   persiste no SQLite antes de publicar o alerta no SSE.
5. O dashboard carrega `/feed/history` e recebe novos alertas por
   `/feed/stream`.

### Worker, heartbeat e autenticação

- O worker envia heartbeat a cada 15 segundos com estado, versão, tamanho da
  configuração e contador de mensagens analisadas.
- O backend acumula o contador entre reinícios do worker e considera o worker
  offline quando o último heartbeat tem mais de 90 segundos.
- Códigos e senhas 2FA são comandos transitórios mantidos somente em memória no
  backend, com validade de 10 minutos. O worker os consome por polling e eles
  nunca são gravados no banco ou nos logs.
- A sessão do Telethon fica em `harpia-worker/session/`.
- Hits pendentes também ficam nesse diretório, em `pending_alerts.jsonl`, e são
  reenviados após reiniciar o worker. O spool contém texto de mensagens
  correspondentes à watchlist: proteja-o como dado sensível. Seu limite padrão
  é 128 MiB, configurável em `WORKER_ALERT_SPOOL_MAX_BYTES`; se o spool estiver
  indisponível ou cheio, o worker tenta manter o alerta em memória, mas ele pode
  ser perdido em um reinício ou se a fila também estiver cheia.
- O monitoramento é em tempo real: mensagens recebidas durante períodos em que
  o worker está desconectado não são recuperadas automaticamente.

## Subir a stack

1. Crie o arquivo de ambiente e troque todos os segredos:

   ```bash
   cp .env.example .env
   # gere valores fortes, por exemplo: openssl rand -hex 32
   ```

2. Suba os serviços:

   ```bash
   docker compose up -d --build
   ```

3. Abra `http://localhost:3000`. O navegador pedirá as credenciais definidas em
   `HARPIA_UI_USER` / `HARPIA_UI_PASSWORD`.

As portas são expostas em `127.0.0.1` por padrão. Para acesso remoto, use um
proxy reverso com TLS e configure `HARPIA_BIND_ADDR` conforme a infraestrutura.
Defina também `HARPIA_UI_ORIGIN` como a origem pública exata do navegador,
incluindo esquema e porta quando necessária, por exemplo
`https://harpia.example.com`: o proxy valida a origem das requisições que
alteram dados. Veja as variáveis em `.env.example`.

## Configurar o Telegram

Na tela de **Configurações** do Harpia é preciso informar o **API ID**, o
**API Hash** e o **telefone** da conta que o worker vai usar. Esses dados são
obtidos em <https://my.telegram.org>:

1. Acesse <https://my.telegram.org> e faça login com o número da conta que o
   Harpia vai usar (o código de confirmação chega no aplicativo do Telegram).
2. Abra **API development tools** e preencha os dados do aplicativo (nome,
   plataforma, descrição e URL).
3. Copie o **App api_id** e o **App api_hash** exibidos.
4. No Harpia, abra **Configurações**, preencha API ID, API Hash e o telefone no
   formato internacional (ex.: `+5511999999999`) e salve.
5. O worker vai solicitar o login: insira na própria tela de Configurações o
   código recebido no Telegram (e a senha de dois fatores, se houver).

Essas credenciais dão acesso à conta do Telegram; trate-as como segredo e não
compartilhe a sessão gerada em `harpia-worker/session/`. As credenciais são
armazenadas em texto plano no SQLite; proteja o banco e seus backups.

## Configurar o monitoramento

No painel, cadastre os alvos de e-mail, domínio ou CPF na **Watchlist** e
adicione os grupos ou canais que deseja acompanhar. É possível importar listas
de alvos e grupos a partir de arquivos `.txt` ou `.csv`; cada operação em lote
aceita até 5.000 itens. O worker atualiza a configuração automaticamente, sem
precisar reiniciar.

Para uma fonte, informe o nome ou identificador e, se necessário, o
**Telegram Chat ID**. Quando esse campo é informado, ele é a referência
autoritativa; o worker não recorre ao nome se o ID falhar. A lista de grupos
mostra a saúde da resolução: **Pronta** indica que a fonte foi identificada e
está acessível, não que tenha atividade recente; **Sem confirmação** pode
indicar ausência de relatório ou heartbeat desatualizado.

Alvos inválidos que já existiam em um banco antigo permanecem na listagem para
revisão, mas não são enviados ao worker. Remova e cadastre novamente os itens
que precisarem ser corrigidos. A busca de contexto de uma resposta no feed é
sob demanda e depende de o worker estar conectado; o contexto não é persistido.

## Retenção de alertas

A retenção automática é **desativada por padrão**. Em **Configurações**, é
possível ativá-la e escolher um prazo entre 1 e 3.650 dias. A política considera
a data em que o backend recebeu o alerta. Ativar a retenção ou reduzir o prazo
pode excluir permanentemente alertas antigos; a tela pede confirmação antes
da alteração. Ao desativá-la, os alertas existentes são mantidos e o último
prazo salvo fica disponível para uma futura reativação.

## Dados e backup

O SQLite guarda watchlist, grupos monitorados, credenciais, alertas e o último
estado do worker. O banco usa WAL, então também podem existir os arquivos
`harpia.db-wal` e `harpia.db-shm`.

Para um backup consistente, pare o backend ou use a API de backup do SQLite:

```bash
docker compose exec harpia-backend python -c "import sqlite3; src=sqlite3.connect('/app/db/harpia.db'); dst=sqlite3.connect('/app/db/harpia-backup.db'); src.backup(dst); dst.close(); src.close()"
```

Depois copie `harpia-backend/db/harpia-backup.db` para um local protegido. Para
restaurar, pare a stack, preserve uma cópia do banco atual e de quaisquer
arquivos WAL/SHM, e restaure o backup como `harpia.db` sem reutilizar arquivos
WAL/SHM de outra versão do banco. A sessão e o spool em
`harpia-worker/session/` são dados separados do backup SQLite: proteja-os e
inclua-os em seu procedimento de recuperação conforme necessário. Descartar a
sessão exigirá novo login; descartar o spool perde os hits ainda não enviados.

### Atualizações e migrações

Faça um backup consistente **antes de atualizar**. O backend aplica as
migrações Alembic automaticamente antes de começar a servir. A primeira
atualização de um banco antigo verifica conflitos de alvos e grupos
normalizados antes de criar índices únicos. Se encontrar duplicatas, a
inicialização é interrompida e os logs informam os IDs dos registros
conflitantes; revise-os e resolva os conflitos antes de tentar novamente.
Não há remoção automática dos registros conflitantes.

A pesquisa textual do histórico usa SQLite `LIKE`; FTS5 não está configurado.

## Operação

- Saúde/readiness pública: `curl http://localhost:8000/system/health`
- Status usado pela UI (requer `X-API-Key`): `GET /system/status`
- Estado do worker (requer `X-API-Key`): `GET /internal/worker/status`
- Logs: `docker compose logs -f harpia-worker`
- Logs do backend e de migrações: `docker compose logs harpia-backend`
- Parar: `docker compose down`

Endpoints do worker exigem `X-API-Key`: configuração, heartbeat, comandos e
ingestão de alertas. O proxy Nuxt bloqueia `/internal/*`; somente a API é
acessível pelo dashboard. O Compose aguarda o backend saudável antes de iniciar
o worker e a interface. O healthcheck do worker só passa depois que o Telegram
está conectado; ele pode aparecer como `unhealthy` durante o primeiro login.
O spool conserva registros corrompidos para inspeção: consulte os logs e faça
uma cópia protegida antes de qualquer intervenção manual.

## Desenvolvimento e testes

Valide sempre em Docker. Reconstrua as imagens de teste após alterar o código:

```bash
docker compose build harpia-backend harpia-worker harpia-web-test
docker compose run --rm --no-deps harpia-backend pytest -q
docker compose run --rm --no-deps harpia-worker pytest -q
docker compose run --rm --no-deps harpia-web-test
docker compose build harpia-web
```

O Vitest roda no estágio Docker `harpia-web-test`; a imagem de produção do
frontend contém apenas o servidor Nitro compilado.
