---
name: iac-audit
description: Top-level dispatcher for the IaC audit suite. Use when the user asks for a full sanity check, health check, or audit of their Ansible/Terraform repo without naming a specific auditor, or asks "did the agents do this right" broadly. Selects and sequences the specialized skills (iac-corner-cutting-detector, iac-drift-verifier, iac-idempotency-checker, iac-structure-reviewer, iac-tooling-advisor), merges their reports into one, and tracks deltas against previous audit runs.
---

# IaC Audit Orchestrator

Purpose: turn "sanity check my repo" into the right subset of specialized audits and one merged report. Always load `iac-conventions` first; pass its rubric down to every auditor run.

## Selecting auditors

Default full audit runs, in this order (cheap → expensive, static → live):
1. `iac-corner-cutting-detector` — always; no prerequisites.
2. `iac-structure-reviewer` — always on full audits; skip for "recent changes only" requests.
3. `iac-tooling-advisor` — only if never run before, or if the user asks, or if a prior report's recommendations were adopted and re-inventory is due.
4. `iac-idempotency-checker` — only for roles flagged by (1) or touched in the audited range; whole-repo only on request (runtime).
5. `iac-drift-verifier` — only if credentials/SSH are available; ask before touching live systems the first time in a conversation, then proceed on subsequent runs in the same conversation.

Narrow requests map directly: "did agents cut corners" → (1) alone, diff mode; "is it actually installed right" → (5); "should we restructure" → (2); "what CI should we add" → (3). Do not run the full suite when a narrow question was asked.

With subagents available, dispatch independent auditors in parallel — (1), (2), (3) are independent; (4) waits on (1)'s flagged-role list; (5) is independent. Without subagents, run sequentially in the order above.

## Merging

All auditors emit the shared finding format (severity / location / violates / evidence / suggested fix). Merge into one report:

```markdown
# IaC Audit — <scope> — <ISO date>
## Verdict
<one paragraph: overall health, the single most important problem>
## Findings by severity
<critical first; each finding tagged with its source auditor; deduplicate — one underlying
problem reported by two auditors (e.g. changed_when: false caught statically and dynamically)
appears once with both evidence lines>
## Structural proposals
<from structure-reviewer, verbatim priority order>
## Delta since last audit
<if a previous merged report exists in the repo (e.g. audits/ or docs/audits/): fixed /
new / persisting counts, and specifically whether any previously-reported finding was
"fixed" via suppression — that is a new high finding, not a fix>
## Recommended next actions
<max 5, ordered by leverage; each maps to findings by reference>
```

Save the merged report where previous ones live (create `audits/<ISO-date>.md` if none exists, after telling the user). The delta section is the point of persisting reports: it is how quietly-lowered standards get caught across audit runs, not just within one.

## Rules inherited by all dispatched auditors

- Read-only: no auditor fixes anything in the same pass it audits. Fixing is a separate, explicitly-requested task, and re-auditing a fix should be done by a fresh pass, not by the pass that wrote it.
- Reproduce-commands: every finding a user might doubt ships the command to verify it.
