from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
import sys

import pandas as pd
import streamlit as st

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from core.config import (
    load_config, save_config, update_config, get_saved_password,
    save_password, delete_password,
)
from core.storage import (
    init_db, get_metrics, list_messages, get_message, update_status,
    get_sync_state, category_counts, complete_review,
    get_attachment_queue, list_attachments, get_attachments_for_message,
    get_attachment, reset_failed_attachment_processing, save_ai_summary,
)
from core.background import background_active, worker_error
from core.yahoo_imap import YahooImapClient, MAILBOX
from core.sync import SyncBusy, sync_error_message, synchronize_and_process_documents, sync_due, is_overdue, process_documents
from core.document_processor import safe_attachment_path
from core.ollama_local import list_local_models, analyze_email_local
from core.message_summary import summarize_email

st.set_page_config(page_title="Monitor de E-mails | Contabilidade", page_icon="📬", layout="wide")
init_db()

st.markdown(
    """
    <style>
      .block-container {padding-top: 4.5rem; padding-bottom: 2rem;}
      div[data-testid="stMetric"] {background: #f5f7fa; padding: 13px 15px; border-radius: 10px;}
      .small-note {color: #6b7280; font-size: .88rem;}
    </style>
    """,
    unsafe_allow_html=True,
)

config = load_config()
email_address = config.get("email", "")
saved_password = get_saved_password(email_address) if email_address else None

st.sidebar.title("📬 Monitor de E-mails")
st.sidebar.caption("Contabilidade · execução local · v0.5")
if email_address:
    st.sidebar.caption(email_address)
page = st.sidebar.radio(
    "Navegação",
    ["Visão geral", "Caixa monitorada", "Documentos", "Configurações"],
    label_visibility="collapsed",
)
st.sidebar.divider()
st.sidebar.caption("Yahoo · regra aplicada uma vez a novas mensagens · dados locais")


def test_connection(address: str, password: str) -> dict:
    client = YahooImapClient(address, password)
    try:
        # Confere também se o Yahoo aceita SELECT em leitura/gravação, sem alterar mensagens.
        return client.connect(readonly=False)
    finally:
        client.close()


@st.fragment(run_every=timedelta(seconds=15))
def show_background_status() -> None:
    running = background_active()
    status = "Segundo plano ativo" if running else "Segundo plano inativo"
    if running and (error := worker_error()):
        st.error(f"**{status}** · Falha registrada em {error}. Confira a instalação.")
        return

    if not config.get("auto_sync_enabled", True):
        detail = "Consultas automáticas pausadas. Ative a atualização em Configurações."
    elif not email_address or not saved_password:
        detail = "Conecte a conta Yahoo em Configurações para iniciar as consultas."
    elif running:
        detail = "O monitor continua consultando o Yahoo com o navegador e o terminal fechados."
    else:
        detail = "As consultas dependem do painel aberto. Execute ativar_segundo_plano.bat para ativar."
    display = st.success if running else st.info
    display(f"**{status}** · {detail}")


def maybe_auto_sync() -> None:
    if not email_address or not saved_password or not config.get("auto_sync_enabled", True):
        return
    interval = int(config.get("auto_sync_interval_minutes", 15))

    @st.fragment(run_every=timedelta(minutes=1))
    def _periodic_sync_fragment() -> None:
        active = load_config()
        if active != config or get_saved_password(email_address) != saved_password:
            st.rerun()
        latest = get_sync_state(email_address, MAILBOX)
        stamp = (email_address, (latest or {}).get("last_sync"))
        if st.session_state.get("sync_stamp", stamp) != stamp:
            st.session_state.sync_stamp = stamp
            st.rerun()
        st.session_state.sync_stamp = stamp
        if background_active():
            if page != "Visão geral":
                st.caption("Segundo plano ativo.")
            return
        if sync_due(email_address, interval):
            try:
                with st.spinner("Atualização automática: consultando novas mensagens do Yahoo..."):
                    result = synchronize_and_process_documents(
                        email_address, saved_password, int(config.get("initial_import_limit", 100)),
                        manage_read_status=bool(config.get("auto_manage_read_status", True)),
                        interval_minutes=interval,
                    )
                if result is None:
                    st.caption("O monitor já iniciou esta consulta em outra sessão. O painel será atualizado ao concluir.")
                    return
                imported, failed_count, errors, processed_docs, saved_docs, document_errors, marked_read, marked_unread = result
                st.session_state["last_auto_sync_message"] = (
                    f"Atualização automática concluída: {imported} mensagem(ns) nova(s); "
                    f"{marked_read} com status definido como lida(s) e {marked_unread} como não lida(s); "
                    f"{saved_docs} documento(s) XML/PDF processado(s)."
                )
                if failed_count or document_errors:
                    st.session_state["last_auto_sync_message"] += " Algumas mensagens/anexos precisam de nova tentativa."
                    st.session_state["last_auto_sync_errors"] = errors + document_errors
                st.session_state.pop("sync_stamp", None)
                st.rerun()
            except Exception as exc:
                st.warning(f"Falha na atualização automática: {sync_error_message(exc)[:220]}")

    _periodic_sync_fragment()


