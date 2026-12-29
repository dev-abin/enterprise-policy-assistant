"""Serve the assistant over HTTP to signed-in users, with a limit on questions."""

from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from kombu.exceptions import OperationalError
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, StringConstraints

from . import metrics
from .auth import Tokens, User, Users
from .cache import answer_key, open_cache
from .config import load_settings
from .limiter import Limiter, Overloaded
from .llm import Ollama
from .retrieval import InvalidPolicy, PolicyIndex
from .schemas import Clarification, Evidence, HumanReply
from .service import Run
from .telemetry import ensure_telemetry
from .uploads import MAX_BYTES, Upload, check_upload, open_uploads
from .worker import enqueue

RETRY_AFTER_SECONDS = 10
# Paused questions are kept in memory, so the oldest are dropped beyond this number.
MAX_PAUSED = 100


class Token(BaseModel):
    """A sign-in token to send with every question."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class Question(BaseModel):
    """A new policy question."""

    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


class Result(BaseModel):
    """An answer, or a clarification request that must be replied to."""

    run_id: str
    status: Literal["answered", "abstained", "cancelled", "needs_clarification"]
    answer: str | None = None
    sources: list[Evidence] = []
    clarification: Clarification | None = None


@asynccontextmanager
async def lifespan(app):
    """Load the policies and check the model before accepting requests."""
    settings = load_settings()
    app.state.tokens = Tokens(
        settings.auth_secret.get_secret_value(), settings.token_minutes
    )
    app.state.users = Users(settings.users_file)
    ensure_telemetry("policy_api")
    app.state.cache = open_cache()
    app.state.uploads = open_uploads()
    app.state.index = PolicyIndex(cache=app.state.cache, uploads=app.state.uploads)
    if app.state.uploads:
        # The worker reports this too, but not while it is stopped.
        metrics.DOCUMENTS_UNFINISHED.set_function(
            lambda: len(app.state.uploads.unfinished())
        )
    app.state.llm = Ollama()
    app.state.limiter = Limiter(
        settings.api_max_active, settings.api_max_waiting, settings.api_wait_seconds
    )
    app.state.paused = OrderedDict()
    yield
    metrics.DOCUMENTS_UNFINISHED.set_function(lambda: 0)


app = FastAPI(title="Enterprise Policy Assistant", lifespan=lifespan)


@app.exception_handler(Overloaded)
async def overloaded(request, error):
    """Tell the client that the service is busy and when to try again."""
    return JSONResponse(
        {"detail": "The assistant is busy. Please try again shortly."},
        status_code=503,
        headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
    )


def unauthorized(detail):
    """Build the reply for someone whose identity could not be confirmed."""
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def current_user(
    request: Request, token: Annotated[str, Depends(OAuth2PasswordBearer("token"))]
) -> User:
    """Find the user named in the token, with the groups they have now."""
    state = request.app.state
    name = state.tokens.read(token)
    user = state.users.find(name) if name else None
    if user is None:
        metrics.AUTH_REFUSED.labels("token").inc()
        raise unauthorized("Sign in again")
    return user


SignedIn = Annotated[User, Depends(current_user)]


def finish(state, run):
    """Describe the run to the client, and keep it if it is waiting for a reply."""
    if run.pending:
        state.paused[run.id] = run
        if len(state.paused) > MAX_PAUSED:
            state.paused.popitem(last=False)
        return Result(
            run_id=run.id, status="needs_clarification", clarification=run.pending
        )
    final = run.state["final"]
    return Result(
        run_id=run.id,
        status=final["status"],
        answer=final["answer"],
        sources=[
            e
            for e in run.state.get("evidence", [])
            if e["chunk_id"] in final["source_ids"]
        ],
    )


@app.post("/token", responses={401: {"description": "Wrong name or password"}})
def sign_in(
    form: Annotated[OAuth2PasswordRequestForm, Depends()], request: Request
) -> Token:
    """Exchange a user name and password for a token."""
    state = request.app.state
    user = state.users.check_password(form.username, form.password)
    if user is None:
        raise unauthorized("Wrong user name or password")
    return Token(
        access_token=state.tokens.create(user.name),
        expires_in=state.tokens.minutes * 60,
    )


@app.post(
    "/questions",
    responses={
        401: {"description": "Not signed in"},
        503: {"description": "Too many questions"},
    },
)
async def ask(body: Question, user: SignedIn, request: Request) -> Result:
    """Answer a question from the policies this user may read, or ask for a detail."""
    state = request.app.state
    policies = await run_in_threadpool(state.index.readable_by, user.groups)

    def is_cached():
        key = answer_key(
            body.question, policies.corpus_hash, policies.access, state.llm
        )
        return state.cache.get(key)[0] == "hit"

    def answer():
        run = Run(state.llm, policies, prefix="api", cache=state.cache, user=user)
        run.start(body.question)
        return run

    # A stored answer does not use the model, so it does not have to queue for it.
    if state.cache and await run_in_threadpool(is_cached):
        return finish(state, await run_in_threadpool(answer))
    async with state.limiter.slot():
        return finish(state, await run_in_threadpool(answer))


@app.post(
    "/questions/{run_id}/reply",
    responses={
        401: {"description": "Not signed in"},
        404: {"description": "No such question is waiting for a reply"},
        503: {"description": "Too many questions"},
    },
)
async def reply(
    run_id: str, body: HumanReply, user: SignedIn, request: Request
) -> Result:
    """Continue a paused question with the missing detail, or cancel it."""
    state = request.app.state
    policies = await run_in_threadpool(state.index.readable_by, user.groups)
    run = state.paused.get(run_id)
    # Someone else's question gets the same reply as one that does not exist.
    if run is None or not run.may_continue(user, policies):
        raise HTTPException(404, "No question with this ID is waiting for a reply")
    # Taking the run out of the list stops a second reply from using it as well.
    del state.paused[run_id]
    cancel = body.action == "cancel"
    if cancel:
        await run_in_threadpool(run.resume, cancel=True)
        return finish(state, run)
    try:
        async with state.limiter.slot():
            await run_in_threadpool(run.resume, body.text)
    except Overloaded:
        state.paused[run_id] = run
        raise
    return finish(state, run)


def enabled_uploads(request: Request):
    """Return the uploads, or refuse the request if they are turned off."""
    if request.app.state.uploads is None:
        raise HTTPException(404, "Uploads are turned off")
    return request.app.state.uploads


@app.post(
    "/documents",
    status_code=202,
    responses={
        401: {"description": "Not signed in"},
        403: {"description": "Not allowed to upload this policy"},
        503: {"description": "The queue is unavailable"},
    },
)
def upload(file: UploadFile, user: SignedIn, request: Request) -> Upload:
    """Accept a policy file and process it in the background."""
    uploads = enabled_uploads(request)
    try:
        name, text = check_upload(
            user,
            file.filename,
            file.file.read(MAX_BYTES + 1),
            request.app.state.index.bundled,
            uploads,
        )
    except PermissionError as error:
        raise HTTPException(403, str(error)) from None
    except InvalidPolicy as error:
        raise HTTPException(422, str(error)) from None
    entry = uploads.add(name, text, user.name)
    try:
        enqueue(entry.id)
    except OperationalError:
        uploads.remove(entry.id)
        raise HTTPException(
            503, "The policy could not be queued. Please try again shortly."
        ) from None
    return entry


@app.get("/documents", responses={401: {"description": "Not signed in"}})
def list_uploads(user: SignedIn, request: Request) -> list[Upload]:
    """List your latest uploads and their progress."""
    return enabled_uploads(request).sent_by(user.name)


@app.get("/health")
async def health():
    """Report that the service is running. The model is not called."""
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics():
    """Publish the current totals for Prometheus."""
    return Response(generate_latest(metrics.REGISTRY), media_type=CONTENT_TYPE_LATEST)
