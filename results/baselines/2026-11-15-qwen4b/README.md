# Latency baseline: 2026-11-15

Response times before metrics were added to the application. The [2026-12-25 baseline](../2026-12-25-qwen4b/README.md) replaces this one as the current reference.

## Setup

| Setting | Value |
|---|---|
| Revision | `21ce40c` |
| Model | `qwen3.5:4b` (Q4_K_M), digest `2a654d98e6fb` |
| Runtime | Ollama 0.40.15 |
| Generation | Context 4096, output limit 700, temperature 0, seed 42 |
| Workload | Four development questions, run sequentially |

The first pass started with no model loaded, and the second reused the loaded model. Clarification replies were predefined.

## Results

| Question | First pass (s) | Warm pass (s) | Model calls |
|---|---:|---:|---:|
| Travel claim deadline | 68.59 | 8.14 | 4 |
| Ambiguous claim | 11.49 | 11.35 | 6 |
| Parking limit (unsupported) | 7.69 | 7.66 | 4 |
| Incident reporting team | 6.76 | 6.74 | 4 |

The warm pass averaged **8.47 s** per question, with a median of 7.90 s. Both passes returned the expected outcomes, with 18 model calls each and no errors.

The first model call took 61.36 s, including 34.67 s to load the model and 24.69 s to process the prompt.

Raw results: [first pass](initial.json), [warm pass](warm.json).
