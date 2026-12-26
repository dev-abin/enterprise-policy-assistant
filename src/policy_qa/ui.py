import logging
from html import escape

import streamlit as st

from .auth import Users
from .cache import open_cache
from .config import load_settings
from .llm import Ollama
from .metrics import ensure_metrics_server
from .retrieval import PolicyIndex
from .service import Run
from .telemetry import ensure_tracing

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
    for key in ("user_name", "messages", "run"):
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


def main():
    """Render the policy chat UI and handle questions and clarification replies."""
    st.set_page_config(page_title="Policy document assistant", layout="wide")
    ensure_metrics_server()
    ensure_tracing("policy_app")
    st.title("Policy document assistant")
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
    for key, default in (
        ("messages", []),
        ("run", None),
        ("index", None),
        ("llm", None),
        ("cache", None),
    ):
        if key not in st.session_state:
            st.session_state[key] = default
    run = st.session_state.run
    if run and run.user != user:
        # The user's groups have changed since they asked this question.
        run = st.session_state.run = None
    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            if message["role"] == "assistant":
                render_answer(message)
            else:
                st.markdown(message["text"])
    controls = st.empty()
    choice = None
    if run and run.pending:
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
        "Reply to the clarification"
        if run and run.pending
        else "Ask about a company policy",
    )
    text = choice or typed
    if not text or not text.strip():
        return
    if len(text) > 2000:
        st.error("Please keep your message within 2,000 characters.")
        return
    st.session_state.messages.append({"role": "user", "text": text})
    # A click during processing would interrupt the script and lose the answer.
    controls.empty()
    try:
        with st.spinner("Checking policy evidence..."):
            if run and run.pending:
                run.resume(text)
            else:
                if st.session_state.index is None:
                    st.session_state.cache = open_cache()
                    st.session_state.index = PolicyIndex(cache=st.session_state.cache)
                if st.session_state.llm is None:
                    st.session_state.llm = Ollama()
                run = Run(
                    st.session_state.llm,
                    st.session_state.index.readable_by(user.groups),
                    cache=st.session_state.cache,
                    user=user,
                )
                st.session_state.run = run
                run.start(text)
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
