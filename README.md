# Enterprise Policy Assistant

[![CI](https://github.com/dev-abin/enterprise-policy-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/dev-abin/enterprise-policy-assistant/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Ask a question about company policies and get an answer with its source. The assistant asks back when the answer depends on your situation, and says so when no policy covers it. It runs entirely on your own computer.

![The assistant asks which kind of claim is meant, then answers with a citation](docs/screenshot.png)

```mermaid
flowchart LR
    Q[Question] --> R[Researcher<br/>finds the policy]
    R -->|enough found| W[Writer<br/>answers from the policy]
    W --> C[Code<br/>checks the sources]
    C --> A[Answer with source]
    R -.->|something missing| R
    R -.->|unclear question| U[Asks the user]
    U -.-> R
    C -.->|invalid source| W
```

| | Result | Evidence |
|---|---|---|
| Correct answers | 67 and 66 of 80 benchmark questions in two runs, with a local 4B model | [Evaluation](#evaluation) |
| Search | 94% of the needed policy sections are in the first three results | [Evaluation](#evaluation) |
| Overload | When questions arrive 1.6 times faster than it can answer them, 95% of the accepted ones finish within about 19 seconds, instead of 56 without a limit | [Evaluation](#evaluation) |
| Restricted policies | Filtered out before the search, so their text never reaches the model | [Tests](tests/test_permissions.py) |

## Features

- **Document permissions:** users sign in, and each search covers only the policies that their groups may read.
- **Policy uploads:** editors add or replace policies while the app is running. A Celery worker processes them in the background, with RabbitMQ as the queue.
- **HTTP API:** a FastAPI service that limits concurrent questions and refuses extra ones quickly when it is busy.
- **Optional verifier:** a third agent can check every draft against the policy before the user sees it.
- **Bounded execution:** searches, corrections, clarifications, and output repairs all have fixed limits.
- **Monitoring:** Prometheus metrics, alert rules, a Grafana dashboard, OpenTelemetry request traces in Tempo, and logs in Loki that link to those traces.
- **Caching:** an optional Redis cache answers a repeated question without running the model.

Built with LangGraph, LangChain, Ollama, Chroma, FastAPI, Celery, RabbitMQ, and Streamlit.

## Why two agents

The number of agents was decided by testing on the same 80 questions, with four at once:

| Version | Correct of 80 | Median time |
|---|---:|---:|
| Researcher, writer, verifier | 62 | 11.8 s |
| Researcher, writer | 62 | 7.6 s |
| **Researcher that can search again, writer** | **67 and 66** | 7.7 and 7.4 s |

- **The researcher and the writer are separate.** When one agent had to decide and write, it asked the user too many unnecessary questions.
- **The researcher can search again** once, with other words. This mostly helps the assistant to say that no policy covers a question, instead of answering anyway.
- **The verifier is optional.** It did not raise the score, but tested alone it rejected all 18 drafts with a planted mistake. Where a wrong answer is expensive, turn it on with `POLICY_VERIFY_ANSWERS=true`.

## Getting started

You need Python 3.12, [Ollama](https://ollama.com), and about 5 GB of disk space. The model uses about 4 GB of GPU memory. Docker is needed only for uploads, caching, and monitoring, or to [run everything in Docker](#run-everything-in-docker).

With Ollama running, on Windows in PowerShell:

```powershell
git clone https://github.com/dev-abin/enterprise-policy-assistant.git
cd enterprise-policy-assistant
ollama pull qwen3.5:4b
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe scripts/manage_users.py demo
.\.venv\Scripts\python.exe -m streamlit run app.py
```

On macOS or Linux, create the environment with `python3.12 -m venv .venv`, and use `.venv/bin/python` and `cp` in all commands.

Open [http://127.0.0.1:8501](http://127.0.0.1:8501) and sign in as a demo user. The passwords are in `.runtime/demo-users.txt`. The first question also downloads about 79 MB of embedding weights.

| Try asking | Behavior |
|---|---|
| When should I submit my travel expense claim? | Answers with a citation |
| When should I submit my claim? | Asks whether you mean travel or medical expenses |
| What is the monthly parking reimbursement limit? | Declines, because no policy covers it |
| What is the salary band for a senior engineer? | Answers `asha`, who is in HR, and declines for other users |

Settings are read from `.env`, and [.env.example](.env.example) lists them all. Restart the app after changing one.

**Faster model:** `qwen3.5:4b-mtp-q4_K_M` is a version of the same model that also predicts the next token (multi-token prediction). To use it, run `ollama pull qwen3.5:4b-mtp-q4_K_M` and set it as `POLICY_MODEL` in `.env`.

### Run everything in Docker

Only Ollama runs outside Docker, so install it and pull the model first. Copy `.env.example` to `.env`, build the image, and create a secret. Save it in `.env` as `POLICY_AUTH_SECRET`:

```powershell
docker compose build app
docker compose run --rm --no-deps app python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Start everything, add the demo users, and show their passwords:

```powershell
docker compose --profile app up -d --wait
docker compose exec app python scripts/manage_users.py demo
docker compose exec app cat .runtime/demo-users.txt
```

- Save the passwords, because this file is deleted together with the container.
- After a code change, run `docker compose --profile app up -d --build --wait`. To stop everything, run `docker compose --profile app down`.
- Do not run the Python and Docker versions together, because they use the same ports. Their users and uploads are separate.
- On Linux, Ollama must also accept connections from Docker. See `OLLAMA_HOST` in the [Ollama FAQ](https://docs.ollama.com/faq).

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
.\.venv\Scripts\python.exe scripts/manage_users.py remove lena
```

Changes to users take effect immediately. Changes to a file in `data/policies/` take effect after a restart.

## Upload policies

Set `POLICY_UPLOADS_ENABLED=true` in `.env`, start the queue and a worker, and restart the app:

```powershell
docker compose up -d --wait rabbitmq
.\.venv\Scripts\python.exe scripts/run_worker.py
```

Members of `editors` then see an upload form that shows the progress of each file. A policy is a text file in this format:

```text
Groups: everyone

## abroad | Remote work from another country
Employees may work remotely from another country for up to 20 working days per year.
```

- The file name becomes the policy name. Uploading the same name again replaces the policy.
- Editors can upload only for their own groups, and can replace only policies they can read.
- Sections can have up to 256 tokens, about 180 words, and files up to 200 KB.
- If a worker stops, RabbitMQ gives its job to another one. After five failed attempts, a job moves to the `documents.failed` queue. `scripts/retry_failed.py` queues these again.

## HTTP API

Create a secret, save it as `POLICY_AUTH_SECRET` in `.env`, and start the API:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
.\.venv\Scripts\python.exe scripts/serve_api.py
```

Try it at [http://127.0.0.1:8080/docs](http://127.0.0.1:8080/docs), where **Authorize** signs you in.

| Request | Purpose |
|---|---|
| `POST /token` | Exchange a user name and password for a token |
| `POST /questions` | Ask a question. The reply has a `status`: `answered`, `abstained`, or `needs_clarification`. |
| `POST /questions/{run_id}/reply` | Answer your own clarification with `{"action": "correct", "text": "..."}`, or send `{"action": "cancel"}` |
| `POST /documents`, `GET /documents` | Upload a policy file, or list your uploads and their progress |
| `GET /health`, `GET /metrics` | Check the service, or read its totals for Prometheus |

By default, one question is answered at a time. To answer four, set `POLICY_API_MAX_ACTIVE=4` in `.env` and `OLLAMA_NUM_PARALLEL=4` for Ollama, and restart both. When too many questions arrive, the API replies with status 503 and a `Retry-After` header.

## Monitoring

Set `POLICY_METRICS_ENABLED`, `POLICY_TRACING_ENABLED`, and `POLICY_LOGS_ENABLED` to `true` in `.env`, and `POLICY_CACHE_ENABLED` to also use the cache. Then start the services and the app:

```powershell
docker compose up -d --wait
.\.venv\Scripts\python.exe scripts/serve_app.py
```

| Page | What it shows |
|---|---|
| [Dashboard](http://127.0.0.1:3000/d/policy-qa/policy-qa) | Outcomes, response times, cache, API load, and uploads |
| [Request traces](http://127.0.0.1:3000/d/request-traces/request-traces) | Where the time went in a single question |
| [Logs](http://127.0.0.1:3000/d/logs/logs) | Messages from the app, the API, and the worker |
| [Alerts](http://127.0.0.1:9090/alerts) | The state of each alert rule |

Metrics, traces, and logs never contain questions, answers, or policy text. The audit log in `results/traces/` does, including the text of restricted policies, so it is for operators only.

## Evaluation

There are 21 fictional policies with 82 short sections, some of them similar on purpose. The benchmark has 80 questions in everyday words: 40 with one answer, 14 with several facts, 8 that need a question back, and 18 that no policy answers. Half are for tuning the prompts, and the other half is held out to confirm an improvement.

```powershell
.\.venv\Scripts\python.exe scripts/evaluate.py search
.\.venv\Scripts\python.exe scripts/evaluate.py verifier
.\.venv\Scripts\python.exe scripts/evaluate.py answers --split all
```

These results are from two runs on 31 December 2026, with the faster model on an 8 GB NVIDIA GPU:

| | Tuning | Held-out | All |
|---|---:|---:|---:|
| Correct, without an unnecessary question | 34 and 34 of 40 | 33 and 32 of 40 | **67 and 66 of 80** |
| Final answer correct | 35 and 35 of 40 | 34 and 33 of 40 | 69 and 68 of 80 |

| Mistake | Count in both runs |
|---|---:|
| Listed every case instead of asking which one applies | 10 |
| Asked an unnecessary question | 7 |
| Answered although no policy covers the question | 4 |
| Found no answer although a policy has one | 3 |
| Left out a requested part | 3 |

The score does not notice everything. Three answers that counted as correct added a rule from another policy.

**Search:** 95% of the needed sections are in the first three results for the tuning questions, and 92% for the held-out ones.

**Speed:** one at a time, a clear question took about 3 seconds, and about 5 if the researcher searched again.

**Load test:** questions arrived for 90 seconds, about 1.6 times faster than the model could answer them, with four at once. The limit refuses extra questions at once instead of letting everyone wait. To repeat it, see `scripts/load_test.py --help`.

| Scenario | Answered | Refused | Median | 95th percentile | Answered per minute |
|---|---:|---:|---:|---:|---:|
| No limit | 60 | 0 | 32.8 s | 56.1 s | 24.7 |
| Limit | 41 | 20 | 12.7 s | 19.1 s | 24.4 |

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The tests use a mocked model, so Ollama is not required. Two tests need Redis or RabbitMQ and are skipped without them. [CI](.github/workflows/ci.yml) runs everything on pull requests and pushes to `master`, and also builds and starts the Docker image.

## Limitations

- The policies are synthetic, short, and tidier than real ones. The questions were written together with them, so new documents and questions would be a fairer test.
- User accounts are kept in a local file. There is no lockout after repeated wrong passwords, and connections are not encrypted, so the services listen only on this computer.
- Uploads must be text files. PDF and Word files are not supported, and an uploaded policy can be replaced but not deleted.
- Paused questions are held in memory and do not survive a restart.

## License

The code and the synthetic policies are available under the [MIT License](LICENSE). The model and the embedding model are downloaded separately, and both use the Apache License 2.0.
