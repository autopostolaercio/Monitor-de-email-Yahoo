# Monitor de E-mails — Contabilidade (v0.5.0)

Aplicativo local para organizar a caixa Yahoo utilizada pela contabilidade. O programa roda em um único computador Windows e abre um painel no navegador local.

## Atualizações para teste

- Em **Caixa monitorada**, combine os filtros de não lidos e revisão com a pesquisa. Use **Anterior** e **Próxima** para navegar. **Ler texto completo** consulta a mensagem em modo somente leitura, sob demanda, até 25 MB. O texto passa pelo extrator local. Para ver a formatação original, abra o Yahoo e pesquise o assunto disponível para cópia.
- Se o Yahoo falhar ao entregar o corpo, o monitor preserva a leitura e tenta de novo no próximo ciclo. Mensagens sem texto visível ou no limite da prévia entram em revisão local e preservam a leitura no servidor. Isso também vale para o histórico importado.
- Em **Registrar revisão local**, escolha **Importante** ou **Rotina**. A Visão geral mostra quantas mensagens classificadas como Normal foram consideradas importantes entre as revisadas. Essa avaliação é independente das pendências e da leitura no Yahoo.
- O painel filtra os registros pela conta, pasta e versão da pasta. Quando a versão muda, os registros anteriores permanecem no banco e a nova pasta ganha uma linha de base própria.
- A primeira abertura atualiza as colunas do SQLite automaticamente. Antes de atualizar uma instalação existente, feche o monitor e copie a pasta `data`.

## Novidades da v0.5

- Corrigida a política de leitura para não reaplicar prioridade às mensagens antigas/importadas em lote.
- A primeira sincronização cria uma linha de base: importa os últimos e-mails configurados sem alterar se já estão lidos ou não lidos no Yahoo.
- A regra Alta/Atenção = não lida e Normal = lida passa a ser aplicada uma única vez somente a mensagens com UID posterior à linha de base.
- O banco registra se a regra já foi aplicada a cada mensagem; sincronizações repetidas e tentativas de reprocessamento não sobrescrevem alterações manuais de leitura feitas no Yahoo.
- Em bancos v0.4 existentes, a linha de base migra a partir do último UID já sincronizado, sem alterar o status das mensagens existentes.

## Novidades da v0.4

- Prévia HTML corrigida: o monitor ignora CSS, scripts e metadados; prefere texto simples e só usa texto visível quando o e-mail vem apenas em HTML.
- Caixa monitorada apresenta um **resumo curto do e-mail**, sem exibir o corpo bruto completo nem blocos de CSS. Nos detalhes, clique em **Ler texto completo**.
- Migração corrige a contagem de pendências: mensagens antigas que nasceram automaticamente como `Pendente` passam para `Sem pendência`; mensagens já `Resolvido` são preservadas.
- Uma pendência só é criada quando o usuário clica em **Criar pendência para esta mensagem**. Depois pode marcar como resolvida ou reabrir.
- Os indicadores **Não lidos monitorados** e **Pendências abertas** ficam separados. O primeiro é atualizado conforme o status observado no Yahoo na última sincronização; o segundo considera somente tarefas criadas no monitor.
- A caixa monitorada limita a lista a 50, 100 ou 200 mensagens por vez para deixar a navegação mais leve.
- A sincronização consulta os UIDs não lidos no Yahoo e atualiza o espelho local, sem reclassificar nem alterar mensagens antigas.

## Regra de acompanhamento e leitura

O status do Yahoo e as tarefas internas são independentes:

| Situação | Significado |
|---|---|
| Lido / Não lido no Yahoo | Estado real da mensagem na caixa postal, consultado na última sincronização |
| Sem pendência | Mensagem importada, sem tarefa criada no monitor |
| Pendente | Tarefa criada manualmente para acompanhamento |
| Resolvido | Tarefa encerrada pelo usuário |

A regra de prioridade atua quando há uma prévia utilizável. Uma falha de coleta mantém o UID na fila para nova tentativa. Prévia vazia ou no limite de leitura exige revisão local.

A primeira sincronização estabelece a linha de base dos e-mails que já estavam na caixa; esses e-mails são importados sem alterar seus estados de leitura. Depois desse marco, a regra automática é aplicada **uma única vez** somente às mensagens que chegarem com UID posterior: Alta/Atenção ficam não lidas; Normal fica lida. O monitor grava no banco se já aplicou essa regra a cada mensagem. Alterações manuais posteriores feitas no Yahoo são respeitadas nas sincronizações seguintes.

