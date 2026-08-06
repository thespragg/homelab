---
name: iac-corner-cutting-detector
description: Static + git-history audit of an Ansible/Terraform repo for shortcuts, suppressed errors, faked idempotency, and quietly-lowered standards — especially changes introduced by AI agents. Use whenever the user asks to review recent changes, check whether agents cut corners, audit code quality, scan for anti-patterns, review a PR/commit range, or sanity-check the repo without touching live infrastructure. Pure read-only static analysis; needs no credentials. Load iac-conventions first.
---

# IaC Corner-Cutting Detector

Purpose: find places where the code *works* but honesty was sacrificed — errors silenced, idempotency faked, versions unpinned, conventions bypassed — with special attention to when each shortcut was introduced and by which commit. Load `iac-conventions` first; it defines which patterns are violations vs. sanctioned exceptions (a pattern with the required justification comment is compliant, not a finding).

Read-only. Never fix findings in the same pass; report them.

## Scope selection

Two modes; pick based on the request:
- **Full-repo sweep**: baseline audit of everything. Findings in old, stable code get context noted ("present since <date>, predates conventions") — still reported, but distinguished from regressions.
- **Diff audit** (default when the user mentions recent work, agents, a branch, or a commit range): `git diff <range>` and audit only introduced/modified lines, but read enough surrounding file to judge context. If no range given, use merge-base with the default branch, or the last N days of commits — ask one direct question only if neither is inferable.

## Pattern catalog

Search with `grep -rn` (and yaml/hcl-aware reading — do not regex-match inside comments as if they were code). For each hit, check whether the conventions-required justification comment is present before calling it a finding.

### Ansible
| Pattern | Why it's a shortcut | Convention |
|---|---|---|
| `ignore_errors: true` | Failure silenced entirely | error-handling |
| `failed_when: false` (uncommented) | Task can never fail; masks breakage | error-handling |
| `changed_when: false` on `shell`/`command` | Fakes idempotency; hides real changes | idempotency |
| `shell`/`command` where a module exists (apt/yum/copy/template/lineinfile/service/user/git/uri...) | Bypasses module state logic | shell-vs-modules |
| `shell` without `creates`/`removes`/accurate `changed_when` | Non-convergent by construction | shell-vs-modules |
| `state: latest` | Unpinned; runs are unreproducible | packages-and-versions |
| `# noqa` (uncommented) | Suppressed linter without justification | suppression-policy |
| inline `service:`/`systemd:` restart instead of a handler | Restart decoupled from change | handlers-and-services |
| hardcoded IPs, hostnames, ports, paths in roles | Environment leakage into shared code | variables |
| plaintext value assigned to `*password*`, `*secret*`, `*token*`, `*key*` vars; unencrypted `vault.yml` | Secret exposure — always critical | secrets |
| `when: false`, commented-out task blocks, `tags: never` on new tasks | Work disabled instead of done | definition-of-done |
| `TODO`/`FIXME`/`HACK`/`temporary`/`for now` in changed lines | Self-confessed shortcut | definition-of-done |

### Terraform
| Pattern | Why it's a shortcut | Convention |
|---|---|---|
| `lifecycle { ignore_changes }` (uncommented) | Drift deliberately hidden | escape-hatches |
| `local-exec`/`remote-exec` provisioner | Imperative escape from declarative model | escape-hatches |
| unpinned provider / `>=`-only constraints / branch-ref module sources | Unreproducible builds | pinning |
| missing/uncommitted `.terraform.lock.hcl` | Same | pinning |
| hardcoded resource IDs, ARNs, AMIs copied between stacks | Broken cross-stack contract | state-and-structure |
| `count`/`for_each` gated on a var defaulting resources off | Feature shipped disabled | definition-of-done |
| tflint/checkov/trivy skip annotations (uncommented) | Suppressed scanner | suppression-policy |
| variables without `type`/`description`; outputs without `description` | Eroded module interface | module-interfaces |
| `provider` block inside `modules/` | Module reuse broken | repository-layout |

### Agent-shortcut signatures (cross-cutting)
Patterns disproportionately produced by agents satisfying a task checker rather than the intent:
- A failing task "fixed" by adding suppression rather than changing behavior — detect via git: the commit that adds `ignore_errors`/`noqa`/`ignore_changes` touching a line that a recent prior commit created.
- Tests or assertions (molecule verifiers, `validation` blocks, CI steps) deleted or weakened in the same commit that changes the code they covered.
- Retry loops (`until`/`retries`) added around a task instead of fixing why it fails intermittently, without a comment.
- Large duplicated blocks instead of extending an existing role/module (compare against existing roles by name/function).
- Commit messages claiming more than the diff does ("fix idempotency" while adding `changed_when: false`).

## Git attribution

For every finding in diff mode, and every `high`+ finding in sweep mode, run `git log -L` or `git blame` on the offending lines and record: introducing commit, author, date, and commit message. Group the report's summary by commit so the user sees which change-sets carried shortcuts. If authorship metadata distinguishes agent commits (bot author, `Co-Authored-By`, branch naming), break those out explicitly.

## Output

Standard audit report format (same as other iac-* auditors, so reports merge):

```markdown
# Corner-Cutting Report — <scope> — <ISO date>
## Summary
<finding counts by severity; per-commit rollup in diff mode>
## Findings
### [<severity>] <short title>
- location: <file>:<line>
- pattern: <catalog entry>
- violates: conventions#<section>
- introduced: <sha> <date> <author> — "<subject>"   (omit if not attributed)
- evidence: <the offending line(s), trimmed>
- suggested fix: <one line>
```

Severity: `critical` = secrets/plaintext vault; `high` = silenced failures, faked idempotency, deleted tests; `medium` = unpinned versions, banned constructs with no comment; `low` = interface erosion, TODOs. No auto-fixing — end with the three highest-value fixes if the user wants a follow-up task.
