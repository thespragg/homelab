---
name: iac-tooling-advisor
description: One-shot inventory and gap analysis of the lint/test/CI tooling around an Ansible/Terraform repo, producing a prioritized adoption plan (ansible-lint, tflint, fmt/validate, checkov/trivy, molecule, pre-commit, plan-in-CI, scheduled drift detection). Use when the user asks what tooling or CI they should add, how to automate their audits, to review their pipeline, or to set up linting/scanning/pre-commit for the repo. Load iac-conventions first.
---

# IaC Tooling Advisor

Purpose: replace recurring manual audits with automation where possible, and say honestly where it isn't. This is a one-shot advisor, not a recurring auditor: once its recommendations land, the corner-cutting and idempotency skills partly become CI jobs, and agent audits shift to interpreting failures and covering what tools can't (structural judgment, convention nuance, drift diagnosis).

Load `iac-conventions` first — recommended tool configs must encode the conventions (e.g. an ansible-lint config that bans `ignore_errors` enforces `conventions#error-handling` automatically), and must not fight them.

## Step 1: Inventory what exists

Read-only scan for:
- Configs: `.ansible-lint`, `.yamllint`, `.tflint.hcl`, `.checkov.yaml`, `.trivyignore`, `.pre-commit-config.yaml`, `molecule/` dirs, editorconfig.
- CI: `.github/workflows/`, `.gitlab-ci.yml`, `Jenkinsfile`, etc. Note which checks run, on what triggers, and whether any are advisory-only (`|| true`, `continue-on-error`, allow_failure) — an installed-but-neutered check is a gap, and worth flagging harder than a missing one because it manufactures false confidence.
- Suppression debt: count `# noqa` / skip annotations (feed from or cross-reference a corner-cutting report if one exists).
- Versions: are the tools themselves pinned (pre-commit rev, CI action versions)?

## Step 2: Gap analysis against the standard stack

Evaluate presence/config-quality/enforcement for each layer. Recommend only what the repo's actual content justifies — no kubernetes scanners for a repo with no manifests.

| Layer | Tools | Catches | Replaces manual audit? |
|---|---|---|---|
| Format | `terraform fmt -check`, yamllint | Noise in diffs | Fully |
| Static lint | ansible-lint, tflint, `terraform validate` | Most of the corner-cutting pattern catalog | Largely — with rules configured to conventions |
| Security scan | checkov or trivy (pick one, justify), secret scanning (gitleaks) | Misconfigs, committed secrets | Largely |
| Test | molecule per role (idempotence step on) | Non-convergent roles | Partly — CI runs it, agents diagnose failures |
| Local gate | pre-commit (fmt + lint + gitleaks) | Shortcuts before they're committed | Shifts detection left |
| CI plan | `terraform plan` on PR, posted to the PR | Unreviewed infra changes | New capability |
| Scheduled drift | nightly `plan -detailed-exitcode` + weekly `--check` runs, alerting on nonzero | Out-of-band changes | Automates iac-drift-verifier's core loop |

For each gap, state which convention section and which manual audit skill it automates — that is the justification, not "best practice says so."

## Step 3: The plan

Order by leverage-per-effort, not by layer. Typical ordering rationale: pre-commit + lint first (stops new debt), secret scanning immediately regardless (critical class), CI plan next (visibility), molecule and drift schedules last (highest setup cost). Deviate when inventory says otherwise — e.g. if CI already lints but with `|| true`, fixing enforcement is step 1 and costs one line.

Provide, for each recommendation:
- exact config file content (encoding the conventions — ship a real `.ansible-lint` with rules enabled/skipped per `iac-conventions`, not a stub),
- the CI job definition for the repo's actual CI system,
- a suppression-debt policy: existing violations get a dated baseline file rather than blanket skips, and the baseline only shrinks.

Configs are deliverables the user applies — write them to files and present them, but do not modify the repo's existing CI/config in place unless explicitly asked.

## Output

```markdown
# Tooling Review — <ISO date>
## Current state
<inventory table: layer / tool / present / enforced / config quality>
## Gaps
### [<severity>] <gap>
- automates: <manual audit / conventions#section it would enforce>
- currently: <missing | present-but-neutered | misconfigured>
## Adoption plan
### Step <n>: <title>  (effort: S|M|L)
- delivers: <what stops being a manual problem>
- files: <configs provided alongside this report>
## What stays manual
<explicitly: structural review, convention judgment calls, drift diagnosis, anything tools can't express>
```

Severity: `critical` = no secret scanning, or checks neutered on the path to prod; `high` = no lint/validate enforcement; `medium` = missing test/plan layers; `low` = formatting, polish. Keep "What stays manual" honest — overpromising automation is exactly the corner-cutting this suite exists to catch.