## Resumo do e-mail

O monitor prefere a parte `text/plain`. Quando o e-mail contém somente HTML, ignora estilos CSS, scripts, cabeçalhos e metadados e extrai texto visível. O resumo usa a prévia local. A leitura completa consulta o Yahoo sob demanda e mostra o texto visível.

## Requisitos

- Windows 10 ou 11.
- Python 3.11, 3.12 ou 3.13.
- Internet para conectar ao Yahoo e instalar as bibliotecas.
- Senha de aplicativo Yahoo para acesso IMAP, quando solicitada pelo Yahoo.

## Instalação/atualização

1. Feche a versão anterior do Monitor (feche a janela preta que executa o Streamlit).
2. Faça uma cópia de segurança da pasta `data` da instalação atual.
3. Extraia o ZIP da atualização no mesmo local em que ficou a pasta `monitor_email_yahoo` da versão anterior. Quando o Windows perguntar se deve substituir os arquivos do programa, confirme. A pasta `data` não vem no ZIP e deve permanecer intacta.
4. Se preferir instalar em outra pasta, copie a pasta `data` da instalação anterior para dentro da nova pasta `monitor_email_yahoo` antes de iniciar. Isso preserva as mensagens importadas, anexos e preferências locais.
5. Execute `instalar.bat` para instalar/atualizar as bibliotecas necessárias.
6. Execute `iniciar.bat`.
7. O banco e as preferências das versões anteriores são migrados automaticamente; pendências automáticas antigas passam para Sem pendência e registros Resolvido são preservados. A senha do Yahoo continua no Gerenciador de Credenciais do Windows para o mesmo usuário do Windows.

Endereço local: `http://127.0.0.1:8501`.

## Sincronização automática

A atualização automática vem ativada a cada 15 minutos. O painel mostra quem faz a consulta e acompanha o horário do último ciclo. Em **Visão geral**, consulte a última sincronização completa, o aviso de atraso e as falhas de mensagens ou anexos. Se um ciclo falhar, o intervalo conta a partir da tentativa. **Sincronizar agora** permite antecipar a consulta.

### Quando o Yahoo encerra a conexão

O monitor tenta reconectar e continuar a consulta na mesma pasta. Se a queda se repetir, a Visão geral mostra a última tentativa e a fila de retomada. Cada registro corresponde a um identificador de mensagem a conferir. Esse total pode incluir mensagens já salvas antes da queda.

Na próxima consulta, o monitor prioriza mensagens novas, pula as importações concluídas e verifica no Yahoo quais itens restantes continuam na INBOX. Você pode antecipar a retomada em **Visão geral → Sincronizar agora**. Mantenha a pasta `data` e o banco para preservar o histórico e as marcações já aplicadas.

### Com o navegador e o terminal fechados

1. Feche a janela preta da versão antiga. Mantenha o computador ligado e use o usuário do Windows que salvou a senha do Yahoo.
2. Execute `ativar_segundo_plano.bat` e confirme com **S**. O script inicia o processo imediatamente e cria um atalho `MonitorEmailYahoo.lnk` na pasta Inicializar do usuário. Se o Windows bloquear o atalho, o instalador informa que a ativação vale só para a sessão atual.
3. Execute `iniciar.bat`. Logo abaixo do título **Visão geral**, a faixa indica **Segundo plano ativo** ou **Segundo plano inativo**. O painel verifica o processo a cada 15 segundos. Se as consultas estiverem pausadas, a mesma faixa orienta como reativá-las. Confira também a hora da última sincronização.
4. Para pausar as consultas, desmarque a atualização automática em **Configurações**. Para parar o processo e remover o atalho de inicialização, use `desativar_segundo_plano.bat`. Uma consulta em andamento termina antes da parada.

O processo usa `pythonw.exe` e verifica a cada minuto se chegou a hora de consultar o Yahoo. O Windows precisa estar com a sessão do usuário aberta e o computador acordado. Quando o segundo plano está ativo, o painel mostra os resultados e permite antecipar a consulta com **Sincronizar agora**. Com o segundo plano desligado, as consultas automáticas dependem do painel aberto.

