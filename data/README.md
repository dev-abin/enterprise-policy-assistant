# Policy data

The corpus contains four fictional policies with 11 short sections, covering expenses, leave, system access, and security incidents. `scripts/generate_data.py` defines all of the content and writes the same files on every run.

| Rule | Value |
|---|---|
| Travel expense claim | 30 calendar days after returning |
| Medical reimbursement claim | 60 calendar days after treatment |
| Annual leave notice | 10 working days |
| Sick leave notification | 10 a.m. |
| Temporary system access | 7 calendar days |
| Permanent access review | 90 calendar days |
| Security incident report | 15 minutes after discovery |

Each section has a stable ID, such as `expenses/travel-deadline`, which is used for citations.

## Question sets

- `dev.jsonl`: 4 questions used during development.
- `eval.jsonl`: 8 held-out questions: 3 direct, 2 multi-section, 1 ambiguous, and 2 unsupported.

Each question lists its expected facts and source sections. These are used only for scoring and are never passed to the agents. For ambiguous questions, `reply` is the answer given when the assistant asks for clarification.

## Limitations

The two sets ask different questions but share some policy facts, so the held-out set does not measure generalization to unseen documents. The policies also omit exceptions, tables, conflicting versions, and access restrictions found in real policy documents.
