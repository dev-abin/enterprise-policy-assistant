# Answer quality: 2026-12-26

Search and answer scores on the 80 [benchmark questions](../../../data/README.md#benchmark), before and after a change to the verifier.

| Setting | Value |
|---|---|
| Model | `qwen3.5:4b` (Q4_K_M), digest `d8b0f5e9760c`, temperature 0, seed 42 |
| Policies | 21 policies, 82 sections. The questions were asked without group membership. |
| Requests | Four questions at once |
| Revision | `a9a9207` with prompt version 2 before the change, and prompt version 3 after it |

## Search

Each question was searched with the user's own words, without the model. The 62 questions with an answer in the policies are included.

| Half | Needed sections in the first result | In the first 3 | In the first 5 | In the first 10 | Reciprocal rank |
|---|---:|---:|---:|---:|---:|
| Tuning | 61% | 95% | 98% | 98% | 0.82 |
| Held-out | 66% | 92% | 94% | 97% | 0.83 |

The agents see the first 3 results. The first column cannot reach 100%, because 12 questions need two sections.

## Verifier

The verifier was given drafts written for this test, without the other agents: 18 good ones, and 18 with a planted mistake such as a wrong number, a missing part, or a rule stretched to another case.

| Version | Good drafts accepted | Bad drafts rejected |
|---|---|---|
| Before | 16 and 15 of 18 | 17 and 17 of 18 |
| Reasons before the verdict | 14 and 14 of 18 | 18 and 18 of 18 |
| Clearer rules | 17 and 17 of 18 | 16 and 16 of 18 |
| Both, as used now | 16, 17, and 18 of 18 | 18, 18, and 18 of 18 |

- **Reasons before the verdict:** a model writes its output in order. The verifier used to choose a verdict first and explain it afterwards, and once accepted a draft while explaining that a requested fact was missing.
  Its longest output rose from 336 to 534 tokens, with a limit of 700.
- **Clearer rules:** the verifier rejected correct answers because the question used other words than the policy, or because it knew nothing about the user. It must now name a wrong statement or a missing fact.

**Known weakness:** four more drafts list the rules for every case instead of asking which case applies. The old version accepted them in 12 of 12 attempts, and the new one in 10 of 12. The rule for this case is not followed, and a stronger wording made the output exceed its limit.

## Complete answers

Every question was run twice with each version.

| | Before | After |
|---|---:|---:|
| Correct, tuning half | 33 and 32 of 40 | 31 and 33 of 40 |
| Correct, held-out half | 30 and 30 of 40 | 33 and 32 of 40 |
| **Correct, average of 80** | **62.5** | **64.5** |

**This does not show a real improvement.** With the same version, 12 questions had a different outcome in the second run before the change, and 7 after it. So a difference of two is within the normal variation. The verifier itself improved, but it caused few of the wrong outcomes.

Outcomes that were not correct, in 160 answers each:

| Outcome | Before | After |
|---|---:|---:|
| Asked an unnecessary question | 16 | 14 |
| Found no answer although a policy has one | 10 | 9 |
| Listed every case instead of asking | 5 | 7 |
| Answered although no policy covers the question | 4 | 1 |

All answers were also read in a single pass. None contained an invented rule, number, or responsibility. The rules do not notice every omission: one answer about repaying a course did not mention that this applies only above 1,000 euros.

## What to improve next

The search is not the main problem. It had found the needed sections in all but three of the wrong outcomes of the first run. Most of the others come from the researcher, which decides whether to ask the user:

- It asks when the question uses an everyday word, such as "login secret".
- It asks "Are you an employee or a contractor?", which is an example from its own prompt. No policy makes this distinction.
- It does not ask when the rules for all cases are in one section.

Hybrid search or reranking could therefore improve only a few answers.

## Limits

- The policies, questions, and expected facts were written together. They are more consistent than real ones and were not independently reviewed.
- The first run used another wording of question `test-15`, which asked about something that no policy mentions.
- Failures in the held-out half were read while the question set was checked. No change was made for them, but a new held-out set would give a fairer result.

## Reproduce

```powershell
.\.venv\Scripts\python.exe scripts/evaluate.py search --split all
.\.venv\Scripts\python.exe scripts/evaluate.py verifier --parallel 4
.\.venv\Scripts\python.exe scripts/evaluate.py answers --split all --parallel 4
```

The last command takes about seven minutes. `--parallel` should match `OLLAMA_NUM_PARALLEL`.

Raw results: [search](search.json), [verifier](verifier-after.json), answers before ([1](before-1.json), [2](before-2.json)) and after ([tuning 1](after-tune-1.json), [tuning 2](after-tune-2.json), [held-out 1](after-test-1.json), [held-out 2](after-test-2.json)).