@st.dialog("Texto da mensagem")
def show_message_text(message: dict) -> None:
    client = YahooImapClient(email_address, saved_password)
    try:
        with st.spinner("Lendo a mensagem no Yahoo..."):
            client.connect(readonly=True)
            body = client.fetch_message_text(message)
        st.text(message["subject"])
        if body:
            st.text(body)
        else:
            st.info("Sem texto visível. Confira o conteúdo original e os anexos no Yahoo.")
    except Exception as exc:
        st.error(f"Falha ao abrir a mensagem. {exc}")
    finally:
        client.close()


def render_message_attachments(message_id: int) -> None:
    attachments = get_attachments_for_message(message_id)
    if not attachments:
        return
    st.markdown("**Documentos extraídos desta mensagem**")
    for attachment in attachments:
        st.write(f"{attachment['original_name']} · {attachment['extension'].upper()} · {attachment['size_bytes'] / 1024:.1f} KB")
        st.caption(attachment["extraction_status"])
        extracted_data = attachment.get("extracted_data", {})
        if extracted_data:
            for key, value in extracted_data.items():
                st.write(f"**{key}:** {value}")
        if attachment.get("extracted_text"):
            with st.expander("Ver texto extraído"):
                st.text(attachment["extracted_text"][:12000])
        try:
            path = safe_attachment_path(attachment["stored_path"])
            if path.is_file():
                st.download_button(
                    "Baixar arquivo original",
                    data=path.read_bytes(),
                    file_name=attachment["original_name"],
                    mime=attachment["mime_type"],
                    key=f"download_msg_{attachment['id']}",
                )
        except (OSError, ValueError) as exc:
            st.warning(f"Arquivo local indisponível: {exc}")


def render_ai_summary(message: dict) -> None:
    if message.get("ai_summary"):
        try:
            parsed = json.loads(message["ai_summary"])
            st.markdown("**Resumo gerado pela IA local**")
            st.write(parsed.get("resumo", ""))
            if parsed.get("pontos_importantes"):
                st.markdown("**Pontos importantes**")
                for item in parsed["pontos_importantes"]:
                    st.write(f"• {item}")
            if parsed.get("providencia_sugerida"):
                st.info("Sugestão para revisão humana: " + parsed["providencia_sugerida"])
        except (json.JSONDecodeError, TypeError):
            st.text(message["ai_summary"])
        if message.get("ai_analyzed_at"):
            st.caption(f"Análise local realizada em {message['ai_analyzed_at'].replace('T', ' ')[:16]}")


def analyze_selected_message(message: dict) -> None:
    model = str(config.get("ollama_model", "llama3.2:3b"))
    attachment_text = "\n\n".join(
        item.get("extracted_text", "") for item in get_attachments_for_message(int(message["id"]))
    )
    result = analyze_email_local(
        model=model,
        subject=message.get("subject", ""),
        sender=message.get("sender_email", ""),
        body=message.get("snippet", ""),
        attachment_text=attachment_text,
    )
    save_ai_summary(int(message["id"]), json.dumps(result, ensure_ascii=False))


# O painel reflete também os ciclos iniciados fora do navegador.
if page == "Visão geral":
    st.title("Visão geral")
    show_background_status()

