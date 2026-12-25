# Latency baseline: 2026-12-25

Reference response times for the current application and model.

## Setup

| Setting | Value |
|---|---|
| Revision | `f6bcdaf` |
| Model | `qwen3.5:4b` (Q4_K_M), digest `d8b0f5e9760c` |
| Runtime | Ollama 0.40.15 |
| Hardware | RTX 4060 Laptop GPU (8 GB), model fully in GPU memory |
| Generation | Context 4096, output limit 700, temperature 0, seed 42 |
| Workload | Four development questions, run sequentially |

The first pass started with no model loaded and was followed by three warm passes. Clarification replies were predefined. Times cover the full workflow for each question and exclude application startup and UI rendering.

## Results

| Question | First pass (s) | Warm 1 (s) | Warm 2 (s) | Warm 3 (s) | Warm mean (s) | Model calls |
|---|---:|---:|---:|---:|---:|---:|
| Travel claim deadline | 21.45 | 7.90 | 8.34 | 8.00 | 8.08 | 4 |
| Ambiguous claim | 10.88 | 12.01 | 11.65 | 11.53 | 11.73 | 6 |
| Parking limit (unsupported) | 8.05 | 8.55 | 8.40 | 8.31 | 8.42 | 4 |
| Incident reporting team | 7.08 | 7.21 | 7.15 | 7.01 | 7.12 | 4 |

Warm passes averaged **8.84 s** per question, with a median of 8.33 s and a range of 7.01 to 12.01 s. Every pass returned the expected outcomes, with 18 model calls, no output repairs, and no errors.

Model calls account for 98.8% of warm response time. Retrieval, validation, and trace writes took 0.3 s or less per question. Caching retrieval results would therefore have little effect on latency; reducing model calls would have the most.

The [2026-11-15 baseline](../2026-11-15-qwen4b/README.md) averaged 8.47 s. The model build and the application both changed between the two, so the difference cannot be attributed to either one.

Twelve warm measurements are too few for a reliable p95, and concurrent requests were not tested.

Raw results: [first pass](initial.json), [warm 1](warm-1.json), [warm 2](warm-2.json), [warm 3](warm-3.json).

## Reproduce

Confirm that `ollama ps` lists no loaded model, then run this command four times:

```powershell
.\.venv\Scripts\python.exe scripts/run_cases.py --split dev --model qwen3.5:4b
```
