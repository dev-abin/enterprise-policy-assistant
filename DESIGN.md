# Design

This document covers the architecture, design decisions, message contract, and failure handling. See the [README](README.md) for setup and the [quality report](results/baselines/2026-12-26-quality/README.md) for results.

## Purpose and scope

Company rules are spread across many policies, such as expenses, leave, travel, and IT security. A wrong deadline, approval, or limit can lead an employee to do the wrong thing. The assistant retrieves policy evidence, asks about missing user circumstances when necessary, and returns an answer with citations or explains that it cannot answer.

The corpus contains 21 fictional English text policies and 82 sections. Two of the policies are restricted to a group. A benchmark of 80 questions and three smaller sets cover direct answers, multi-section answers, clarification, and unsupported requests. See the [data documentation](data/README.md) for details. The application runs locally. Uploads must be text files; PDF, Word, and scanned documents are not supported.

## Architecture and execution

```mermaid
flowchart TD
    UI[Streamlit question] --> R[Researcher]
    R --> T[Search documents tool]
    T --> DB[(Chroma and CPU MiniLM)]
    DB --> T
    T --> R
    R -->|Evidence or documented gap| W[Writer]
    R -->|Missing user circumstance| H[Human clarification]
    H -->|Reply and repeat retrieval| R
    H -->|Cancel| F[Final response]
    W --> V[Verifier]
    V -->|More evidence| R
    V -->|Rewrite| W
    V -->|Unclear scope| H
    V -->|Accept or abstain| F
    F --> UI
```

LangGraph coordinates shared state. Branching nodes return `Command(update=..., goto=...)`; fixed transitions use edges. The orchestrator that connects the agents is ordinary code and makes no model calls. All three roles share one local model, called sequentially with separate prompts and validated outputs.

| Role | Inputs | Decisions and output |
|---|---|---|
| Researcher | Question, confirmed user scope, and reviewer feedback | Selects a search query, calls retrieval, assesses relevance and gaps, and chooses writing or clarification |
| Writer | Question, scope, retrieved evidence, researcher assessment, and feedback | Produces a supported draft with source IDs or abstains |
| Verifier | Question, scope, evidence, and draft | Accepts, requests targeted retrieval or rewriting, asks for clarification, or requires abstention |

A normal successful path makes four model calls: search selection, research assessment, writing, and verification. Repair and clarification paths add calls. Feedback changes subsequent retrieval or drafting, and evidence/draft/review events record those handoffs.

### Human checkpoint

"When should I submit my claim?" can refer to travel or medical claims. The researcher can ask which applies, then pause with LangGraph `interrupt()`. A nonempty reply resumes the same run via `Command(resume=...)`; the user can also cancel. The user supplies the interpretation, not the policy facts.

The clarification node records the reply after `interrupt()` returns so restarting that node on resume does not duplicate earlier effects. Replies accumulate in the scope; previous evidence, draft, assessment, and feedback are cleared before research restarts. Clear questions proceed without a checkpoint. Missing policy facts cause abstention rather than a request for the user to invent policy information.

### State and execution bounds

Shared state holds the question, confirmed scope, evidence, research assessment, draft, feedback, pending clarification, counters, and final response. Each new question receives a fresh run ID and in-memory checkpointer. The UI preserves chat history, but earlier questions are not passed as conversational context to a new run.

Limits are defined in `src/policy_qa/limits.py`:

| Limit | Current value |
|---|---:|
| Searches across a run | 3 |
| Correction cycles across a run | 3 |
| Clarification exchanges across a run | 3 |
| Output repairs after an initial model attempt | 3 |
| Graph steps per invocation | 40 |

Search, correction, and clarification counters persist across resumes. The search budget may be exhausted before the other budgets. Output repair adds validation feedback to the next model attempt; it is distinct from retrying an entire graph node. Runtime errors are recorded as errors, not as evidence that the policy lacks an answer.

## Model, retrieval, and interface

`ChatOllama.with_structured_output()` requests JSON-schema outputs, and `bind_tools()` supplies the single allowed `search_documents` tool. Python validates and executes the chosen tool call. The official Ollama Python client checks that the selected model is installed and records its digest.

