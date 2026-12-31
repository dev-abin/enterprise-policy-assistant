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
| Correct answers | 67 and 66 of 80 benchmark questions in two runs, with a local 4B model | [Answer quality](#answer-quality) |
| Search | 94% of the needed policy sections are in the first three results | [Search](#search) |
| Overload | When questions arrive 1.8 times faster than it can answer them, 95% of the accepted ones finish within about 20 seconds, instead of 76 without a limit | [Load test](#load-test) |
| Restricted policies | Filtered out before the search, so their text never reaches the model | [Tests](tests/test_permissions.py) |

The most common mistakes are listing every case instead of asking which one applies, and an unnecessary question back to the user. [Answer quality](#answer-quality) lists these and the other failures.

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

The number of agents was decided by testing on the same 80 questions.

**The researcher and the writer are separate.** When one agent had to decide and write, it asked the user too many unnecessary questions. The table shows the 40 held-out questions, which were not used to adjust the prompts, in two runs of an earlier version:

| Version | Correct of 40 | Unnecessary questions to the user | Model calls |
|---|---:|---:|---:|
| **Researcher, writer, verifier** | **32 and 31** | 6 and 3 | about 4 |
| One agent that decides and writes, plus the verifier | 25 and 24 | 11 and 12 | about 2 |
| One agent, no verifier | 25 and 26 | 11 and 9 | about 1 |

The simpler versions also used a different prompt and searched with the user's own words, so the number of agents is not the only difference.

**The verifier is optional.** Without it, the score stayed the same and answers were about 40% faster. **The researcher can search again** once, with other words, when the first search missed something. These are all 80 questions, with four at once:

| Version | Correct of 80 | Median time |
|---|---:|---:|
| Researcher, writer, verifier | 62 | 11.8 s |
| Researcher, writer | 62 | 7.6 s |
| **Researcher that can search again, writer** | **67 and 66** | 7.7 and 7.4 s |

The second search rarely finds a new section. It mostly helps the assistant to say that no policy covers a question, instead of answering anyway. Those questions take longer: about 5 instead of 3 seconds, one at a time.

Code always checks that the cited sources exist, but not that the answer says the same as the policy. Where a wrong answer is expensive, turn on the verifier with `POLICY_VERIFY_ANSWERS=true`. Tested alone, it [rejected all 18 drafts with a planted mistake](#verifier). It has not been measured on all 80 questions together with searching again.

## Getting started

You need Python 3.12, [Ollama](https://ollama.com), and about 5 GB of disk space. Docker is needed only for uploads, caching, and monitoring, or to [run everything in Docker](#run-everything-in-docker) without installing Python. The results were measured with Python 3.12.10 on Windows, with an 8 GB NVIDIA GPU. The latest [answer quality](#answer-quality) used Ollama 0.40.26 and the [faster version of the model](#use-the-faster-model), and the earlier results Ollama 0.40.15. The model uses about 4 GB of GPU memory. Its ID in `ollama list` was `d8b0f5e9760c`; a different ID means that the model has been updated since.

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

On macOS or Linux:

```bash
git clone https://github.com/dev-abin/enterprise-policy-assistant.git
cd enterprise-policy-assistant
ollama pull qwen3.5:4b
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
.venv/bin/python scripts/manage_users.py demo
.venv/bin/python -m streamlit run app.py
```

Open [http://127.0.0.1:8501](http://127.0.0.1:8501) and sign in as one of the demo users, whose passwords are in `.runtime/demo-users.txt`. The first question downloads about 79 MB of embedding weights, which later runs reuse.

The other commands in this guide are written for PowerShell. On macOS or Linux, use `.venv/bin/python` instead of `.\.venv\Scripts\python.exe`.

### Use the faster model

This version of the same model also predicts the next token and checks it (multi-token prediction). It answered as many benchmark questions correctly and is faster when one question runs at a time. See [Speed](#speed). It is a 4.1 GB download. With it loaded, about 5 GB of GPU memory was in use, including other programs.

```powershell
ollama pull qwen3.5:4b-mtp-q4_K_M
```

Then set it in `.env` and restart the app:

```dotenv
POLICY_MODEL=qwen3.5:4b-mtp-q4_K_M
```

### Run everything in Docker

This starts the chat page, the API, the upload worker, and all the services they use. Only Ollama runs outside Docker, so install it and run `ollama pull qwen3.5:4b` first. The image needs about 1.6 GB of disk space.

Copy `.env.example` to `.env`, build the image, and create a secret for the API. Save the secret in `.env` as `POLICY_AUTH_SECRET`:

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

Save the passwords, because this file is deleted together with the container. The chat page is at [http://127.0.0.1:8501](http://127.0.0.1:8501) and the API at [http://127.0.0.1:8080/docs](http://127.0.0.1:8080/docs). The first question takes longer, because Ollama has to load the model.

| Task | Command |
|---|---|
| Use a new version of the code | `docker compose --profile app up -d --build --wait` |
| Run another command of this guide | `docker compose exec app python scripts/...` |
| Read the output of a program | `docker compose logs app`, `api`, or `worker` |
| Stop everything | `docker compose --profile app down` |

Instead of building the image, you can download the one that [CI](.github/workflows/ci.yml) stored after its last successful run on `master`:

```powershell
docker compose pull app
```

While the image is private, this needs access to it. Run `docker login ghcr.io` first, with your GitHub user name and a [personal access token](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#authenticating-to-the-container-registry) with the `read:packages` scope as the password.

Users, uploads, and the audit log are kept in Docker volumes, separate from those of a Python installation. Stop the programs in one place before starting them in the other, because both use the same ports. On Linux, Ollama must also accept connections from Docker, which it does not by default. See `OLLAMA_HOST` in the [Ollama FAQ](https://docs.ollama.com/faq).

### Example questions

| Question | Behavior |
|---|---|
| When should I submit my travel expense claim? | Answers with a citation |
| When should I submit my claim? | Asks whether you mean travel or medical expenses |
| What is the monthly parking reimbursement limit? | Declines, because no policy covers it |
| What is the salary band for a senior engineer? | Answers `asha`, who is in HR, and declines for other users |

## Configuration

Settings are read from `.env` in the repository root. [.env.example](.env.example) lists every variable with its default, including the model, Ollama host, token limits, temperature, seed, and timeout.

Process environment variables override `.env`. Restart the app after changing a setting. All agents use the same model, which must already be installed in Ollama.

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

Changes to users take effect immediately. Changes to a file in `data/policies/` take effect after a restart, and uploads do not need one. Restricted policies are removed before the search, so their text never reaches the model.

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

If a worker stops during a job, RabbitMQ gives the job to another worker, or keeps it until one starts. If RabbitMQ is unavailable, the upload is refused with status 503, and questions still work.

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

When too many questions arrive, the API replies with status 503 and a `Retry-After` header instead of making everyone wait. The [load test](#load-test) shows the effect.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The tests use a mocked model, so Ollama is not required. One test needs Redis and one needs RabbitMQ. They are skipped unless `POLICY_TEST_REDIS_URL` and `POLICY_TEST_QUEUE_URL` are set. The RabbitMQ test uses the queues of the address it is given, so use a separate virtual host, not the one of the app. [CI](.github/workflows/ci.yml) runs them on pull requests and pushes to `master`, together with lint, a build and start of the Docker image, and monitoring configuration checks. If everything passes on `master`, the image is stored in the GitHub container registry.

## Evaluation

The benchmark has 80 questions in everyday words. It scores the search, the verifier, and the complete answers separately, which shows where a wrong answer comes from:

```powershell
.\.venv\Scripts\python.exe scripts/evaluate.py search
.\.venv\Scripts\python.exe scripts/evaluate.py verifier
.\.venv\Scripts\python.exe scripts/evaluate.py answers
```

These use the tuning half of the questions. Add `--split test` for the held-out half, to confirm an improvement.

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

For the complete answers, the summary shows three numbers for each half:

| Field | Meaning |
|---|---|
| `correct_without_unneeded_question` | The main score: the answer is right, and the user was not asked for nothing |
| `correct` | The final answer is right, even if the user was asked an unnecessary question first |
| `unneeded_questions` | How often the assistant asked although it had what it needed |

Nine questions that led to unnecessary questions before have a prepared reply, so the run can continue. If the assistant asks an unnecessary question anywhere else, that run stops and counts as wrong, so `correct` can be slightly too low.

The latest answer quality, the speed, and the first load test table were measured on 31 December 2026. The other results are from 26 December 2026 with prompt version 3, and their raw data, except for the load test, is in [results/baselines/](results/baselines/). Version 4 changed one example in the researcher's prompt, which did not clearly reduce unnecessary questions. Version 5 removed output that was not needed. Version 6 lets the researcher search again, and the verifier became optional at the same time.

### Questions and policies

There are 21 fictional policies with 82 short sections. Some rules are similar on purpose: a lost laptop must be reported within 1 hour, a security incident within 15 minutes, and a personal data breach within 24 hours.

| Benchmark category | Questions | What it tests |
|---|---:|---|
| `direct` | 40 | One section has the answer |
| `multi` | 14 | Two or more facts, usually from two sections |
| `ambiguous` | 8 | The assistant must ask for a missing detail first |
| `missing` | 18 | No policy has the answer, although some mention the topic |

Half of each category is for tuning, and the other half is held out to confirm an improvement. The expected facts are used only for scoring and never reach the agents.

### Answer quality

Two runs of all 80 questions with prompt version 6, without the verifier, and with the [faster version of the model](#use-the-faster-model):

| | Tuning | Held-out | All |
|---|---:|---:|---:|
| Correct, without an unnecessary question | 34 and 34 of 40 | 33 and 32 of 40 | **67 and 66 of 80** |
| Final answer correct | 35 and 35 of 40 | 34 and 33 of 40 | 69 and 68 of 80 |

These are the 27 outcomes that were not fully correct, out of 160:

| Outcome | Count |
|---|---:|
| Listed every case instead of asking which one applies | 10 |
| Asked an unnecessary question | 7 |
| Answered although no policy covers the question | 4 |
| Found no answer although a policy has one | 3 |
| Left out a requested part | 3 |

All answers were also read once. None contained an invented number, but some applied a rule to a case it does not cover. Three of these were scored as correct: in both runs, the bus ticket answer also asked for receipts and an approval that belong to travel expenses, and in one run, wedding leave got the notice period of annual leave. With the verifier turned on, the bus ticket answer was still accepted.

#### Earlier runs

These runs used prompt version 3:

| Two runs of each half | Correct |
|---|---:|
| Tuning questions | 31 and 33 of 40 |
| Held-out questions | 33 and 32 of 40 |

The [comparison with one agent](#why-two-agents) used separate runs, so its numbers differ slightly. These are the 31 outcomes that were not correct, out of 160:

| Outcome | Count |
|---|---:|
| Asked an unnecessary question | 14 |
| Found no answer although a policy has one | 9 |
| Listed every case instead of asking which one applies | 7 |
| Answered although no policy covers the question | 1 |

All answers were also read once. None contained an invented rule, number, or responsibility, but one left out a condition.

#### Verifier

The verifier was also tested alone, on 18 good drafts and 18 with a planted mistake. In three runs it accepted 16, 17, and 18 of the good ones, and rejected all the bad ones. Four more drafts list every case instead of asking which one applies. This is its weak spot: the latest version rejected only one of them in both of its runs, and otherwise did as well as before (17 and 18 good drafts accepted, all 18 planted mistakes rejected). Explaining its reasons before giving a verdict made it stricter, and clearer rules stopped it from rejecting good drafts. This did not measurably change the complete answers: the average went from 62.5 to 64.5 of 80, which is within the normal variation between runs.

### Search

These scores cover the 62 questions that the policies can answer, searched with the user's own words. The agents see the first three results.

| Half | Needed sections in the first 3 results | In the first 10 |
|---|---:|---:|
| Tuning | 95% | 98% |
| Held-out | 92% | 97% |

Search caused only three of the wrong outcomes in the first run, so hybrid search or reranking could improve only a few answers.

### Speed

About 85% of the model's time goes into writing its output, so all three changes reduce that. Each row is one run of the 80 questions, with four at once:

| Version | Correct | Median time | Tokens written per question |
|---|---:|---:|---:|
| `qwen3.5:4b`, prompt version 4 | 61 | 14.6 s | not compared |
| Faster version of the model, prompt version 4 | 61 | 13.6 s | 488 |
| Faster version of the model, prompt version 5 | 62 | 11.8 s | 401 |
| The same, without the verifier | 62 | 7.6 s | not compared |

- **Faster version of the model:** nine recorded model calls took 17.9 instead of 22.4 seconds one at a time. With four at once there was no gain (10.4 and 9.9 seconds).
- **Prompt version 5:** the researcher and verifier write a question for the user only when they need to ask. Before, they filled in an empty one every time.

The scores differ by less than the normal variation between runs, so the changes made the assistant faster, not better.

With one question at a time and the model already loaded, the current version took a median of 3.2 seconds for eight clear questions, instead of 5.6 with the verifier and prompt version 5. An earlier version took 8.8 seconds on average, with different questions, and 98.8% of that was the model.

### Load test

Questions arrived for 90 seconds, about 1.8 times faster than the model could answer them, with four at once. The limit lets two more questions wait. These runs used prompt version 5 with the verifier, so the current version should answer more per minute:

| Scenario | Answered | Refused | Median | 95th percentile | Answered per minute |
|---|---:|---:|---:|---:|---:|
| No limit | 61 | 0 | 43.9 s | 75.8 s | 22.1 |
| Limit | 36 | 24 | 15.0 s | 20.2 s | 21.3 |

The limit does not make the model faster. It does about the same amount of work, but refuses the extra questions almost at once instead of letting everyone wait. To repeat the test, see `scripts/load_test.py --help`.

An earlier version, with `qwen3.5:4b` and prompt version 3, was also tested with one question at a time and with the answer cache. Questions arrived about 2.5 times faster than that version could answer them:

| Questions at once | Scenario | Answered | Refused | Median | 95th percentile | Answered per minute |
|---:|---|---:|---:|---:|---:|---:|
| 1 | No limit | 31 | 0 | 75.8 s | 140.1 s | 7.8 |
| 1 | Limit | 14 | 17 | 20.9 s | 25.7 s | 7.8 |
| 4 | No limit | 60 | 0 | 74.2 s | 132.8 s | 15.8 |
| 4 | Limit | 28 | 33 | 20.7 s | 25.1 s | 15.7 |
| 4 | Limit and answer cache | 50 | 11 | 10.0 s | 22.8 s | 28.7 |

### Limits of these results

- The policies, questions, and expected facts were written together, so they are more consistent than real ones. Nobody else reviewed them.
- The held-out questions are about the same policies, and their failures were read while the question set was checked. New documents and questions would be a fairer test.
- The latest version ran only twice on the 80 questions and most others once, so a difference of a few answers is not meaningful.
- Most load test scenarios ran once, with 31 to 61 questions sent, so the 95th percentiles are approximate. Only 12 different questions were used, which helps the cache.

## Monitoring

The app can publish metrics for Prometheus, send request traces to Tempo, and send logs to Loki. All of them are viewed in Grafana and run in Docker, together with the optional Redis cache and the RabbitMQ queue.

Enable them in `.env`:

```dotenv
POLICY_METRICS_ENABLED=true
POLICY_TRACING_ENABLED=true
POLICY_LOGS_ENABLED=true
```

To also use the cache, add `POLICY_CACHE_ENABLED=true`. Then start the services and the app:

```powershell
docker compose up -d --wait
.\.venv\Scripts\python.exe scripts/serve_app.py
```

| Page | What it shows |
|---|---|
| [Dashboard](http://127.0.0.1:3000/d/policy-qa/policy-qa) | Outcomes, response times, cache, API load, and uploads |
| [Request traces](http://127.0.0.1:3000/d/request-traces/request-traces) | Where the time went in a single question |
| [Logs](http://127.0.0.1:3000/d/logs/logs) | Messages from the app, the API, and the worker |
| [Alerts](http://127.0.0.1:9090/alerts) | The state of each alert rule. Notifications are not configured. |

Metrics, traces, and logs never contain questions, answers, or policy text. The audit log in `results/traces/` does, including the text of restricted policies, so it is for operators only. After a wrong cached answer, clear the cache with `docker compose restart redis`.

## Project structure

| Path | Contents |
|---|---|
| `app.py`, `src/policy_qa/` | Streamlit app, HTTP API, sign-in, uploads, background worker, agents, workflow graph, retrieval, caching, metrics, and tracing |
| `data/` | Synthetic policies and evaluation questions |
| `Dockerfile`, `compose.yaml` | The image of the app, and all services that run in Docker |
| `monitoring/` | Prometheus, alert, Tempo, Loki, and Grafana configuration |
| `scripts/` | Worker, retry of failed uploads, user management, data generation, evaluation, monitoring, cache measurement, and load test utilities |
| `load/` | k6 load test script |
| `docs/` | Screenshot for this page |
| `tests/` | Automated tests |
| `results/` | Raw evaluation results and example traces |

## Limitations

- The bundled policies are synthetic, short, and free of exceptions, tables, and conflicting versions.
- User accounts are kept in a local file. There is no lockout after repeated wrong passwords, and connections are not encrypted, so the services listen only on this computer.
- Uploads must be text files in the format above. PDF and Word files are not supported, and an uploaded policy can be replaced but not deleted.
- Paused questions are held in memory and do not survive a restart.

## License

The code and the synthetic policies are available under the [MIT License](LICENSE). The model and the embedding model are downloaded separately, and both use the Apache License 2.0.
