# Evaluation of the first version

This report covers prompt version 1. See the [quality report](baselines/2026-12-26-quality/README.md) for current results.

## Setup

The workflow was run once on the eight held-out questions in `data/eval.jsonl`.

| Setting | Value |
|---|---|
| Model | `qwen3.5:4b`, digest `2a654d98e6fb` |
| Runtime | Ollama 0.34.4, Python 3.12.10 |
| Hardware | RTX 4060 Laptop GPU (8 GB), 32 GB RAM |
| Prompt version | 1 |
| Limits | 1 clarification, 1 correction, 1 output repair |

The ambiguous question used a predefined reply containing only the missing user detail.

## Results

| Metric | Result |
|---|---:|
| Correct responses | 7/8 (87.5%) |
| Supported policy claims | 16/16 |
| Correct abstentions on unsupported questions | 2/2 |
| Unnecessary abstentions on answerable questions | 0/6 |
| Mean time per question | 8.21 s |
| Median time per question | 7.44 s |
| Total model calls | 34 |

A response is correct when it contains every requested fact, or abstains when the policies have no answer, and adds no false statement. Claim support covers policy statements in answered questions only.

Labels come from a single review pass against the policy text. They were not blinded or independently verified. They are stored in [reviewed_scores.json](reviewed_scores.json), and `scripts/summarize_results.py` combines them with [eval-agents.json](eval-agents.json) to produce [evaluation.json](evaluation.json).

Timings use a warm model and exclude human waiting time and initial downloads.

## Failure: unsupported statement in an abstention

`eval-08` asked for the daily meal allowance for international travel, which no policy covers. The assistant correctly abstained, but its answer also stated that no search for a specific monetary policy had been performed. The trace shows a search for `daily meal allowance amount international travel`, so the response was scored as incorrect.

**Cause:** the final step copied the verifier's internal feedback into the answer. The verifier had checked the writer's draft, but not this added text.

**Fix:** abstentions requested by the verifier now use a fixed message, and internal feedback stays in the trace. A regression test covers this behavior. The score above predates the fix.

## Issues found during development

| Issue | Resolution |
|---|---|
| The writer returned correct source IDs but omitted inline citations, causing unnecessary abstentions. | Citations are rendered from structured source IDs, and unknown IDs are rejected. |
| Both the 4B and 9B models answered ambiguous questions with a list of alternatives. | Agents state the applicable scope before choosing the next step. |
| The model left the clarification field empty when asking for clarification. | The field is always required, with a placeholder when unused. |
| The verifier requested details the user had not asked for and exhausted the correction limit. | Its instructions now cover only the original question. |
| The researcher cited document names instead of section IDs. | The output schema accepts only the retrieved section IDs. |

## Example traces

- [Direct question](traces/success.jsonl): retrieval, drafting, verification, and a cited answer.
- [Ambiguous question](traces/clarification.jsonl): the assistant asks which claim type applies, then resumes with the user's reply.

Both traces were recorded with prompt version 1. The `trace` paths in `eval-agents.json` refer to per-question logs that are not included in the repository.

## Limitations

Eight questions over a small synthetic corpus do not establish production accuracy, or show that separate agents outperform a single-pass approach. Prompt version 3 answers all eight questions correctly, but they are no longer unseen.