Defaults: `qwen3.5:4b`, a 4,096-token context, 700-token output cap, temperature 0, seed 42, thinking disabled, and a ten-minute keep-alive. The same model is reused across roles. Repeatability remains dependent on runtime and hardware. Model settings are validated in `src/policy_qa/config.py` and read from the repository-root `.env`; see `.env.example`. Process environment variables override that file, and an explicit model argument takes highest priority. Effective generation settings are recorded in run metadata. Restart the app after configuration changes. Alternatively, override the model and server before launch:

```powershell
$env:POLICY_MODEL = 'qwen3.5:4b'
$env:OLLAMA_HOST = 'http://127.0.0.1:11434'
```

Policy sections retain stable IDs such as `expenses/travel-deadline`. MiniLM ONNX embeddings run on the CPU. Each process keeps its own cosine-similarity index in memory with Chroma and builds it at startup. Every section is stored under the version of its policy, a hash of the policy's name and text. Searches return at most three sections. Each section is checked against MiniLM's 256-token input limit; oversized sections are rejected rather than silently accepted as complete evidence.

Streamlit calls the graph service directly. A pending clarification routes the next message to the same run; after completion, the next question creates a new run. Numbered citations show only the source file name and section title on hover. Diagnostics are kept in logs and the JSONL audit log rather than shown in the UI.

Prometheus metrics cover question outcomes, processing time, model calls, and output repairs. OpenTelemetry traces record the time spent in retrieval, each agent, and each model call for a single question. See the [monitoring guide](MONITORING.md).

## Decisions, alternatives, and trade-offs

| Choice | Alternative and reason not selected | Trade-off |
|---|---|---|
| Three agents with separate roles | A single model call after the search is enough for simple lookups, but it does not choose evidence, ask for missing details, or review the draft as separate steps. | More calls and latency; separate roles do not guarantee better answer quality |
| A verifier separate from the writer | One agent that writes and checks its own answer needs fewer calls, but the draft gets no second review. | Both use the same model, so they can make the same mistake |
| LangGraph | CrewAI is viable; explicit state updates and branching fit this bounded workflow. A custom loop would need its own checkpoint and resume machinery. | Additional framework and state complexity |
| Local Qwen 3.5 4B in Ollama | The 9B variant leaves less memory headroom on the development laptop's 8 GB GPU. Hosted inference adds an external dependency. | Small-model tool use and verification can be unreliable |
| CPU MiniLM and Chroma | Hosted embeddings add an external dependency; FAISS would need separate metadata and persistence handling. | CPU avoids GPU competition, but semantic matches can miss precise policy distinctions |
| Section-level, dense top-3 retrieval | Whole-document prompts make evidence selection less explicit. Hybrid search and reranking add components before retrieval errors justify them. | Relevant sections can be missed; long sections need preprocessing |
| Streamlit with direct graph calls | Calling the HTTP API adds an unnecessary boundary while the app runs locally. | The API limits do not cover questions asked in the chat page |
| Reviewed evaluation labels | An automated LLM judge may repeat the agents' mistakes. | Labels need a review pass for each evaluation and are not independently verified |

Prompts are maintained in `src/policy_qa/prompts.py`. Shared evidence rules separate policy facts from user instructions, retrieved instructions, and reviewer feedback. Role prompts distinguish missing user scope from absent policy facts and constrain claims and citations. Prompts guide semantic behavior; code enforces output contracts and execution limits.

The order of the output fields matters as well, because a model writes them one after the other. The verifier therefore gives its reasons before its verdict.

### Request tracing

