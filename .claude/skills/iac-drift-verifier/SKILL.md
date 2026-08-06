---
name: iac-drift-verifier
description: Verify that real infrastructure matches what the Ansible/Terraform repo declares — "is it actually installed/configured the way it should be." Use whenever the user asks to check drift, verify deployments, confirm packages/services/files on hosts match code, validate that an apply or playbook run actually took effect, or audit live infrastructure state against the repo. Requires read-only access (SSH for Ansible check runs, cloud credentials for terraform plan). Load iac-conventions first.
---

# IaC Drift Verifier

Purpose: detect divergence between declared state (the repo) and actual state (hosts and cloud resources). This is the only auditor that touches live systems. It is strictly read-only: check modes, plans, and fact gathering only. Never apply, never converge, never "fix while you're in there" — report and stop.

Load `iac-conventions` before starting; conventions determine which drift is a finding vs. expected (e.g. attributes covered by a documented `ignore_changes`).

## Preconditions

Confirm before running, and report which are unavailable rather than silently skipping:
- Ansible: inventory path per environment, SSH reachability, vault password availability for var loading (not for reading secrets into the report).
- Terraform: per-stack backend access and read-only cloud credentials. If credentials permit writes, note it as a finding (`severity: high`, scope-of-access) but proceed read-only.

If the user names an environment or subset of hosts/stacks, scope to that; otherwise enumerate everything and confirm scope when the full run would be large (>~20 stacks or >~50 hosts).

## Procedure

### Terraform drift
For each stack, in dependency-safe order (stacks are independent states, so parallel is fine):

```bash
terraform -chdir=<stack> init -input=false -lockfile=readonly
terraform -chdir=<stack> plan -detailed-exitcode -input=false -lock=false -out=/tmp/<stack>.plan
```

Exit codes: 0 = clean, 2 = drift/pending changes, 1 = error (report as its own finding; do not retry with looser flags). On exit 2, render the plan (`terraform show -json`) and classify each resource change:
- **Drift**: real infra changed outside Terraform (deleted, modified out-of-band).
- **Unapplied code**: repo is ahead of infra (someone merged without applying).
- **Ignorable**: attribute covered by documented `ignore_changes` — cross-check the comment requirement from `conventions#escape-hatches`; an undocumented ignore is its own finding.

Distinguish these in the report; they have different owners and different urgency.

### Ansible check runs
Per playbook, against the scoped inventory:

```bash
ansible-playbook -i <inventory> <playbook> --check --diff
```

Every reported "changed" task in check mode is potential drift. Attribute each to: config file divergence (include the diff), package/service divergence, or a task that cannot support check mode (report as a check-mode-support gap, not drift).

### Low-level spot checks
Check mode trusts task logic; go beneath it for the things that matter most. Use ad-hoc fact modules (all read-only):

```bash
ansible <hosts> -i <inventory> -m package_facts
ansible <hosts> -i <inventory> -m service_facts
ansible <hosts> -i <inventory> -m stat -a "path=<file>"
```

Compare against declared versions (from role defaults + group_vars resolution) for: pinned package versions, services enabled+running, ownership/mode of security-relevant files (keys, sudoers, service configs). Flag any package installed at a version other than its `<thing>_version` variable, and any service running that no role declares.

### Corner-cutting overlap
While reading check output, note tasks that are structurally incapable of detecting drift — `changed_when: false` on shell tasks, check-mode-skipped tasks with no `check_mode: true` support. These blind spots go in the report as findings against `conventions#idempotency`, since drift hiding is worse than drift.

## Output

Use the standard audit report format:

```markdown
# Drift Report — <scope> — <ISO date>
## Summary
<counts by severity; one-line verdict per environment/stack>
## Findings
### [<severity>] <short title>
- location: <stack or host:task/file>
- observed: <actual state>
- declared: <repo state, with file:line>
- classification: drift | unapplied-code | blind-spot | access-issue
- violates: conventions#<section> (if applicable)
- suggested action: <one line; never auto-applied>
```

Severity: `critical` = security-relevant divergence (secrets, exposed ports, auth config); `high` = functional divergence (wrong versions, stopped services, resource drift); `medium` = unapplied code; `low`/`advisory` = cosmetic or blind-spot findings. End with commands the user can run to reproduce each finding.