Quem instalou a tarefa `MonitorEmailYahoo` pelo método antigo pode desativá-la no Agendador de Tarefas. O comando anterior `python -m core.scheduled_sync` continua disponível para executar um ciclo. Ao mudar a pasta ou atualizar os arquivos, desative o segundo plano antes e reative depois.

## Processamento de documentos

Na página **Documentos**, clique em **Processar fila de anexos** para analisar mensagens que já foram importadas. Em cada ciclo de sincronização automático ou manual, o sistema também processa até 10 mensagens que ainda tenham anexos pendentes. A rotina:

- baixa a mensagem com `BODY.PEEK[]` em conexão somente leitura;
- não muda a marcação lida/não lida;
- aceita anexos com extensão `.xml` e `.pdf`;
- limita cada mensagem a 25 MB e cada arquivo a 15 MB;
- usa parser XML protegido contra entidades externas;
- extrai texto PDF até 60 páginas e 80 mil caracteres;
- não executa anexos, não abre links e não aplica OCR;
- armazena o arquivo original em `data/attachments` para download posterior.

Arquivos de outros formatos são ignorados. PDF protegido por senha, XML inválido ou mensagem acima dos limites aparece com indicação de erro/limitação. A fila permite tentar novamente itens com falha.

## IA local opcional (Ollama)

A IA fica desativada por padrão. Para habilitar:

1. Instale o Ollama pelo site oficial: https://ollama.com/download/windows
2. Inicie o Ollama e baixe um modelo pelo PowerShell, por exemplo: `ollama pull llama3.2:3b`.
3. No Monitor, abra **Configurações**, confirme que o Ollama foi detectado, habilite a opção de IA e selecione o modelo instalado.
4. Na mensagem desejada, use **Gerar/atualizar resumo local**.

O Monitor chama apenas o serviço local `http://127.0.0.1:11434`. Não há chave de API nem chamada direta a um servidor de IA externo. Use modelos realmente locais, sem roteamento cloud no Ollama. A IA pode errar e nunca aprova pagamentos, envia respostas ou altera a classificação de prioridade automaticamente.

## Dados, privacidade e segurança

- Senha Yahoo: Gerenciador de Credenciais do Windows via `keyring`.
- Configuração: `data/config.json` (não contém a senha).
- Banco: `data/monitor.db`.
- Anexos: `data/attachments/`.
- Servidor web vinculado a `127.0.0.1`, não à rede local.
- Banco e anexos ficam em arquivos locais e **não são criptografados pelo aplicativo**. Proteja o acesso do Windows com conta individual/senha e mantenha backup seguro. Não coloque a pasta de dados em pasta pública/compartilhada.
- Como o sistema altera a flag de leitura das mensagens novas, revise as prioridades classificadas periodicamente. A aplicação em lote a mensagens antigas foi retirada da interface para preservar a organização manual inicial da caixa.
- A regra pode errar a classificação. Mensagens novas importantes classificadas incorretamente como Normal podem ser marcadas como lidas na primeira análise; revise periodicamente a Caixa monitorada. Se você corrigir manualmente o estado de leitura no Yahoo depois disso, o monitor não o sobrescreverá.
- O monitor não substitui o arquivo fiscal oficial nem a conferência humana.

## Testes

A versão 0.5 inclui testes automatizados para linha de base, política aplicada uma única vez e migração de checkpoints; a versão 0.4 incluía 29 testes automatizados para classificação, parsing HTML, resumo curto, status IMAP, migração de pendências e processamento de documentos. Com o ambiente virtual ativado:

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Os testes automatizados verificam parsing de HTML sem CSS, status remoto de leitura, gravação apenas da flag `\\Seen`, migração do status de acompanhamento, política de prioridade e processamento de documentos.

## Limitações conhecidas

- Com o painel fechado, ative o segundo plano no usuário do Windows que salvou a senha.
- Consulta apenas a pasta INBOX; outras pastas/arquivados não são consultados automaticamente.
- O status de leitura monitorado é atualizado por consulta IMAP na próxima sincronização; uma alteração manual feita no Yahoo pode levar até o próximo ciclo para aparecer no painel.
- Busca de mensagens utiliza o texto importado/prévia; a busca completa dos anexos está na página Documentos.
- Extração fiscal foi preparada para campos comuns de NF-e, mas não substitui validador fiscal e pode não reconhecer todos os leiautes/versões XML.
- PDF escaneado pode não conter texto extraível; OCR fica para uma etapa posterior.
- Resumos de IA são auxiliares e exigem validação humana.