if page in {"Visão geral", "Caixa monitorada", "Documentos"}:
    maybe_auto_sync()
    last_auto_message = st.session_state.pop("last_auto_sync_message", None)
    last_auto_errors = st.session_state.pop("last_auto_sync_errors", [])
    if last_auto_message:
        if last_auto_message.startswith("Falha"):
            st.warning(last_auto_message)
        else:
            st.caption(last_auto_message)
        for error in last_auto_errors:
            st.caption(error)

if page == "Configurações":
    st.title("Configurações")
    st.caption("Conexão Yahoo, atualização automática e análise local opcional.")

    st.subheader("Conta Yahoo")
    st.write("A senha de aplicativo fica no Gerenciador de Credenciais do Windows. O programa não precisa da senha normal da conta.")
    with st.form("account_setup"):
        new_email = st.text_input("E-mail Yahoo", value=email_address, placeholder="usuario@yahoo.com.br")
        app_password = st.text_input(
            "Senha de aplicativo do Yahoo", type="password",
            help="Deixe em branco para manter a credencial já salva.",
        )
        initial_limit = st.number_input(
            "Quantidade de mensagens antigas na primeira importação",
            min_value=10, max_value=500, value=int(config.get("initial_import_limit", 100)), step=10,
        )
        submit_account = st.form_submit_button("Testar conexão e salvar", type="primary", use_container_width=True)
    if submit_account:
        if "@" not in new_email or not new_email.strip():
            st.error("Informe um endereço de e-mail válido.")
        else:
            password_to_test = app_password.strip() or get_saved_password(new_email.strip())
            if not password_to_test:
                st.error("Informe a senha de aplicativo do Yahoo.")
            else:
                try:
                    with st.spinner("Testando conexão segura com o Yahoo..."):
                        result = test_connection(new_email.strip(), password_to_test)
                    save_config(new_email.strip(), int(initial_limit))
                    save_password(new_email.strip(), password_to_test)
                    st.success(
                        f"Conexão confirmada. Pasta {result['mailbox']} encontrada com "
                        f"{result['messages_on_server']} mensagens no servidor."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"Não foi possível conectar: {exc}")

    st.divider()
    st.subheader("Atualização automática")
    with st.form("auto_sync_settings"):
        auto_enabled = st.checkbox(
            "Ativar as consultas automáticas do monitor",
            value=bool(config.get("auto_sync_enabled", True)),
        )
        interval = st.select_slider(
            "Intervalo de atualização",
            options=[5, 10, 15, 30, 60, 120],
            value=int(config.get("auto_sync_interval_minutes", 15)),
            format_func=lambda value: f"A cada {value} minutos" if value < 60 else f"A cada {value // 60} hora(s)",
        )
        save_auto = st.form_submit_button("Salvar atualização automática")
    if save_auto:
        update_config(auto_sync_enabled=auto_enabled, auto_sync_interval_minutes=int(interval))
        st.success("Preferências de atualização salvas.")
        st.rerun()
    if background_active():
        st.caption("Processo em segundo plano em execução. Use desativar_segundo_plano.bat para encerrá-lo.")
    else:
        st.caption("Execute ativar_segundo_plano.bat para consultar o Yahoo com o navegador e o terminal fechados.")

    st.divider()
    st.subheader("Status de leitura no Yahoo")
    st.write(
        "Na primeira sincronização, o monitor importa os e-mails que já existem sem alterar a leitura no Yahoo. "
        "Depois desse marco, a regra é aplicada uma única vez às mensagens realmente novas: Alta/Atenção ficam não lidas e Normal fica lida. Prévia vazia ou no limite de leitura vai para revisão e preserva a leitura no Yahoo. "
        "Se você alterar manualmente o status de uma mensagem no Yahoo, o monitor respeita sua escolha nas próximas sincronizações."
    )
    with st.form("read_status_policy_settings"):
        auto_manage_read_status = st.checkbox(
            "Aplicar automaticamente essa regra apenas às mensagens novas após a primeira sincronização",
            value=bool(config.get("auto_manage_read_status", True)),
        )
        save_read_policy = st.form_submit_button("Salvar regra de leitura")
    if save_read_policy:
        update_config(auto_manage_read_status=auto_manage_read_status)
        st.success("Regra de leitura salva.")
        st.rerun()
    st.caption(
        r"A primeira importação é uma linha de base e não altera mensagens que já estavam no Yahoo. "
        r"Depois, a regra é aplicada uma única vez por mensagem nova; mudanças manuais posteriores são preservadas. "
        r"O programa altera somente a flag \Seen: não exclui, move, envia nem modifica o conteúdo."
    )

    st.divider()
    st.subheader("Inteligência artificial local (opcional)")
    st.write("É possível usar Ollama para gerar resumos e pontos importantes. O modelo precisa estar instalado e executar localmente no próprio computador. O aplicativo chama apenas o servidor local; não escolha modelos cloud/remotos.")
    models = list_local_models()
    if models:
        st.success("Ollama encontrado neste computador.")
    else:
        st.info("Ollama não foi detectado em http://127.0.0.1:11434. A classificação por regras continua funcionando normalmente.")
    with st.form("ollama_settings"):
        ollama_enabled = st.checkbox(
            "Habilitar o botão de resumo por IA local",
            value=bool(config.get("ollama_enabled", False)),
        )
        current_model = str(config.get("ollama_model", "llama3.2:3b"))
        if models:
            model = st.selectbox("Modelo instalado", options=models, index=models.index(current_model) if current_model in models else 0)
        else:
            model = st.text_input("Nome do modelo Ollama", value=current_model, help="Exemplo: llama3.2:3b. O modelo precisa estar instalado no Ollama.")
        save_ollama = st.form_submit_button("Salvar preferências de IA local")
    if save_ollama:
        update_config(ollama_enabled=ollama_enabled, ollama_model=model.strip())
        st.success("Preferências de IA local salvas.")
        st.rerun()
    st.link_button("Site oficial do Ollama", "https://ollama.com/download/windows")
    st.caption("A IA fornece resumos auxiliares, não decide pagamentos, não envia respostas e não substitui a conferência humana. Use somente um modelo efetivamente local, sem roteamento cloud no Ollama.")

    st.divider()
    st.subheader("Parâmetros IMAP")
    st.code("Servidor: imap.mail.yahoo.com\nPorta: 993\nSegurança: SSL/TLS\nPasta: INBOX\nAcesso: leitura e atualização apenas da flag \\Seen", language="text")
    st.link_button("Ajuda oficial do Yahoo sobre IMAP", "https://help.yahoo.com/kb/new-yahoo-mail/imap-server-settings-yahoo-mail-sln4075.html")
    if email_address and saved_password:
        st.divider()
        st.subheader("Credencial salva")
        st.caption("Para substituir a senha, informe uma nova no formulário da conta. A remoção não altera a senha do Yahoo.")
        if st.button("Remover senha salva deste computador", type="secondary"):
            delete_password(email_address)
            st.success("Credencial removida do Gerenciador de Credenciais.")
            st.rerun()

