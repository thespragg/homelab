---
name: iac-idempotency-checker
description: Dynamically prove Ansible roles/playbooks are idempotent by running them twice in a disposable environment (molecule or container) and requiring zero changes on the second run. Use whenever the user asks to test idempotency, verify convergence, validate that a role is safe to re-run, molecule-test roles, or dynamically catch faked idempotency that static analysis can't. Slower than static checks — dispatch per-role, not whole-repo, unless asked. Load iac-conventions first.
---

# IaC Idempotency Checker

Purpose: catch the class of corner-cutting that static analysis cannot — tasks that succeed but are not convergent, or that claim convergence via `changed_when` lies. The proof is empirical: run twice, second run must report `changed=0`.

Load `iac-conventions` first (the `idempotency` and `shell-vs-modules` sections define pass criteria). Runs happen only in disposable environments — molecule scenarios, containers, or throwaway VMs. Never run convergence tests against real inventory; if the user asks for that, redirect them to `iac-drift-verifier` (check mode) instead.

## Scope

Per-role by default. If asked to check "everything," enumerate roles, estimate runtime (~2–10 min each), confirm, and run sequentially or in small batches. Prioritize roles touched in recent commits (`git log --since` on `roles/`) when the user's framing is "did recent work break anything."

## Procedure

### 1. Choose harness
In order of preference:
1. **Existing molecule scenario** (`roles/<role>/molecule/`): `molecule test -s <scenario>` — its built-in idempotence step is the check.
2. **No scenario, docker available**: generate a minimal throwaway scenario (driver: docker, a systemd-capable image matching the repo's target distro, converge playbook applying the role with its defaults). Place it under a temp dir, not the repo, unless the user wants it kept.
3. **No docker**: fall back to `ansible-playbook --check --diff` twice against localhost in a venv — weaker (check mode ≠ real convergence); mark results `advisory` and say why.

Detect the target distro from `meta/main.yml` platforms or existing scenarios; wrong-distro containers produce false failures.

### 2. Run
```bash
molecule converge -s <scenario>        # run 1: must succeed
molecule idempotence -s <scenario>     # run 2: must report changed=0
```
(or two `ansible-playbook` invocations capturing the recap). Capture full output; the recap line and per-task `changed` list are the evidence.

### 3. Diagnose each non-idempotent task
For every task reporting `changed` on run 2, classify:
- **Genuinely non-convergent**: shell without guards, templates with timestamps/random values, `state: latest`, commands that always rewrite. → finding, with fix (add `creates:`, make template deterministic, pin version, use module).
- **False change reporting**: task did nothing but reports changed (missing `changed_when` on shell). → finding against `conventions#idempotency`.
- **Legitimately changing**: truly time-varying tasks — must carry accurate `changed_when`; if they do, note as compliant, else finding.

Also run the inverse check: tasks with `changed_when: false` that *did* modify the system between runs (compare container state — package lists, file checksums via a quick `find ... -newer` — before/after run 2). This is the "lie detector" and the highest-value diagnosis here; a `changed_when: false` that hides real mutation is `high`.

### 4. Handler verification
If the role has handlers: after the idempotent second run, confirm no handler fired (a firing handler on a no-op run means an inline restart or a task falsely reporting changed).

## Output

Standard audit report format:

```markdown
# Idempotency Report — <roles tested> — <ISO date>
## Summary
<role>: PASS | FAIL (<n> non-idempotent tasks) | ADVISORY (check-mode fallback)
## Findings
### [<severity>] <role> / <task name>
- location: <file>:<line>
- run-2 status: changed
- classification: non-convergent | false-reporting | hidden-mutation | handler-fired
- violates: conventions#idempotency
- evidence: <task recap line / diff excerpt>
- suggested fix: <one line>
```

Severity: `high` = hidden mutation or non-convergent task in a role that manages services/security; `medium` = other non-convergent tasks; `low` = false reporting with no real mutation; `advisory` = fallback-harness results. Report only — fixes are a separate task. Clean up throwaway containers/scenarios unless asked to keep them.
