# Histórico de versões

## 0.5.0 — 14/11/2026

- Corrigido o comportamento que poderia reaplicar a regra de prioridade aos últimos 100 e-mails na primeira importação ou quando o checkpoint local não existia.
- A primeira importação agora é somente uma linha de base e não altera flags lidas/não lidas de mensagens que já estavam na caixa.
- A política de prioridade passa a ser aplicada uma única vez apenas às mensagens com UID posterior à linha de base.
- O SQLite registra por mensagem se a política já foi aplicada, impedindo que uma sincronização repetida ou uma tentativa de reprocessamento sobrescreva uma alteração manual feita no Yahoo.
- Checkpoints v0.4 migram usando o último UID já sincronizado como linha de base, sem reaplicar a política às mensagens antigas.
- Adicionados testes para o lote inicial, mensagens novas, tentativas de reprocessamento e migração do checkpoint.


## 0.4.0 — 14/11/2026

- Corrigida a extração de HTML: estilos CSS, scripts, cabeçalho e metadados deixam de aparecer como corpo do e-mail.
- A extração agora prefere a parte `text/plain`; quando ela não existe, captura apenas o texto visível da versão HTML.
- A Caixa monitorada mostra um resumo curto e determinístico, em vez de despejar a prévia inteira. O conteúdo completo permanece no Yahoo Mail.
- Compatibilidade com prévias antigas: remove CSS já gravado como texto quando é possível identificar o início do corpo; caso contrário, informa que não há resumo confiável.
- Novo status local **Sem pendência**: mensagens não geram tarefas automaticamente.
- Migração única converte os estados históricos `Pendente` atribuídos automaticamente para `Sem pendência`, preservando os registros `Resolvido`.
- A criação de uma pendência passa a ser explícita pelo botão **Criar pendência para esta mensagem**; é possível resolver ou reabrir depois.
- Indicadores separados para **Não lidos monitorados** (espelho do status do Yahoo na última sincronização) e **Pendências abertas** (tarefas criadas no monitor).
- A sincronização consulta os UIDs não lidos no Yahoo e atualiza o espelho local, sem reclassificar ou alterar mensagens antigas já sincronizadas.
- Caixa monitorada limita a lista a 50, 100 ou 200 resultados por vez para reduzir o peso da interface.
- Mantidos os dados locais, anexos, configurações, status já resolvidos e credencial salva no Windows.
- 29 testes automatizados aprovados.

## 0.3.0 — 14/11/2026

- Sincronização principal passa a abrir INBOX em modo de leitura/gravação quando a política de status está ativada.
- Mensagens Alta/Atenção são mantidas não lidas e mensagens Normal são marcadas como lidas.
- A escrita IMAP é limitada no código à flag `\\Seen`, por meio de `UID STORE`.
- A política pode ser desativada nas Configurações.
- Ação em lote, com confirmação explícita, para aplicar a regra às mensagens já importadas que ainda estejam na INBOX atual.
- Banco local registra o último status de leitura aplicado, horário e eventual erro.
- Leitura de corpo/anexos continua usando `BODY.PEEK`; processamento de anexos continua readonly.

## 0.2.0 — 14/11/2026

- Sincronização incremental e atualização automática via `st.fragment` do Streamlit.
- Até 10 mensagens com anexos processadas por ciclo de sincronização; fila manual para o lote histórico.
- Download e armazenamento local de anexos XML/PDF com limites de tamanho.
- Extração de metadados frequentes de NF-e e texto de PDFs com camada textual.
- Pesquisa de documentos pelo nome, assunto e conteúdo/metadados extraídos.
- Integração de resumo por Ollama local, desativada por padrão.
- Migração do banco SQLite anterior sem apagar mensagens nem anexos.