elif not email_address or not saved_password:
    if page != "Visão geral":
        st.title("Bem-vindo ao Monitor de E-mails")
    st.info("Abra **Configurações** no menu esquerdo para conectar a conta Yahoo.")

elif page == "Visão geral":
    st.caption("Mensagens e documentos da conta selecionada.")
    st.caption("Leitura no Yahoo e pendências do monitor são controles separados. O indicador de não lidos considera somente as mensagens já importadas e é atualizado a cada sincronização.")
    if config.get("auto_manage_read_status", True):
        st.info("Regra ativa somente para mensagens novas: Alta/Atenção = não lida; Normal = lida. Prévia vazia ou no limite de leitura vai para revisão e preserva a leitura no Yahoo. O lote inicial e alterações manuais são preservados.")
    else:
        st.caption("A atualização automática do status de leitura está desativada nas Configurações.")
    col_sync, col_note = st.columns([1, 3])
    with col_sync:
        if st.button("↻ Sincronizar agora", type="primary", use_container_width=True):
            try:
                with st.spinner("Consultando mensagens novas no Yahoo..."):
                    imported, failed_count, errors, processed_docs, saved_docs, document_errors, marked_read, marked_unread = synchronize_and_process_documents(
                        email_address, saved_password, int(config.get("initial_import_limit", 100)),
                        manage_read_status=bool(config.get("auto_manage_read_status", True)),
                    )
                st.success(
                    f"Sincronização concluída: {imported} mensagem(ns) importada(s)/tentada(s); "
                    f"{marked_read} com status definido como lida(s) e {marked_unread} como não lida(s); "
                    f"{saved_docs} documento(s) XML/PDF processado(s)."
                )
                if failed_count or document_errors:
                    st.warning("Algumas mensagens/anexos não puderam ser processados e serão apresentados para revisão.")
                    for error in (errors + document_errors):
                        st.caption(error)
                st.rerun()
            except SyncBusy:
                st.info("O monitor já está atualizando esta conta. Aguarde a conclusão para iniciar outra consulta.")
            except Exception as exc:
                st.error(f"Erro na sincronização: {exc}")
    with col_note:
        state = get_sync_state(email_address, MAILBOX)
        if config.get("auto_sync_enabled", True):
            st.caption(f"Atualização automática a cada {config['auto_sync_interval_minutes']} minutos.")
        else:
            st.caption("Atualização automática desativada. Use o botão para consultar mensagens novas.")
        last_success = (state or {}).get("last_success")
        if last_success:
            st.caption(f"Última sincronização bem-sucedida em {last_success[:16].replace('T', ' ')}")
        else:
            st.caption("Aguardando a primeira sincronização completa.")
        last_attempt = (state or {}).get("last_sync")
        if last_attempt and last_attempt != last_success:
            st.caption(f"Última tentativa em {last_attempt[:16].replace('T', ' ')}")
        if state and state["last_error"]:
            st.warning(sync_error_message(state["last_error"]))
        elif config["auto_sync_enabled"] and is_overdue(last_attempt, int(config["auto_sync_interval_minutes"])):
            st.info("O próximo ciclo está pendente. Você também pode usar Sincronizar agora.")
        if state and state["failed_uids"]:
            count = len(state["failed_uids"])
            st.info(
                f"Fila de retomada · {count} itens para conferir. "
                "O monitor pula os já concluídos e busca os restantes na INBOX."
            )

    metrics = get_metrics(email_address, MAILBOX)
    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("Importados", metrics["total"])
    m2.metric("Não lidos monitorados", metrics["yahoo_unread"], help="Mensagens importadas que aparecem como não lidas no Yahoo na última sincronização.")
    m3.metric("Alta prioridade", metrics["high"])
    m4.metric("Atenção", metrics["attention"])
    m5.metric("Pendências abertas", metrics["pending"], help="Somente tarefas que você criou explicitamente no monitor. Não é a quantidade de e-mails não lidos.")
    m6.metric("Documentos", metrics["documents"])

    if metrics["reviewed_normal"]:
        st.caption(
            f"Das {metrics['reviewed_normal']} mensagens de prioridade Normal revisadas, "
            f"{metrics['missed_important']} foram consideradas importantes pela equipe."
        )
    if metrics["review"]:
        st.caption(f"Para revisão na Caixa monitorada · {metrics['review']} mensagens")
    if metrics["attachment_errors"]:
        st.warning(f"{metrics['attachment_errors']} falha(s) de anexos. Reprocesse em Documentos.")
    if metrics["unprocessed_attachments"]:
        st.caption(f"Fila de anexos · {metrics['unprocessed_attachments']} mensagens aguardando processamento local")
        if st.button("Processar anexos pendentes", type="primary"):
            try:
                with st.spinner("Baixando e analisando anexos XML/PDF em modo somente leitura..."):
                    processed, saved, errors = process_documents(email_address, saved_password, limit=100)
                st.success(f"Concluído: {processed} mensagem(ns) analisada(s), {saved} documento(s) salvo(s).")
                if errors:
                    st.warning("Alguns anexos não puderam ser processados:")
                    for error in errors:
                        st.caption(error)
                st.rerun()
            except SyncBusy:
                st.info("O monitor já está atualizando esta conta. Aguarde a conclusão para iniciar outra consulta.")
            except Exception as exc:
                st.error(f"Falha ao processar anexos: {exc}")

    st.subheader("Mensagens recentes")
    recent = list_messages(limit=8, account=email_address, mailbox=MAILBOX)
    if not recent:
        st.info("Ainda não há mensagens importadas. Clique em Sincronizar agora.")
    else:
        frame = pd.DataFrame([
            {
                "Recebido": row["received_at"].replace("T", " ")[:16],
                "Remetente": row["sender_name"] or row["sender_email"],
                "Assunto": row["subject"], "Categoria": row["category"],
                "Prioridade": row["priority"], "Leitura no Yahoo": row.get("yahoo_read_status", "Não sincronizado"),
                "Acompanhamento": row["status"],
            }
            for row in recent
        ])
        st.dataframe(frame, hide_index=True, use_container_width=True)
    cats = category_counts(email_address, MAILBOX)
    if cats:
        st.subheader("Distribuição por categoria")
        st.bar_chart(pd.DataFrame(cats, columns=["Categoria", "Mensagens"]).set_index("Categoria"))

