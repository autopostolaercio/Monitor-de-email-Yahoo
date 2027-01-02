from __future__ import annotations

import json
from datetime import date, datetime, timedelta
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
    get_sync_state, save_sync_state, save_message, category_counts,
    get_attachment_queue, list_attachments, get_attachments_for_message,
    get_attachment, mark_attachments_processed, reset_failed_attachment_processing,
    save_ai_summary, get_messages_for_yahoo_status_sync, update_yahoo_read_status,
    refresh_yahoo_read_status, is_read_policy_applied, mark_read_policy_applied,
)
from core.yahoo_imap import YahooImapClient, MAILBOX
from core.read_policy import should_mark_as_read, yahoo_read_status_label, should_apply_read_policy
from core.document_processor import process_pending_attachments, safe_attachment_path
from core.ollama_local import list_local_models, analyze_email_local
from core.message_summary import summarize_email

st.set_page_config(page_title="Monitor de E-mails | Contabilidade", page_icon="📬", layout="wide")
init_db()

st.markdown(
    """
    <style>
      .block-container {padding-top: 1.5rem; padding-bottom: 2rem;}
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


def synchronize(
    address: str,
    password: str,
    initial_limit: int,
    manage_read_status: bool = True,
) -> tuple[int, int, list[str], int, int]:
    r"""Importa o lote inicial sem tocar nas flags e aplica a regra uma vez só em novos UIDs."""
    client = YahooImapClient(address, password)
    imported = 0
    failed: list[int] = []
    errors: list[str] = []
    marked_read = 0
    marked_unread = 0
    message_db_id: int | None = None
    try:
        client.connect(readonly=not manage_read_status)
        state = get_sync_state(address, MAILBOX)

        if state is None or str(state["uidvalidity"]) != str(client.uidvalidity):
            # Linha de base: mensagens que já estavam na caixa antes do monitor.
            # Elas são importadas para pesquisa, mas o status que o usuário definiu no Yahoo é preservado.
            all_uids = client.search_all_uids()
            candidates = all_uids[-initial_limit:]
            baseline_uid = max(all_uids) if all_uids else 0
            last_uid = baseline_uid
            retry_uids: list[int] = []
        else:
            last_uid = int(state["last_uid"])
            stored_baseline = state.get("baseline_uid")
            baseline_uid = int(last_uid if stored_baseline is None or int(stored_baseline) < 0 else stored_baseline)
            retry_uids = state.get("failed_uids", [])
            new_uids = client.search_uids_after(last_uid)
            candidates = sorted(set(retry_uids + new_uids))

        for uid in candidates:
            message_db_id = None
            try:
                policy_eligible = int(uid) > baseline_uid
                message = client.fetch_message(uid)
                # UIDs do lote inicial não recebem regra automática. Mensagens novas ficam
                # pendentes de aplicar a regra até o STORE ser confirmado pelo Yahoo.
                message["read_policy_applied"] = int(not (policy_eligible and manage_read_status))
                message_db_id = save_message(message)

                apply_policy = (
                    manage_read_status
                    and should_apply_read_policy(
                        uid, baseline_uid, is_read_policy_applied(message_db_id)
                    )
                )
                if apply_policy:
                    # Alta/Atenção ficam não lidas; Normal fica lida.
                    is_read = should_mark_as_read(message.get("priority", ""))
                    client.set_seen(uid, is_read=is_read)
                    update_yahoo_read_status(message_db_id, yahoo_read_status_label(is_read))
                    mark_read_policy_applied(message_db_id)
                    if is_read:
                        marked_read += 1
                    else:
                        marked_unread += 1
                elif not manage_read_status and not is_read_policy_applied(message_db_id):
                    # Se a automação estiver desligada, não aplicar a regra retroativamente.
                    mark_read_policy_applied(message_db_id)

                imported += 1
            except Exception as exc:
                if message_db_id is not None and manage_read_status:
                    update_yahoo_read_status(message_db_id, "Erro", str(exc))
                failed.append(uid)
                errors.append(f"UID {uid}: {str(exc)[:180]}")

        if candidates:
            last_uid = max(last_uid, max(candidates))
        # Consulta o status real do Yahoo, sem sobrescrever a flag de leitura.
        unseen_uids = client.search_unseen_uids()
        refresh_yahoo_read_status(address, MAILBOX, client.uidvalidity, unseen_uids)
        save_sync_state(
            address, MAILBOX, client.uidvalidity, last_uid, failed,
            datetime.now().astimezone().isoformat(timespec="seconds"),
            baseline_uid=baseline_uid,
        )
        return imported, len(failed), errors[:5], marked_read, marked_unread
    finally:
        client.close()


def apply_read_policy_to_existing(address: str, password: str) -> dict[str, int]:
    """Aplica a política às mensagens já importadas que ainda estão na INBOX atual."""
    client = YahooImapClient(address, password)
    totals = {"read": 0, "unread": 0, "skipped": 0, "failed": 0}
    try:
        client.connect(readonly=False)
        state = get_sync_state(address, MAILBOX)
        if not state or str(state.get("uidvalidity")) != str(client.uidvalidity):
            raise RuntimeError(
                "A versão atual da INBOX ainda não foi sincronizada. Clique em 'Sincronizar agora' e tente novamente."
            )

        remote_uids = set(client.search_all_uids())
        local_messages = get_messages_for_yahoo_status_sync(address, MAILBOX, client.uidvalidity)
        for item in local_messages:
            uid = int(item["uid"])
            if uid not in remote_uids:
                totals["skipped"] += 1
                continue
            is_read = should_mark_as_read(item.get("priority", ""))
            try:
                client.set_seen(uid, is_read=is_read)
                update_yahoo_read_status(int(item["id"]), yahoo_read_status_label(is_read))
                totals["read" if is_read else "unread"] += 1
            except Exception as exc:
                update_yahoo_read_status(int(item["id"]), "Erro", str(exc))
                totals["failed"] += 1
        return totals
    finally:
        client.close()


def synchronize_and_process_documents(
    address: str,
    password: str,
    initial_limit: int,
    manage_read_status: bool = True,
):
    imported, failed_count, errors, marked_read, marked_unread = synchronize(
        address, password, initial_limit, manage_read_status=manage_read_status
    )
    processed, files_saved, document_errors = process_pending_attachments(address, password, limit=10)
    return (
        imported, failed_count, errors, processed, files_saved, document_errors,
        marked_read, marked_unread,
    )


def sync_due(address: str, minutes: int) -> bool:
    state = get_sync_state(address, MAILBOX)
    if not state or not state.get("last_sync"):
        return True
    try:
        last = datetime.fromisoformat(str(state["last_sync"]))
        if last.tzinfo is None:
            last = last.astimezone()
        return datetime.now().astimezone() - last >= timedelta(minutes=minutes)
    except (TypeError, ValueError):
        return True


def maybe_auto_sync() -> None:
    if not email_address or not saved_password or not config.get("auto_sync_enabled", True):
        return
    interval = int(config.get("auto_sync_interval_minutes", 15))

    @st.fragment(run_every=timedelta(minutes=interval), key="monitor_periodic_sync")
    def _periodic_sync_fragment() -> None:
        if sync_due(email_address, interval):
            try:
                with st.spinner("Atualização automática: consultando novas mensagens do Yahoo..."):
                    imported, failed_count, errors, processed_docs, saved_docs, document_errors, marked_read, marked_unread = synchronize_and_process_documents(
                        email_address, saved_password, int(config.get("initial_import_limit", 100)),
                        manage_read_status=bool(config.get("auto_manage_read_status", True)),
                    )
                st.session_state["last_auto_sync_message"] = (
                    f"Atualização automática concluída: {imported} mensagem(ns) nova(s); "
                    f"{marked_read} com status definido como lida(s) e {marked_unread} como não lida(s); "
                    f"{saved_docs} documento(s) XML/PDF processado(s)."
                )
                if failed_count or document_errors:
                    st.session_state["last_auto_sync_message"] += " Algumas mensagens/anexos precisam de nova tentativa."
                    st.session_state["last_auto_sync_errors"] = errors + document_errors
                # Atualiza métricas e listas da página depois do ciclo automático.
                st.rerun()
            except Exception as exc:
                st.session_state["last_auto_sync_message"] = f"Falha na atualização automática: {str(exc)[:220]}"
                st.session_state["last_auto_sync_errors"] = []
        st.caption(f"Atualização automática ativada · próxima consulta em até {interval} minuto(s), enquanto o painel permanecer aberto.")

    _periodic_sync_fragment()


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


# A atualização automática fica ativa enquanto o painel estiver aberto no navegador.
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
            "Atualizar a caixa automaticamente enquanto o monitor estiver aberto",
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
    st.caption("A atualização automática acontece enquanto o aplicativo estiver aberto e o navegador conectado. Se o computador dormir ou o aplicativo for fechado, a consulta fica pausada.")

    st.divider()
    st.subheader("Status de leitura no Yahoo")
    st.write(
        "Na primeira sincronização, o monitor importa os e-mails que já existem sem alterar a leitura no Yahoo. "
        "Depois desse marco, a regra é aplicada uma única vez às mensagens realmente novas: Alta/Atenção ficam não lidas e Normal fica lida. "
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
    st.title("Bem-vindo ao Monitor de E-mails")
    st.info("Abra **Configurações** no menu esquerdo para conectar a conta Yahoo.")

elif page == "Visão geral":
    st.title("Visão geral")
    st.caption("Resumo das mensagens importadas e dos documentos encontrados neste computador.")
    st.caption("Leitura no Yahoo e pendências do monitor são controles separados. O indicador de não lidos considera somente as mensagens já importadas e é atualizado a cada sincronização.")
    if config.get("auto_manage_read_status", True):
        st.info("Regra ativa somente para mensagens novas: Alta/Atenção = não lida; Normal = lida. O lote inicial e alterações manuais são preservados.")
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
            except Exception as exc:
                st.error(f"Erro na sincronização: {exc}")
    with col_note:
        state = get_sync_state(email_address, MAILBOX)
        if config.get("auto_sync_enabled", True):
            st.caption(f"Atualização automática ativada · intervalo de {config.get('auto_sync_interval_minutes', 15)} minutos, enquanto o painel estiver aberto.")
        else:
            st.caption("Atualização automática desativada. Use o botão para consultar mensagens novas.")
        if state and state.get("last_sync"):
            st.caption(f"Última consulta: {str(state['last_sync']).replace('T', ' ')[:16]}")

    metrics = get_metrics()
    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("Importados", metrics["total"])
    m2.metric("Não lidos monitorados", metrics["yahoo_unread"], help="Mensagens importadas que aparecem como não lidas no Yahoo na última sincronização.")
    m3.metric("Alta prioridade", metrics["high"])
    m4.metric("Atenção", metrics["attention"])
    m5.metric("Pendências abertas", metrics["pending"], help="Somente tarefas que você criou explicitamente no monitor. Não é a quantidade de e-mails não lidos.")
    m6.metric("Documentos", metrics["documents"])

    if metrics["unprocessed_attachments"]:
        st.warning(f"Há {metrics['unprocessed_attachments']} mensagem(ns) com anexos aguardando processamento local.")
        if st.button("Processar anexos pendentes", type="primary"):
            try:
                with st.spinner("Baixando e analisando anexos XML/PDF em modo somente leitura..."):
                    processed, saved, errors = process_pending_attachments(email_address, saved_password, limit=100)
                st.success(f"Concluído: {processed} mensagem(ns) analisada(s), {saved} documento(s) salvo(s).")
                if errors:
                    st.warning("Alguns anexos não puderam ser processados:")
                    for error in errors:
                        st.caption(error)
                st.rerun()
            except Exception as exc:
                st.error(f"Falha ao processar anexos: {exc}")

    st.subheader("Mensagens recentes")
    recent = list_messages(limit=8)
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
    st.caption("Pesquisa local nas mensagens importadas. Para ler a mensagem integral, abra o Yahoo pelo link.")
    with st.form("filters"):
        f1, f2, f3, f4, f5 = st.columns([2, 1.5, 1, 1, 1])
        search = f1.text_input("Pesquisar", placeholder="Assunto, remetente ou conteúdo...")
        category = f2.selectbox("Categoria", ["Todas", "Notas fiscais e XML", "Fiscal e contábil", "Financeiro", "Fornecedores", "Outros"])
        priority = f3.selectbox("Prioridade", ["Todas", "Alta", "Atenção", "Normal"])
        status = f4.selectbox("Acompanhamento", ["Todos", "Sem pendência", "Pendente", "Resolvido"])
        period = f5.selectbox("Período", ["Qualquer período", "Últimos 7 dias", "Últimos 30 dias", "Últimos 90 dias"])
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
    messages = list_messages(search, category, priority, status, limit=int(result_limit), date_from=date_from, date_to=date_to)
    if not messages:
        st.info("Nenhuma mensagem corresponde aos filtros.")
    else:
        st.caption(f"Exibindo até {len(messages)} mensagem(ns). A lista é limitada para manter a navegação rápida.")
        table = pd.DataFrame([
            {
                "Recebido": row["received_at"].replace("T", " ")[:16],
                "Remetente": row["sender_name"] or row["sender_email"],
                "Assunto": row["subject"], "Categoria": row["category"],
                "Prioridade": row["priority"], "Leitura no Yahoo": row.get("yahoo_read_status", "Não sincronizado"),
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
            st.link_button("Ver mensagem completa no Yahoo", "https://mail.yahoo.com/")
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
            st.caption("O conteúdo completo, links e formatação original ficam disponíveis no Yahoo Mail.")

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
    metrics = get_metrics()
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
                        processed, saved, errors = process_pending_attachments(email_address, saved_password, limit=100)
                    st.success(f"{processed} mensagem(ns) processada(s); {saved} arquivo(s) XML/PDF encontrado(s).")
                    if errors:
                        st.warning("Ocorreram limitações em alguns anexos:")
                        for error in errors:
                            st.caption(error)
                    st.rerun()
                except Exception as exc:
                    st.error(f"Erro no processamento: {exc}")
        with col2:
            st.caption("A leitura dos anexos usa BODY.PEEK e não altera o status. A regra de leitura é aplicada separadamente durante a sincronização principal.")
    with st.expander("Mensagens com erro no processamento"):
        if st.button("Tentar novamente os itens com erro"):
            reset_count = reset_failed_attachment_processing(email_address, MAILBOX)
            st.success(f"{reset_count} mensagem(ns) devolvida(s) à fila.")
            st.rerun()
        errors_rows = [row for row in list_messages(limit=500) if row.get("attachment_error")]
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
