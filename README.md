# Enterprise Policy Assistant

A local question-answering assistant for company policies. Three agents retrieve policy evidence, draft an answer, and verify it before it reaches the user. The assistant asks a follow-up question when the answer depends on the user's situation, and declines to answer when the policies do not cover the request.

- **Cited answers:** every citation shows its source file and section.
- **Clarification:** an ambiguous question pauses the workflow and resumes with the user's reply.
- **Document permissions:** users sign in, and each search covers only the policies that their groups may read.
- **Policy uploads:** editors add or replace policies while the app is running, and a Celery worker processes them in the background, with RabbitMQ as the queue.
- **Bounded execution:** searches, corrections, clarifications, and output repairs all have fixed limits.
- **Local inference:** runs on Ollama, with no external LLM API key.
- **Monitoring:** Prometheus metrics, alert rules, a provisioned Grafana dashboard, and OpenTelemetry request traces in Tempo.
- **HTTP API:** a FastAPI service that limits concurrent questions and refuses extra ones quickly when it is busy.
- **Caching:** optional Redis cache that answers a repeated question without running the model, and is skipped if Redis is unavailable.

Built with LangGraph, LangChain, Ollama, Chroma, FastAPI, Celery, RabbitMQ, and Streamlit. See [DESIGN.md](DESIGN.md) for the architecture and design decisions.

## Getting started

