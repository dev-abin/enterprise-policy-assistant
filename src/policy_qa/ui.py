import logging
from html import escape

import streamlit as st
from kombu.exceptions import OperationalError

from .auth import Users
from .cache import open_cache
from .config import load_settings
from .llm import Ollama
from .metrics import ensure_metrics_server
from .retrieval import ROOT, InvalidPolicy, PolicyIndex, load_policies
from .service import Run
from .telemetry import ensure_telemetry
from .uploads import EDITORS, check_upload, open_uploads
from .worker import enqueue

logger = logging.getLogger(__name__)


def format_answer(answer, sources):
    """Show numbered citations with native hover tooltips, without source blocks."""
    answer = escape(answer, quote=False)
    remaining = []
    for number, source in enumerate(sources, start=1):
        title = source["text"].split("\n", 1)[0].strip()
        tooltip = escape(f"{source['document_id']}.txt · {title}")
        citation = f'<abbr title="{tooltip}" style="cursor:help">[{number}]</abbr>'
        marker = escape(f"[{source['chunk_id']}]", quote=False)
        if marker in answer:
            answer = answer.replace(marker, citation)
        else:
            remaining.append(citation)
    return answer + (" " + " ".join(remaining) if remaining else "")


def render_answer(message):
    """Render the answer with escaped text and hover-only source citations."""
    st.markdown(
        format_answer(message["text"], message.get("sources", [])),
        unsafe_allow_html=True,
    )


def sign_out():
    """Forget the user and everything they asked."""
    for key in ("user_name", "messages", "run", "sent"):
        st.session_state.pop(key, None)


def signed_in_user():
    """Return the signed-in user, or show the sign-in form and return None."""
    users = Users(load_settings().users_file)
    if "user_name" in st.session_state:
        # Look the user up again each time, so a removed account stops working.
        user = users.find(st.session_state.user_name)
        if user:
            return user
        sign_out()
    with st.form("sign-in"):
        name = st.text_input("User name")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in")
    if submitted:
        if users.check_password(name, password):
            st.session_state.user_name = name
            st.rerun()
        st.error("Wrong user name or password.")
    return None


def send_upload(user, file, uploads):
    """Queue a policy file, or show why it was not accepted."""
    try:
        name, text = check_upload(
            user, file.name, file.getvalue(), load_policies(ROOT), uploads
        )
    except (InvalidPolicy, PermissionError) as error:
        st.error(str(error))
        return
    entry = uploads.add(name, text, user.name)
    try:
        enqueue(entry.id)
    except OperationalError:
        uploads.remove(entry.id)
        st.error("The policy could not be queued. Please try again shortly.")


def show_uploads(user, uploads):
    """List the user's latest uploads, checking again while any is unfinished."""
    entries = uploads.sent_by(user.name)[:5]
    unfinished = any(e.status in ("waiting", "processing") for e in entries)

    @st.fragment(run_every=2 if unfinished else None)
    def progress():
        current = uploads.sent_by(user.name)[:5]
        for entry in current:
            st.text(f"{entry.name}: {entry.status}")
            if entry.error:
                st.text(entry.error)
        if unfinished and all(e.status in ("done", "failed") for e in current):
            # Run the whole page once more, which also stops the repeated checks.
            st.rerun()

    progress()


def upload_panel(user):
    """Let editors upload policies and follow their progress."""
    uploads = open_uploads()
    if uploads is None or EDITORS not in user.groups:
        return
    st.divider()
    with st.form("upload", clear_on_submit=True):
        file = st.file_uploader("Upload a policy", type=["txt", "md"])
        if st.form_submit_button("Upload") and file:
            send_upload(user, file, uploads)
    show_uploads(user, uploads)


def main():
    """Render the policy chat UI and handle questions and clarification replies."""
    st.set_page_config(page_title="Enterprise Policy Assistant", layout="wide")
    ensure_metrics_server()
    ensure_telemetry("policy_app")
    st.title("Enterprise Policy Assistant")
    st.caption(
        "Ask about company policies. The assistant will request clarification when needed."
    )
    user = signed_in_user()
    if user is None:
        return
    with st.sidebar:
        st.write(f"Signed in as **{escape(user.name)}**")
        st.caption("Groups: " + ", ".join(["everyone", *user.groups]))
        st.button("Sign out", on_click=sign_out)
        upload_panel(user)
    for key, default in (
        ("messages", []),
        ("run", None),
        ("sent", None),
        ("index", None),
        ("llm", None),
        ("cache", None),
    ):
        if key not in st.session_state:
            st.session_state[key] = default
    run = st.session_state.run
    if run and not run.may_continue(
        user, st.session_state.index.readable_by(user.groups)
    ):
        # The user's groups or a policy have changed since they asked this question.
        run = st.session_state.run = None
    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            if message["role"] == "assistant":
                render_answer(message)
            else:
                st.markdown(message["text"])
    # Sending a message shows it first. The page then runs again to answer it.
    sent, st.session_state.sent = st.session_state.sent, None
    # Without choices while answering, because a click would interrupt the script.
    controls = st.empty()
    choice = None
    if run and run.pending and not sent:
        with controls.container():
            st.info(
                "Waiting for your clarification. Choose an option or type your own reply."
                if run.pending["options"]
                else "Waiting for your clarification. Your next reply continues this question."
            )
            # The message count keeps keys unique across repeated clarifications.
            turn = len(st.session_state.messages)
            for number, option in enumerate(run.pending["options"]):
                if option.strip() and st.button(option, key=f"option-{turn}-{number}"):
                    choice = option
            if st.button("Cancel question"):
                run.resume(cancel=True)
                st.session_state.messages.append(
                    {"role": "assistant", "text": "Question cancelled."}
                )
                st.rerun()

    typed = st.chat_input(
        "Answering your question..."
        if sent
        else "Reply to the clarification"
        if run and run.pending
        else "Ask about a company policy",
        disabled=bool(sent),
    )
    if not sent:
        text = choice or typed
        if not text or not text.strip():
            return
        if len(text) > 2000:
            st.error("Please keep your message within 2,000 characters.")
            return
        st.session_state.messages.append({"role": "user", "text": text})
        st.session_state.sent = text
        st.rerun()
    try:
        with st.spinner("Checking policy evidence..."):
            if run and run.pending:
                run.resume(sent)
            else:
                if st.session_state.index is None:
                    st.session_state.cache = open_cache()
                    st.session_state.index = PolicyIndex(
                        cache=st.session_state.cache, uploads=open_uploads()
                    )
                if st.session_state.llm is None:
                    st.session_state.llm = Ollama()
                run = Run(
                    st.session_state.llm,
                    st.session_state.index.readable_by(user.groups),
                    cache=st.session_state.cache,
                    user=user,
                )
                st.session_state.run = run
                run.start(sent)
            # Saved before the spinner ends, so that a click cannot lose the answer.
            if run.pending:
                st.session_state.messages.append(
                    {"role": "assistant", "text": run.pending["question"]}
                )
            else:
                final = run.state["final"]
                sources = [
                    e
                    for e in run.state.get("evidence", [])
                    if e["chunk_id"] in final["source_ids"]
                ]
                st.session_state.messages.append(
                    {"role": "assistant", "text": final["answer"], "sources": sources}
                )
    except Exception:
        logger.exception("Policy question failed")
        st.session_state.messages.append(
            {
                "role": "assistant",
                "text": "I couldn't process your question. Please try again in a moment.",
            }
        )
    st.rerun()