elif page == "Caixa monitorada":
    st.title("Caixa monitorada")
    st.caption("Pesquisa local nas mensagens importadas. Abra os detalhes para consultar o texto completo.")
    with st.form("filters"):
        f1, f2, f3, f4, f5 = st.columns([2, 1.5, 1, 1, 1])
        search = f1.text_input("Pesquisar", placeholder="Assunto, remetente ou conteúdo...")
        category = f2.selectbox("Categoria", ["Todas", "Notas fiscais e XML", "Fiscal e contábil", "Financeiro", "Fornecedores", "Outros"])
        priority = f3.selectbox("Prioridade", ["Todas", "Alta", "Atenção", "Normal"])
        status = f4.selectbox("Acompanhamento", ["Todos", "Sem pendência", "Pendente", "Resolvido"])
        period = f5.selectbox("Período", ["Qualquer período", "Últimos 7 dias", "Últimos 30 dias", "Últimos 90 dias"])
        unread_only = st.checkbox("Somente não lidos no Yahoo")
        review_only = st.checkbox("Somente mensagens para revisão")
        st.form_submit_button("Aplicar filtros", use_container_width=True)
    result_limit = st.select_slider("Mensagens exibidas", options=[50, 100, 200], value=100)
    date_from = None
    date_to = date.today().isoformat()
    if period == "Últimos 7 dias":
        date_from = (date.today() - timedelta(days=6)).isoformat()
    elif period == "Últimos 30 dias":
        date_from = (date.today() - timedelta(days=29)).isoformat()
    elif period == "Últimos 90 dias":
        date_from = (date.today() - timedelta(days=89)).isoformat()
    else:
        date_to = None
    filters = (email_address, search, category, priority, status, period, unread_only, review_only, result_limit)
    if st.session_state.get("inbox_filters") != filters:
        st.session_state.inbox_filters = filters
        st.session_state.inbox_page = 0
    page_index = st.session_state.inbox_page
    messages = list_messages(
        search, category, priority, status, limit=result_limit + 1,
        date_from=date_from, date_to=date_to, account=email_address, mailbox=MAILBOX,
        unread_only=unread_only, review_only=review_only, offset=page_index * result_limit,
    )
    if not messages and page_index:
        st.session_state.inbox_page -= 1
        st.rerun()
    if not messages:
        st.info("Nenhuma mensagem corresponde aos filtros.")
    else:
        previous, current, following = st.columns([1, 2, 1])
        if previous.button("Anterior", disabled=page_index == 0):
            st.session_state.inbox_page -= 1
            st.rerun()
        if following.button("Próxima", disabled=len(messages) <= result_limit):
            st.session_state.inbox_page += 1
            st.rerun()
        messages = messages[:result_limit]
        current.caption(f"Página {page_index + 1} · {len(messages)} mensagem(ns)")
        table = pd.DataFrame([
            {
                "Recebido": row["received_at"].replace("T", " ")[:16],
                "Remetente": row["sender_name"] or row["sender_email"],
                "Assunto": row["subject"], "Categoria": row["category"],
                "Prioridade": row["priority"], "Leitura no Yahoo": row.get("yahoo_read_status", "Não sincronizado"),
                "Revisar": "Sim" if row["review_reason"] else "",
                "Anexo": "Sim" if row["has_attachment"] else "Não",
                "Acompanhamento": row["status"],
            } for row in messages
        ])
        st.dataframe(table, hide_index=True, use_container_width=True)
        options = {f"#{row['id']} · {row['subject'][:90]} · {row['sender_email']}": row["id"] for row in messages}
        selected_label = st.selectbox("Abrir detalhes da mensagem", list(options.keys()))
        selected = get_message(options[selected_label])
        if selected:
            st.divider()
            st.subheader(selected["subject"])
            read, yahoo = st.columns(2)
            if read.button("Ler texto completo", key=f"body_{selected['id']}"):
                show_message_text(selected)
            yahoo.link_button("Abrir Yahoo Mail", "https://mail.yahoo.com/")
            with st.expander("Copiar assunto para buscar no Yahoo"):
                st.code(selected["subject"], language=None)
            if selected["review_reason"]:
                st.warning(selected["review_reason"])
            if selected["review_reason"] or selected["priority"] == "Normal":
                if selected["review_important"] is not None:
                    verdict = "Importante" if selected["review_important"] else "Rotina"
                    st.caption(f"Revisão local concluída · {verdict}")
                with st.expander("Registrar revisão local", expanded=bool(selected["review_reason"])):
                    st.caption("A revisão registra sua avaliação e preserva a leitura no Yahoo.")
                    important, routine = st.columns(2)
                    if important.button("Importante", key=f"important_{selected['id']}"):
                        complete_review(selected["id"], True)
                        st.rerun()
                    if routine.button("Rotina", key=f"routine_{selected['id']}"):
                        complete_review(selected["id"], False)
                        st.rerun()
            st.write(f"**De:** {selected['sender_name']} ({selected['sender_email']})")
            st.write(f"**Recebido:** {selected['received_at'].replace('T', ' ')}")
            c1, c2, c3 = st.columns(3)
            c1.write(f"**Categoria:** {selected['category']}")
            c2.write(f"**Prioridade:** {selected['priority']}")
            c3.write(f"**Anexo detectado:** {'Sim' if selected['has_attachment'] else 'Não'}")
            st.caption(f"Status de leitura no Yahoo: **{selected.get('yahoo_read_status', 'Não sincronizado')}**")
            if selected.get("yahoo_status_error"):
                st.warning("Não foi possível atualizar a marcação no Yahoo: " + selected["yahoo_status_error"])
            st.info(selected["reason"])
            st.write(f"**Ação sugerida pelas regras:** {selected['suggested_action']}")
            st.markdown("**Resumo do e-mail**")
            st.write(summarize_email(selected.get("snippet", "")))
            st.caption("Para ver a formatação original, abra o Yahoo Mail.")

            if selected["has_attachment"]:
                attachments = get_attachments_for_message(int(selected["id"]))
                if attachments:
                    render_message_attachments(int(selected["id"]))
                elif selected.get("attachment_error"):
                    st.warning("Falha anterior no processamento do anexo: " + selected["attachment_error"])
                else:
                    st.caption("Anexo detectado, mas ainda não processado. Use a página Documentos para processar a fila.")

            if config.get("ollama_enabled", False):
                with st.expander("Resumo com IA local"):
                    render_ai_summary(selected)
                    if st.button("Gerar/atualizar resumo local", key=f"ai_{selected['id']}"):
                        try:
                            with st.spinner("Analisando no modelo local Ollama..."):
                                analyze_selected_message(selected)
                            st.success("Resumo gerado localmente.")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Não foi possível gerar o resumo: {exc}")
            if selected["status"] == "Pendente":
                new_status = "Resolvido"
                button_label = "Marcar pendência como resolvida"
                button_type = "primary"
            elif selected["status"] == "Resolvido":
                new_status = "Pendente"
                button_label = "Reabrir pendência"
                button_type = "secondary"
            else:
                new_status = "Pendente"
                button_label = "＋ Criar pendência para esta mensagem"
                button_type = "primary"
            if st.button(button_label, type=button_type):
                update_status(selected["id"], new_status)
                st.success("Acompanhamento atualizado: " + new_status + ".")
                st.rerun()