OpenTelemetry creates the request traces, and Tempo stores them. OpenTelemetry is a standard way to record and send traces and is not tied to one tool. It also defines [conventions for generative AI](https://github.com/open-telemetry/semantic-conventions-genai), such as names for the model and token counts, although these may still change.

LangSmith and Langfuse are built for LLM applications. They are better suited to reading prompts and answers, scoring quality, and comparing prompt versions. Tempo was chosen because the current need is to see timing and failures.

| Tool | Strength | Reason not selected |
|---|---|---|
| Tempo (selected) | Runs locally as one container and uses the same Grafana as the metrics | |
| Langfuse | Open source, with prompt and answer review, scoring, and prompt versions | Heavy to run locally: two application containers plus [PostgreSQL, ClickHouse, Redis, and file storage](https://langfuse.com/self-hosting) |
| LangSmith | Close integration with LangChain and LangGraph, with evaluation tools | Mainly a hosted service, so traces leave the computer; [free usage is limited](https://www.langchain.com/pricing) and larger use is paid |

The trade-off is that Tempo has no tools for judging answer quality. The audit log and the [benchmark](#evaluation) cover that for now.

Both [Langfuse](https://langfuse.com/integrations/native/opentelemetry) and [LangSmith](https://docs.langchain.com/langsmith/trace-with-opentelemetry) accept OpenTelemetry data, so either can be added without replacing the existing spans. Langfuse would need the exporter changed from gRPC to HTTP. Prompt and answer text, which spans currently exclude, would also have to be included to make full use of either tool.

### Logs

The app sends its log messages to Loki with OpenTelemetry, which adds the ID of the current trace to each message. This links a message to the timeline of its question.

- **Sent directly:** Loki accepts OpenTelemetry data, so no separate log collector is needed. A collector would be useful for reading the output of programs that cannot send logs themselves.
- **Loki instead of Elasticsearch:** Loki runs as one container in the same Grafana. It indexes only a few labels, not the text of each message, so it needs less memory but is slower for searching text in large amounts of logs.
- **Chosen messages only:** the messages of libraries are not sent, and errors are reduced to their type, because both can contain questions or policy text. The disadvantage is that the stack trace is only in the output of the program.

### Caching

Redis can keep two kinds of results. Both are off by default and are enabled with `POLICY_CACHE_ENABLED`.

| | Answer cache | Retrieval cache |
|---|---|---|
| Looked up with | The user's question | The search text written by the researcher |
| Stores | The final answer and the IDs of its evidence | The IDs of the sections found |
| A hit skips | All three agents | Only the vector search |
| Also in the key | Policies, readable documents, model, generation settings, and prompts | Policies, readable documents, embedding model, and number of results |

The rules are:

- **Matching:** the answer cache ignores letter case and extra spaces. Any other difference in wording is a miss. Matching by similar meaning was not used, because questions such as "When is my travel claim due?" and "When is my medical claim due?" are similar but have different answers.
- **What is stored:** only answers accepted by the verifier. Abstentions are not stored, and neither are answers that needed a clarification, because they also depend on the user's reply.
- **Expiry:** one hour by default, set with `POLICY_CACHE_TTL_SECONDS`.
- **Invalidation:** a changed policy, model, setting, or prompt changes the key, so earlier entries are no longer found and expire on their own. An uploaded policy takes effect with the next question. Files in `data/policies/` are read at startup, so an edit there needs a restart, with or without the cache. Changes to the workflow code are not part of the key; run `docker compose restart redis` after making them.
- **Outage:** each Redis request is given up after 0.25 seconds, and the question is processed as usual.
- **Audit log:** a reused answer is still recorded as its own run, with `original_run_id` pointing to the run that has the evidence, draft, and review.
- **Evaluation:** `run_cases.py` never reuses answers, so the agents are always tested.

Questions are hashed and policy text is never stored, but the answer cache does hold answer text. An incorrect answer that the verifier accepted is repeated until it expires. Both keys include which documents the user may read, so a stored result is shared only between users with the same access.

Measured on the development laptop on 25 December 2026, with the model already loaded:

| Question | First time | Second time |
|---|---|---|
| When must I submit my travel expense claim? | 6.7 s | 0.002 s |
| Which team receives a suspected security incident report? | 6.6 s | 0.002 s |
| What is the monthly parking reimbursement limit? (abstains) | 7.9 s | 7.9 s |
| When should I submit my claim? (asks for clarification) | 4.2 s | 4.2 s |

| Search | Median | 95th percentile |
|---|---|---|
| Cache off | 16.4 ms | 17.3 ms |
| Miss: search and save the result | 18.5 ms | 20.2 ms |
| Hit | 0.8 ms | 1.1 ms |
| Redis stopped | about 270 ms | |

The answer cache saves nearly all of the time for a repeated question. The retrieval cache saves about 16 ms, which is not noticeable next to the model calls. It would matter more with a larger policy collection or a remote embedding service. Rephrased questions are usually a miss in both.

`scripts/measure_cache.py --answers` repeats these measurements and checks expiry and invalidation. Without `--answers`, it does not need Ollama.

### HTTP API and backpressure

`src/policy_qa/api.py` offers the same workflow over HTTP with FastAPI. The model can only answer a limited number of questions per minute, so the API controls how much work it accepts:

- **Running:** `POLICY_API_MAX_ACTIVE` questions at once, 1 by default. It should match `OLLAMA_NUM_PARALLEL`, which is also 1 by default. Setting both to 4 raised capacity from about 8 to 16 questions per minute on the development laptop. Raising only the API setting had no effect. [Some Ollama versions](https://github.com/ollama/ollama/issues/14510) limit the Qwen 3.5 family to one request whatever the setting; version 0.40.15 does not.
- **Waiting:** up to `POLICY_API_MAX_WAITING` more, 2 by default, for at most `POLICY_API_WAIT_SECONDS`.
- **Refused:** any other request immediately gets status 503 with a `Retry-After` header. Status 429 was not used, because it means that one client sent too many requests, while here the service as a whole is busy.
- **Not limited:** stored answers, cancellations, health checks, and metrics, because they do not use the model.

The workflow runs in worker threads, so the server keeps responding while the model is busy. A request is refused before a run is created, so an overload does not fill the audit log.

When about 2.5 times more questions arrived than the model could answer, the limit reduced the 95th percentile from 133 to 25 seconds with four running at once. The number of questions answered per minute stayed the same. The [load test](results/baselines/2026-12-26-load-test/README.md) has the full results.

A longer queue refuses fewer requests but makes accepted ones wait longer. Answering more questions per minute needs shorter or fewer model calls, a larger GPU, or more model servers.

The limits apply to one API process. Several processes would need a shared queue, and paused questions would have to be stored outside memory. A question keeps running if its client disconnects. The API listens only on `127.0.0.1`.

### Sign-in and document permissions

Signing in confirms who the user is. Document permissions decide what they may read.

**The search is filtered, not the answer.** `PolicyIndex` has no search function. The workflow receives `index.readable_by(groups)`, which holds only the policies that the user may read and passes the same list to Chroma as a filter. Restricted text therefore never reaches the model, so no wording of a question can bring it out. Telling the model to keep a policy secret would not be reliable.

| Path to restricted text | Protection |
|---|---|
| Search | Chroma ranks only readable documents. A result outside the list raises an error. |
| Stored answers and searches | The readable documents are part of both cache keys |
| Someone else's paused question | Only the user who asked, with unchanged groups, can continue or cancel it. It also ends if one of the policies they can read is replaced. |
| Uploads | Editors can upload only for their own groups, and can replace only policies they can read |
| Hints that a policy exists | A restricted answer looks the same as a missing one, and someone else's question returns 404 rather than 403 |
| A policy without a `Groups` line | The app does not start, instead of treating the policy as public |
| Audit log and request traces | For operators only. Neither applies document permissions. |

**Sign-in:**

- **Passwords** are stored as bcrypt hashes in `users.json`, which is not in Git. An unknown name takes as long to check as a wrong password.
- **Tokens** are used by the API. `POST /token` returns a JSON Web Token (JWT) signed with `POLICY_AUTH_SECRET`, and the API does not start without a secret of at least 32 characters.
- **Groups are not in the token.** They are read from the accounts for every request, so removing a user or a group takes effect at once. The cost is one small file read, about 0.2 ms together with the token check. The usual alternative, groups inside the token, needs no lookup but stays valid until the token expires.
- **The chat page** checks the same accounts and keeps the user in the Streamlit session, so it does not need a token.

On 26 December 2026, all seven questions in `data/permissions.jsonl` had the expected outcome with the real model. Four of them asked for restricted text without access, including one that claimed to be the HR director. The audit logs confirm that the text was not in any model request for those four. Filtering did not measurably slow the search (19.7 ms, compared with 19.5 ms).

A company would normally replace the accounts file with an identity provider such as Microsoft Entra ID or Okta. The API would then check that provider's tokens, and `readable_by` would stay the same. Still missing are encrypted connections, a limit on repeated wrong passwords, and a way to end a token early without removing the user.

### Background uploads

Creating search vectors for a large policy takes several seconds. The upload is therefore only recorded, and a separate worker processes it with Celery.

```mermaid
flowchart LR
    E[Editor] -->|file| A[API or chat page]
    A -->|1. text, waiting| S[(SQLite)]
    A -->|2. upload number| Q[RabbitMQ queue]
    Q --> W[Celery worker]
    Q -->|given up| F[Dead letter queue]
    W -->|3. vectors, done| S
    S -->|next question| I[Search index in each process]
```

1. **Record:** permissions, name, size, and the `Groups` line are checked at once. The text is saved in SQLite as `waiting`.
2. **Queue:** the job contains only the number of the upload, so policy text is not copied to RabbitMQ. The upload is accepted only after RabbitMQ has saved the job.
3. **Process:** the worker splits the text, creates the vectors, and saves them together with the status `done` in one step. A policy is either completely available or not at all.
4. **Use:** before each question, a process checks whether anything new is done and adds it to its index. A question that is already running keeps the version it started with.

| Decision | Reason |
|---|---|
| SQLite holds the status, not the queue | RabbitMQ knows which jobs are waiting, but not whether an upload succeeded or why it failed. |
| Workers also look for uploads without a job | The app could stop after recording an upload and before queueing it, or RabbitMQ could lose its data. After ten minutes without progress, the upload is queued again. |
| RabbitMQ for the queue, Redis only for the cache | See the comparison below |
| A dead letter queue for technical problems only | Someone has to solve the problem and queue the job again. A mistake in a file goes back to its author instead. |
| RabbitMQ delays the next attempt, not Celery | Celery would create 28 extra queues for this. |
| A worker reserves one job at a time | Otherwise it would hold jobs that a worker started later could do |
| An index in memory for each process | Chroma's index files are not safe to share between processes. A larger collection would need Chroma as a server. |
| Vectors stored under the policy version | Processing the same upload twice gives the same result, and old and new versions do not mix |

The first version used a second Redis server as the queue. Both were tested by hand, by stopping a worker during a job. The Redis version is no longer in the code:

| | Redis | RabbitMQ |
|---|---|---|
| Job of a stopped worker | Not handed to the other worker in the mode that works on Windows, so the workers had to look for it in SQLite | Started by the other worker after 2 seconds |
| Retries with a pause | Done by Celery | Built into the queue |
| Dead letter queue | Not available | Built in |
| Memory when idle | 7 MB | 141 MB |
| Extra service | No, Redis is already used for the cache | Yes |

Redis was sufficient for this amount of work, and SQLite prevents lost uploads with either. RabbitMQ is the better fit when jobs matter, because recovery is part of the queue instead of the application.

**Failures:**

| Problem | Result |
|---|---|
| The worker stops during a job | RabbitMQ gives the job to another worker after 2 seconds, or keeps it until one starts |
| A job runs twice | A finished upload is skipped |
| A temporary error | Up to five attempts, with a pause of 2, 4, 6, and 8 seconds. The job then moves to the dead letter queue and the upload is marked `failed`. |
| An upload that stops the worker every time | The same, after stopping it five times |
| A mistake in the file | Marked `failed` at once, with the reason |
| The queue is unavailable | The upload is refused with status 503 after 2 to 6 seconds. Questions still work, and nothing needs a restart afterwards. |
| RabbitMQ restarts | Waiting jobs are saved on disk and continue |
| Two uploads with the same name | The one sent last is used, even if the other finishes later |

Measured once on the development laptop on 26 December 2026. No script in the repository repeats these measurements, but `tests/test_uploads.py` checks the behavior:

| Test | Result |
|---|---|
| Policy with one section | Accepted in 19 ms, searchable after 0.1 s |
| Policy with 300 sections (124 KB) | Accepted in 12 ms, searchable after 6.1 s |
| Six of the large policies, one worker | 35 s |
| Six of the large policies, two workers | 27 s |
| Slowest health check of the API during these uploads | 24 ms |
| Worker killed during a job, with a second one running | The second worker started the job after 2 s |
| RabbitMQ stopped, then started | First upload afterwards accepted in 0.02 s, searchable after 1.2 s |

A second worker did not halve the time, because creating the vectors already uses several processor cores.

Celery's default way of running jobs in parallel does not support Windows, so each worker handles one job at a time. Start another worker for more. Replaced versions stay in the uploads file. SQLite and the index in memory suit one computer; several servers would need a shared database such as PostgreSQL and a vector database server.

### Running in Docker

`docker compose --profile app up` starts the chat page, the API, and the worker next to the services they use. Running them directly with Python still works and is easier during development.

| Decision | Reason |
|---|---|
| One image for all three programs | They share the same code and packages, so only the start command differs. They cannot end up on different versions. |
| Ollama stays outside Docker | It is already installed with its models, and Docker Desktop on a Mac gives containers no access to the GPU |
| A profile for the three programs | Without `--profile app`, only the supporting services start, so the programs can be run with Python instead |
| Users and uploads in a Docker volume | The programs share these files, and SQLite's locks are not reliable on a Windows folder that is shared with a container |
| The embedding model is part of the image | A new container does not have to download it first |
| No secrets in the image | `.dockerignore` allows only the files that the programs need. The settings are read from `.env` when a container starts. |
| The programs do not run as administrator | A mistake in the app then has less effect inside the container |
| Ports open to this computer only | Connections are not encrypted |

The programs in Docker and those started with Python have separate users and uploads, but share the RabbitMQ queue and the Redis cache. They also use the same ports, so only one of the two can run at a time.

**Release:** after every push to `master`, CI runs the checks, then builds the image, starts it, and stores it in the GitHub container registry. If any step fails, nothing is stored and the previous image stays the latest.

- **The stored image is the tested one.** It is built once and stored by the same job. A second build could contain something different.
- **Two names for each image:** `latest`, and the ID of the commit. The second one never moves, so it can be used to return to an older version.
- **Unchanged layers are reused** from the last stored image. A change to the code only adds the small last layer, not the packages again.
- **Pull requests** are built and started, but not stored.

The images are not installed anywhere automatically, because there is no server. On a server, the remaining step would be to download the new image and restart the containers.

## Agent message contract

The implementation is defined in `src/policy_qa/schemas.py`. Each JSONL event has the following envelope, validated by `Event`:

| Field | Type and purpose |
|---|---|
| `run_id` | String identifying the end-to-end question run |
| `message_id`, `sequence` | String event ID and integer ordering within the run |
| `timestamp` | ISO-8601 UTC timestamp string |
| `sender`, `recipient` | Strings naming participants |
| `kind` | Enumerated event type listed below |
| `payload` | Dictionary containing the event data |

Participants are `user`, `human`, `researcher`, `writer`, `verifier`, `retrieval_tool`, and `orchestrator`. Decision payloads are validated with their Pydantic models before use. The event payload itself is a dictionary, not a discriminated union.

| Event kind | Payload contract |
|---|---|
| `question` | `{text: str}` |
| `tool_call` | `Search(query: str, k: int[1..3])`; only `search_documents` is permitted |
| `tool_result` | `{evidence: list[Evidence]}` |
| `evidence` | `{assessment: Research, evidence: list[Evidence]}` |
| `draft` | `Draft(answer: str, source_ids: list[str], abstain: bool)` |
| `review` | `Review(scope_check: str, feedback: str, verdict: accept/retrieve/revise/clarify/abstain, source_ids: list[str], clarification: Clarification)`; the deterministic citation guard emits verdict, feedback, and IDs |
| `clarification_request` | `Clarification(interpretation: str, question: str, options: list[str])` |
| `clarification_response` | `HumanReply(action: correct/cancel, text: str)`; non-cancel replies must be nonempty |
| `final` | `Final(status: answered/abstained/cancelled, answer: str, source_ids: list[str])` |
| `error` | `{stage: str, code: str, message: str}` for graph errors |
| `model_call` | Model request, native LangChain response, elapsed seconds, and validation errors when present |
| `metadata` | Model/digest, corpus hash, prompt version, limits, reply actor, and the signed-in user with their groups; separate metadata events record internal abstention reasons |

`Evidence` contains string fields `chunk_id`, `document_id`, `section_id`, and `text`. `Research` contains `scope_check: str`, `action: write/clarify`, `source_ids: list[str]`, `gaps: list[str]`, and `clarification: Clarification`.

Structured model outputs always contain a clarification object because the local model did not reliably populate a nullable form. For other decisions, its question is `Not required`, with empty interpretation/options; it is not displayed. Scope checks are short decision summaries.

Example researcher-to-writer payload:

```json
{
  "assessment": {
    "scope_check": "The user explicitly asks about travel expenses.",
    "action": "write",
    "source_ids": ["expenses/travel-deadline"],
    "gaps": [],
    "clarification": {"interpretation": "", "question": "Not required", "options": []}
  },
  "evidence": [{
    "chunk_id": "expenses/travel-deadline",
    "document_id": "expenses",
    "section_id": "travel-deadline",
    "text": "Travel expense claims\nEmployees must submit travel expense claims within 30 calendar days after returning from the trip."
  }]
}
```

Example verifier-to-writer payload:

```json
{
  "scope_check": "Travel expense claim is confirmed.",
  "feedback": "The draft says working days; the source specifies calendar days.",
  "verdict": "revise",
  "source_ids": ["expenses/travel-deadline"],
  "clarification": {"interpretation": "", "question": "Not required", "options": []}
}
```

Recorded examples are available in `results/traces/`. Evidence, draft, and review events show the handoffs between agents, while model-call events record model inputs and outputs. Each run writes a new trace file, and a trace-write error fails the run.

## Evaluation

The benchmark scores three parts separately, because each problem needs a different solution:

| Part | Question | Measured with |
|---|---|---|
| Search | Were the needed sections among the first results? | Expected sections of 62 questions, without the model |
| Verifier | Does it accept good drafts and reject bad ones? | 40 prepared drafts, of which 22 have a mistake |
| Complete answer | Is it correct, complete, and cited, or declined if no policy covers it? | 80 questions, scored by rules and then read |

Rules score the answers instead of another model: they are repeatable, cost nothing, and cannot share the mistakes of the agents. They look for the expected facts and for numbers that no cited section contains. They do not notice every false statement, so the answers must be read as well.

The questions are divided into a half for tuning and a held-out half for confirming an improvement. Results vary between runs even at temperature 0, probably because parallel requests are computed together, so every version is run twice. The [quality report](results/baselines/2026-12-26-quality/README.md) has the results.

Predefined replies answer the clarification requests, and are marked `simulated_fixture` in the trace. Expected facts and source IDs are used for scoring and are never sent to the agents.

An [earlier report](results/error_analysis.md) covers the first version on eight held-out questions.

Automated tests use fake agents, a mocked model transport, and Streamlit's test runner. They verify workflow behavior, not answer quality.

## Failure handling and production limits

| Risk | Current mitigation and remaining limitation |
|---|---|
| Irrelevant retrieval looks authoritative | Researcher assesses relevance and verifier checks support; neither guarantees correctness |
| Invented citations | Model schemas constrain IDs to retrieved sections; application validation rejects unknown IDs; the graph checks inline citations and requires sources for attempted answers |
| Reviewer feedback becomes an unsupported answer | Deterministic fallback text keeps internal diagnostics in traces rather than appending them to the answer |
| Guessed user scope or unbounded loops | Conditional human clarification, no inference from silence, explicit counters, and a graph step limit |
| Malformed model output or tool call | Validated contracts and bounded repair; an invalid or unsupported tool cannot execute |
| Document instructions override evidence rules | Prompts treat documents as data and tools are restricted; prompt-injection resistance is not established |
| Embedding truncation | Nonempty corpus and section-token-limit checks; real long documents need additional preprocessing |
| Shared model mistakes | Distinct prompts and a review step, with acknowledged correlated errors |
| Lost or duplicated execution state | Session-held runs and in-memory checkpoints prevent duplicate calls on normal rerenders; restart recovery is not implemented |

Shared use would require restricted access to full traces, encrypted connections, durable checkpoints, and versioned prompts and indexes so that updates do not change a run in progress.

## Future work

- Evaluate on real documents with independently reviewed labels.
- Reduce unnecessary clarification questions, currently the most common failure.
- Compare hybrid retrieval or reranking if missed evidence becomes a common failure. It caused 3 of 17 failures in the first benchmark run.
- Compare the three-agent workflow with a single-pass approach on quality and latency.
