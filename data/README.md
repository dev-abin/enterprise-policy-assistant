# Policy data

The corpus contains 21 fictional policies with 82 short sections. Compensation is restricted to HR and administration to IT. All others are open to everyone.

Several rules are similar on purpose, so that the search has to find the right one. For example, a lost laptop must be reported within 1 hour, a security incident within 15 minutes, and a personal data breach within 24 hours.

`scripts/generate_data.py` writes the six original policies, listed below, and the three small question sets. The other policies and `benchmark.jsonl` are edited directly.

| Rule | Value |
|---|---|
| Travel expense claim | 30 calendar days after returning |
| Medical reimbursement claim | 60 calendar days after treatment |
| Annual leave notice | 10 working days |
| Sick leave notification | 10 a.m. |
| Temporary system access | 7 calendar days |
| Permanent access review | 90 calendar days |
| Security incident report | 15 minutes after discovery |
| Senior engineer salary band (HR) | 90,000 to 120,000 euros |
| Emergency administrator access (IT) | 4 hours |

The `Groups` line at the top of each file lists who may read it. A file without this line stops the app from starting.

Each section has a stable ID, such as `expenses/travel-deadline`, which is used for citations.

## Question sets

- `benchmark.jsonl`: 80 questions for measuring changes, described below.
- `verifier.jsonl`: 40 drafts for testing the verifier alone. 18 are good, and 22 have a planted mistake, named in `problem`.
- `dev.jsonl`: 4 questions used during development.
- `eval.jsonl`: 8 held-out questions: 3 direct, 2 multi-section, 1 ambiguous, and 2 unsupported.
- `permissions.jsonl`: 7 questions, each asked as a member of the listed groups. Four ask for text that those groups may not read and should be declined.

Each question lists its expected facts and source sections. These are used only for scoring and are never passed to the agents. For ambiguous questions, `reply` is the answer given when the assistant asks for clarification.

## Benchmark

The questions are worded as an employee might ask them, often without the terms of the policy: "My laptop got nicked on the train" instead of "lost or stolen devices".

| Category | Questions | Tests |
|---|---:|---|
| `direct` | 40 | One section has the answer |
| `multi` | 14 | Two or more facts, usually from two sections |
| `ambiguous` | 8 | The assistant must ask for a missing detail first |
| `missing` | 18 | The policies have no answer, although some mention the topic |

Each category is divided equally between two halves. Use `tune` to find out what to improve. Use `test` only to confirm an improvement, because a change that is fitted to known questions may not help with new ones.

Every entry in `facts` is a list of accepted wordings, of which one must be in the answer. `tests/test_scoring.py` checks that the facts are in the listed sections.

## Limitations

The question sets ask different questions about the same policies, so they do not measure generalization to unseen documents. The policies and the benchmark questions were written together, which makes them more consistent than real ones. The policies also omit exceptions, tables, and conflicting versions found in real policy documents.