elif page == "Documentos":
    st.title("Documentos")
    st.caption("Anexos XML e PDF baixados e analisados localmente. A leitura dos anexos usa BODY.PEEK; o status do e-mail segue a regra de prioridade aplicada na sincronização.")
    metrics = get_metrics(email_address, MAILBOX)
    a, b, c = st.columns(3)
    a.metric("Documentos salvos", metrics["documents"])
    b.metric("Mensagens aguardando", metrics["unprocessed_attachments"])
    c.metric("Mensagens com anexos", metrics["attachments"])
    queue = get_attachment_queue(email_address, MAILBOX, 1)
    if queue:
        col1, col2 = st.columns([1, 2])
        with col1:
            if st.button("Processar fila de anexos", type="primary", use_container_width=True):
                try:
                    with st.spinner("Lendo mensagens e extraindo XML/PDF..."):
                        processed, saved, errors = process_documents(email_address, saved_password, limit=100)
                    st.success(f"{processed} mensagem(ns) processada(s); {saved} arquivo(s) XML/PDF encontrado(s).")
                    if errors:
                        st.warning("Ocorreram limitações em alguns anexos:")
                        for error in errors:
                            st.caption(error)
                    st.rerun()
                except SyncBusy:
                    st.info("O monitor já está atualizando esta conta. Aguarde a conclusão para iniciar outra consulta.")
                except Exception as exc:
                    st.error(f"Erro no processamento: {exc}")
        with col2:
            st.caption("A leitura dos anexos usa BODY.PEEK e preserva o status no Yahoo.")
    with st.expander("Mensagens com erro no processamento"):
        if st.button("Tentar novamente os itens com erro"):
            reset_count = reset_failed_attachment_processing(email_address, MAILBOX)
            st.success(f"{reset_count} mensagem(ns) devolvida(s) à fila.")
            st.rerun()
        errors_rows = list_messages(account=email_address, mailbox=MAILBOX, attachment_errors_only=True)
        if errors_rows:
            for row in errors_rows:
                st.write(f"**{row['subject']}** — {row['attachment_error']}")
        else:
            st.caption("Nenhum erro registrado.")

    with st.form("document_filters"):
        d1, d2 = st.columns([3, 1])
        doc_search = d1.text_input("Pesquisar documentos", placeholder="Nome do arquivo, assunto ou texto extraído...")
        doc_type = d2.selectbox("Tipo", ["Todos", "xml", "pdf"])
        st.form_submit_button("Pesquisar", use_container_width=True)
    documents = list_attachments(doc_search, doc_type, limit=300, account=email_address, mailbox=MAILBOX)
    if not documents:
        st.info("Nenhum XML ou PDF processado ainda. Clique em Processar fila de anexos para analisar os anexos das mensagens importadas.")
    else:
        st.dataframe(pd.DataFrame([
            {
                "Data do e-mail": row["received_at"].replace("T", " ")[:16],
                "Arquivo": row["original_name"],
                "Tipo": row["extension"].upper(),
                "Assunto": row["subject"],
                "Nº documento": row.get("extracted_data", {}).get("Número da nota", ""),
                "Valor": row.get("extracted_data", {}).get("Valor total", ""),
                "Situação da extração": row["extraction_status"],
            } for row in documents
        ]), hide_index=True, use_container_width=True)
        labels = {f"{row['original_name']} · {row['subject'][:80]}": row["id"] for row in documents}
        chosen = st.selectbox("Consultar documento", list(labels.keys()))
        selected_doc = get_attachment(labels[chosen])
        if selected_doc:
            st.divider()
            st.subheader(selected_doc["original_name"])
            st.caption(selected_doc["extraction_status"])
            details = selected_doc.get("extracted_data", {})
            if details:
                left, right = st.columns(2)
                entries = list(details.items())
                for index, (key, value) in enumerate(entries):
                    (left if index % 2 == 0 else right).write(f"**{key}:** {value}")
            if selected_doc.get("extracted_text"):
                with st.expander("Texto extraído do arquivo", expanded=True):
                    st.text(selected_doc["extracted_text"][:20000])
            try:
                file_path = safe_attachment_path(selected_doc["stored_path"])
                if file_path.is_file():
                    st.download_button(
                        "Baixar documento original", data=file_path.read_bytes(),
                        file_name=selected_doc["original_name"], mime=selected_doc["mime_type"],
                        key=f"download_doc_{selected_doc['id']}",
                    )
            except (OSError, ValueError) as exc:
                st.error(f"Arquivo local indisponível: {exc}")