Requirements: Python 3.12 and [Ollama](https://ollama.com). Tested with Python 3.12.10 and Ollama 0.40.15 on Windows.

With Ollama running, execute these commands from the repository root in PowerShell:

```powershell
ollama pull qwen3.5:4b
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe scripts/manage_users.py demo
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open [http://127.0.0.1:8501](http://127.0.0.1:8501) and sign in as one of the demo users, whose passwords are in `.runtime/demo-users.txt`. The first question downloads about 79 MB of embedding weights, which later runs reuse.

### Example questions

| Question | Behavior |
|---|---|
| When should I submit my travel expense claim? | Answers with a citation |
| When should I submit my claim? | Asks whether you mean travel or medical expenses |
| What is the monthly parking reimbursement limit? | Declines, because no policy covers it |
| What is the salary band for a senior engineer? | Answers `asha`, who is in HR, and declines for other users |

## Configuration

Settings are read from `.env` in the repository root. [.env.example](.env.example) lists every variable with its default, including the model, Ollama host, token limits, temperature, seed, and timeout.

Process environment variables override `.env`. Restart the app after changing a setting. All three agents use the same model, which must already be installed in Ollama.

## Users and permissions

Each policy file starts with the groups that may read it, such as `Groups: hr`. Every user belongs to `everyone`.

| Demo user | Groups | Can also read |
|---|---|---|
| `maya` | `everyone` | |
| `asha` | `everyone`, `hr`, `editors` | Compensation, and can upload policies |
| `ravi` | `everyone`, `it` | Administration |

```powershell
.\.venv\Scripts\python.exe scripts/manage_users.py add lena --groups hr
.\.venv\Scripts\python.exe scripts/manage_users.py groups lena hr editors
.\.venv\Scripts\python.exe scripts/manage_users.py list
.\.venv\Scripts\python.exe scripts/manage_users.py remove lena
```

Changes to users take effect immediately. Changes to a file in `data/policies/` take effect after a restart, and uploads do not need one. The [design document](DESIGN.md#sign-in-and-document-permissions) explains how access is enforced.

## Upload policies

Set `POLICY_UPLOADS_ENABLED=true` in `.env`, then start the RabbitMQ queue in Docker and a worker in a second terminal:

```powershell
docker compose up -d --wait rabbitmq
.\.venv\Scripts\python.exe scripts/run_worker.py
```

Restart the app and sign in as a member of `editors`. The sidebar has an upload form that shows the progress of each file: `waiting`, `processing`, `done`, or `failed` with the reason. A policy is a text file in this format:

```text
Groups: everyone

## abroad | Remote work from another country
Employees may work remotely from another country for up to 20 working days per year.
```

- The file name becomes the policy name. Uploading the same name again replaces the policy, including one from `data/policies/`.
- Editors can upload only for groups they belong to, and can replace only policies they can read.
- Sections can have up to 256 tokens, about 180 words, and files up to 200 KB.

The [RabbitMQ page](http://127.0.0.1:15672) shows the queues, waiting jobs, and connected workers. Sign in with `guest` as the name and password, the defaults of its Docker image. Both ports accept connections only from this computer.

An upload that keeps failing for a technical reason is given up after five attempts, and its job moves to the `documents.failed` queue. After solving the problem, queue these uploads again:

```powershell
.\.venv\Scripts\python.exe scripts/retry_failed.py
```

The [design document](DESIGN.md#background-uploads) explains what happens after a crash or an outage.

## HTTP API

The API needs a secret to sign tokens. Create one and save it as `POLICY_AUTH_SECRET` in `.env`:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Then start the API:

```powershell
.\.venv\Scripts\python.exe scripts/serve_api.py
```

Try it in the interactive documentation at [http://127.0.0.1:8080/docs](http://127.0.0.1:8080/docs), where **Authorize** signs you in, or from PowerShell:

```powershell
$login = Get-Credential
$form = @{ username = $login.UserName; password = $login.GetNetworkCredential().Password }
$token = (Invoke-RestMethod http://127.0.0.1:8080/token -Method Post -Body $form).access_token
Invoke-RestMethod http://127.0.0.1:8080/questions -Method Post -Headers @{ Authorization = "Bearer $token" } -ContentType application/json -Body '{"question": "When must I submit my travel expense claim?"}'
```

| Request | Purpose |
|---|---|
| `POST /token` | Exchange a user name and password for a token, valid for 30 minutes by default |
| `POST /questions` | Ask a question. The reply has a `status`: `answered`, `abstained`, or `needs_clarification`. |
| `POST /questions/{run_id}/reply` | Answer your own clarification with `{"action": "correct", "text": "..."}`, or send `{"action": "cancel"}`. |
| `POST /documents` | Upload a policy file. The reply arrives before the file is processed. |
| `GET /documents` | List your uploads and their progress |
| `GET /health` | Check that the service is running |
| `GET /metrics` | Totals for Prometheus |

By default, one question is answered at a time. To answer four, set `POLICY_API_MAX_ACTIVE=4` in `.env`, run this command, and restart Ollama:

```powershell
[Environment]::SetEnvironmentVariable('OLLAMA_NUM_PARALLEL', '4', 'User')
```

When too many questions arrive, the API replies with status 503 and a `Retry-After` header instead of making everyone wait. The [design document](DESIGN.md#http-api-and-backpressure) explains the limits and the load test results.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The tests use a mocked model, so Ollama is not required. One test needs Redis and one needs RabbitMQ. They are skipped unless `POLICY_TEST_REDIS_URL` and `POLICY_TEST_QUEUE_URL` are set. The RabbitMQ test uses the queues of the address it is given, so use a separate virtual host, not the one of the app. [CI](.github/workflows/ci.yml) runs them on pull requests and pushes to `master`, together with lint and monitoring configuration checks.

## Evaluation

The benchmark has 80 questions in everyday words. It scores the search, the verifier, and the complete answers separately, which shows where a wrong answer comes from:

```powershell
.\.venv\Scripts\python.exe scripts/evaluate.py search
.\.venv\Scripts\python.exe scripts/evaluate.py verifier
.\.venv\Scripts\python.exe scripts/evaluate.py answers
```

These use the tuning half of the questions. Add `--split test` for the held-out half, to confirm an improvement. Currently, 64 to 65 of all 80 answers are correct, and the search finds 93% of the needed policy sections. The [quality report](results/baselines/2026-12-26-quality/README.md) explains the results and the remaining problems.

There are also three smaller sets:

```powershell
# Development questions
.\.venv\Scripts\python.exe scripts/run_cases.py --split dev

# Held-out questions
.\.venv\Scripts\python.exe scripts/run_cases.py --split eval

# Questions about restricted policies, asked as different groups
.\.venv\Scripts\python.exe scripts/run_cases.py --split permissions
```

All commands except the search score need Ollama. Results and traces are written to `results/`.

The current version passes all 19 questions in the smaller sets. An [earlier report](results/error_analysis.md) covers the first version, which answered 7 of the 8 held-out questions correctly. See the [latency baseline](results/baselines/2026-12-25-qwen4b/README.md) for response times with one question at a time.

## Monitoring

The app can publish metrics for Prometheus and send request traces to Tempo. Both are viewed in Grafana, and all three run in Docker, together with the optional Redis cache and the RabbitMQ queue. The [monitoring guide](MONITORING.md) explains how to start them, how they work, and what to check on each page.

## Project structure

| Path | Contents |
|---|---|
| `app.py`, `src/policy_qa/` | Streamlit app, HTTP API, sign-in, uploads, background worker, agents, workflow graph, retrieval, caching, metrics, and tracing |
| `data/` | [Synthetic policies](data/README.md) and evaluation questions |
| `monitoring/` | Prometheus, alert, Tempo, and Grafana configuration |
| `scripts/` | Worker, retry of failed uploads, user management, data generation, evaluation, monitoring, cache measurement, and load test utilities |
| `load/` | k6 load test script |
| `tests/` | Automated tests |
| `results/` | Evaluation results, latency baselines, and example traces |

## Limitations

- The bundled policies are synthetic, short, and free of conflicting versions.
- User accounts are kept in a local file. There is no lockout after repeated wrong passwords, and connections are not encrypted, so the services listen only on this computer.
- Uploads must be text files in the format above. PDF and Word files are not supported, and an uploaded policy can be replaced but not deleted.
- Paused questions are held in memory and do not survive a restart.
