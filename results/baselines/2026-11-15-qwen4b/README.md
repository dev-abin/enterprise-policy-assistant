# Preliminary local baseline: Qwen 3.5 4B

Date: 2026-11-15 (Asia/Calcutta).
Application revision: `21ce40cc01871dd57b540dfae8da80e1a9db77eb`.
Branch: `codex/production-learning-lab`.

## Purpose and setup

Measure the existing workflow before adding metrics, traces, or caching.
No application behavior or local model selection was changed for this experiment.

- Model: `qwen3.5:4b`, Q4_K_M, reported parameter size 4.7B.
- Digest: `2a654d98e6fba55d452b7043684e9b57a947e393bbffa62485a7aac05ee4eefd`.
- Ollama server: `0.40.15`.
- Settings: context 4096, output cap 700, temperature 0, seed 42,
  thinking disabled, keep-alive 10m, timeout 180 seconds.
- Ollama initially reported no loaded models. During the run it reported the
  model entirely in VRAM (size and size_vram both 3,138,524,281 bytes), context 4096.
- Workload: four fixed development questions, sequentially, repeated twice.
- Fixture SHA-256: `fb8eeaa2ab66b566429e46aaba22752f86583ed2bd4b4bd8bfbdf76976df3b14`.
- Clarification replies are simulated fixture replies; timing excludes real human waiting.
- Existing persistent retrieval index and embedding files were reused.

The runner measures from workflow construction to completion for each question,
including retrieval, model calls, validation, and trace writes. It excludes Python
startup, index/client initialization, UI/network rendering, and initial embedding downloads.
The first question includes on-demand model loading. This is not a complete cold-app
startup benchmark. Subsequent requests can benefit from Ollama's internal reuse;
no application Redis cache exists.

## Results

| Development case | Initial pass (seconds) | Warm pass (seconds) | Calls per pass | Observed behavior in both passes |
|---|---:|---:|---:|---|
| Direct travel deadline | 68.59 | 8.14 | 4 | Correct 30-calendar-day deadline with source |
| Ambiguous claim | 11.49 | 11.35 | 6 | Asked for clarification, then gave correct travel deadline |
| Missing parking policy | 7.69 | 7.66 | 4 | Abstained |
| Incident reporting team | 6.76 | 6.74 | 4 | Correct Security Operations team with source |

Warm-pass mean: **8.47 seconds**; median: **7.90 seconds**.
Each pass made 18 model calls and recorded zero runtime errors.
Final outputs were reviewed by the coding assistant against the development fixtures
and policy excerpts. This is not independent evaluation or a production accuracy claim.

The initial direct question's first model call took 61.358 seconds. Ollama reported
34.666 seconds loading, 24.685 seconds evaluating the prompt, and 1.986 seconds
generating output. Other model calls in that question took 2.753, 1.097, and 3.130 seconds.
Startup and first-call processing therefore materially affect this initial observation.

Four warm observations are insufficient for a useful p95 or stable capacity claim.
This run does not measure concurrent traffic or establish typical cold-start behavior.
The held-out evaluation and historical scores were left unchanged.

## Evidence and reproduction

- [Initial results](initial.json).
- [Warm results](warm.json).
- Each result records its full local JSONL trace path under `results/traces/`.
  Newly generated traces are ignored by Git and remain local.

Run this command twice in sequence, keeping the model loaded between passes:

```powershell
.\.venv\Scripts\python.exe scripts/run_cases.py --split dev --model qwen3.5:4b
```

For a deliberately unloaded-model experiment, first check `ollama ps`; if the model
is loaded and is not serving other work, `ollama stop qwen3.5:4b` unloads it.
Record whether a run starts unloaded or warm. Do not mix these observations into a
single latency statistic. Hardware, server version, and background load affect results.

## Next experiment

Keep Qwen 4B as the reference model. Compare `llama3.2:1b` separately using the same
cases and settings, first checking structured output and tool calling. Both installed
models report tool support, but that does not prove reliable workflow behavior.
Separate loading from warmed measurements, review answer quality and clarification,
and count repairs and errors before deciding whether the smaller model is useful.
No smaller-model inference was performed in this baseline.

Follow-up: the [separate Llama 1B experiment](../2026-11-15-llama1b/README.md) was faster
but skipped required clarification. Retain Qwen 4B for subsequent learning work.
