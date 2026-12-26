# Load test: 2026-12-26

How the HTTP API behaves when questions arrive faster than the model can answer them, with Ollama processing one request at a time and then four.

## Setup

| Setting | Value |
|---|---|
| Model | `qwen3.5:4b`, Ollama 0.40.15 |
| Hardware | RTX 4060 Laptop GPU (8 GB) |
| Load generator | k6 2.4.0 in Docker |
| Workload | The 12 development and held-out questions in order, repeated as needed |

New questions are sent at a fixed rate, whether or not earlier ones have finished. The model is loaded before each scenario. The answer cache is off unless stated.

Every reply with status 200 counts as answered, including abstentions and requests for clarification. No request failed in any scenario. In the runs with `OLLAMA_NUM_PARALLEL=4`, every reply was also checked and had the expected outcome and sources.

## How many questions should run at once?

Twelve or thirteen questions arrive within 12 seconds, with no limit on waiting. The table shows answers per minute. Two results mean that the scenario was repeated.

| Questions running at once | `OLLAMA_NUM_PARALLEL=1` (default) | `OLLAMA_NUM_PARALLEL=4` |
|---|---:|---:|
| 1 | 7.7 | 8.5 |
| 2 | 7.8 | 8.4, 8.5 |
| 4 | 7.7 | 13.4, 16.3 |

- **By default,** Ollama processes one request at a time. Running more questions only moves the queue from the API into Ollama.
- **With four parallel requests,** capacity is about twice as high. GPU memory use was 4.4 GB. The small gain at two is repeatable, and its cause was not investigated.

## What happens when too many questions arrive?

Questions arrive for 90 seconds at about 2.5 times the capacity: 20 per minute for one at a time, and 40 per minute for four. The limit lets two more questions wait.

| Running at once | Scenario | Answered | Refused | Median | 95th percentile | Slowest | Answered per minute |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | No limit | 31 | 0 | 75.8 s | 140.1 s | 147.5 s | 7.8 |
| 1 | Limit | 14 | 17 | 20.9 s | 25.7 s | 26.8 s | 7.8 |
| 1 | Limit and answer cache | 21 | 9 | 14.6 s | 24.6 s | 25.4 s | 12.8 |
| 4 | No limit | 60 | 0 | 74.2 s | 132.8 s | 140.0 s | 15.8 |
| 4 | Limit | 28 | 33 | 20.7 s | 25.1 s | 26.2 s | 15.7 |
| 4 | Limit and answer cache | 50 | 11 | 10.0 s | 22.8 s | 23.9 s | 28.7 |

- **Without a limit,** every question is answered, but each one waits longer than the last. More capacity does not fix this; it only takes more traffic to cause it.
- **With a limit,** the API does the same amount of work per minute, and accepted questions finish within 27 seconds. The others are refused within a few milliseconds and can be retried.
- **With the cache,** reused answers skip the queue, which leaves the model free for new questions.

## Limits of this test

Most scenarios ran once, with 12 to 61 questions, so the 95th percentiles are approximate. Only 12 different questions were used, which makes cache hits more likely than with real users.

## Reproduce

Stop other programs that use the model. All six scenarios take about 15 minutes.

```powershell
.\.venv\Scripts\python.exe scripts/load_test.py one-at-a-time two-at-a-time four-at-a-time overload-unlimited overload-limited overload-cached --output results/baselines/new-load-test
```

For the second part, set `OLLAMA_NUM_PARALLEL` to 4, restart Ollama, and add these options to the overload scenarios:

```powershell
.\.venv\Scripts\python.exe scripts/load_test.py overload-unlimited overload-limited overload-cached --active 4 --per-minute 40 --output results/baselines/new-load-test
```
