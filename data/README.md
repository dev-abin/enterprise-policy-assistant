# Policy data

The corpus contains six fictional policies with 15 short sections. Expenses, leave, system access, and security incidents are open to everyone. Compensation is restricted to HR, and administration to IT. `scripts/generate_data.py` defines all of the content and writes the same files on every run.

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

- `dev.jsonl`: 4 questions used during development.
- `eval.jsonl`: 8 held-out questions: 3 direct, 2 multi-section, 1 ambiguous, and 2 unsupported.
- `permissions.jsonl`: 7 questions, each asked as a member of the listed groups. Four ask for text that those groups may not read and should be declined.

Each question lists its expected facts and source sections. These are used only for scoring and are never passed to the agents. For ambiguous questions, `reply` is the answer given when the assistant asks for clarification.

## Limitations

The two sets ask different questions but share some policy facts, so the held-out set does not measure generalization to unseen documents. The policies also omit exceptions, tables, and conflicting versions found in real policy documents.
