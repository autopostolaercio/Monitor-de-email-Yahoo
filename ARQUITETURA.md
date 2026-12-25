# Arquitetura — Monitor de E-mails v0.4

## Execução

Aplicação Streamlit em um único computador Windows, vinculada a `127.0.0.1:8501`. Persistência local com SQLite; credencial Yahoo no Gerenciador de Credenciais do Windows.

## Integração Yahoo

- IMAP SSL/TLS: `imap.mail.yahoo.com:993`.
- Pasta consultada: `INBOX`.
- Sincronização abre `SELECT` read-write quando a política de leitura está habilitada para aplicar somente a flag `\\Seen` nas mensagens novas analisadas.
- Conteúdo do corpo e anexos é consultado com `BODY.PEEK`, sem alterar por si só a flag de leitura.
- Após a sincronização, `UID SEARCH UNSEEN` consulta o estado atual de leitura no Yahoo e atualiza o espelho local das mensagens importadas.
- A consulta de não lidos não altera mensagens antigas; respeita mudanças manuais feitas pelo usuário no Yahoo.
- Não há comandos de exclusão, movimento, envio ou alteração do conteúdo.

## Política de leitura

| Prioridade local | Flag `\\Seen` aplicada nas mensagens novas analisadas |
|---|---|
| Normal | Presente (lida) |
| Alta | Ausente (não lida) |
| Atenção | Ausente (não lida) |
| Valor não reconhecido | Ausente (não lida, por segurança) |

A regra é aplicada depois que a nova mensagem foi recuperada, classificada e persistida localmente. Mensagens antigas não são reclassificadas em massa automaticamente.

## Conteúdo e resumo

- Preferência pela parte MIME `text/plain`.
- Na ausência de texto simples, parser HTML ignora `head`, `style`, `script`, `noscript`, `svg` e outros elementos não visíveis.
- A interface exibe um extrato curto e local do texto limpo; conteúdo completo e links originais devem ser abertos no Yahoo.
- Não usa IA externa para gerar esse extrato. O resumo opcional via Ollama continua separado e desativado por padrão.

## Acompanhamento local

- `Sem pendência`: estado padrão de uma mensagem importada.
- `Pendente`: tarefa explicitamente criada pelo usuário.
- `Resolvido`: tarefa concluída pelo usuário.
- O status de leitura do Yahoo é independente do estado de acompanhamento local.
- `status_explicit` diferencia estados definidos pelo usuário dos estados automáticos antigos e permite migração segura.

## Persistência

`messages` mantém os dados importados, prioridade, resumo, status de acompanhamento e espelho de leitura do Yahoo. A tabela `sync_state` conserva UID checkpoint e lista de UIDs que falharam. A tabela `attachments` guarda metadados e arquivos processados localmente.

A migração v0.4 converte estados `Pendente` automáticos do banco antigo para `Sem pendência`, preservando `Resolvido`, anexos e demais dados.

## Otimização da interface

- Caixa monitorada carrega no máximo 50, 100 ou 200 linhas de cada vez.
- Resumo curto em vez de corpo bruto completo.
- Indicadores de não lidos monitorados e pendências abertas são apresentados separadamente.
- SQLite usa WAL, timeout e índices em data, prioridade e categoria.

## Segurança e limites

- Classificação por regras locais; Alta/Atenção são consideradas importantes para mensagens novas.
- A regra pode errar. Conferência humana e revisão periódica são necessárias.
- Arquivos e banco não são criptografados pelo aplicativo.
- Nenhum corpo de e-mail é enviado a serviços externos pela classificação padrão.
- PDF sem camada textual é identificado, mas OCR não está habilitado nesta versão.


## Política de leitura v0.5

- Primeira sincronização: importa a janela histórica, grava `baseline_uid` como o maior UID presente e não altera a flag `\Seen` dessas mensagens.
- Sincronizações seguintes: somente UIDs acima de `baseline_uid` são elegíveis à política automática.
- A coluna `messages.read_policy_applied` registra se a regra já foi aplicada; o valor padrão em mensagens existentes é 1 para preservar status manual.
- Depois do primeiro `UID STORE` confirmado, a política fica concluída para aquela mensagem. Uma alteração de leitura feita pelo usuário no Yahoo passa a ser respeitada.
- Em migração de `sync_state` anterior, `baseline_uid` recebe o `last_uid` já gravado para que a atualização não reavalie mensagens existentes.
