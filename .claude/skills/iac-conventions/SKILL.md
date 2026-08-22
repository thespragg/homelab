---
name: iac-conventions
description: The repo owner's authoritative conventions for Ansible and Terraform code in this repository. ALWAYS load this skill before auditing, reviewing, writing, or modifying any Ansible playbook/role or Terraform module/stack in this repo, and before running any of the iac-* audit skills (drift-verifier, corner-cutting-detector, idempotency-checker, structure-reviewer, tooling-advisor). Findings and code that ignore these conventions are wrong even if they follow generic best practice.
---

# IaC Conventions

This document is the single source of truth for what "correct" means in this repository. Auditor skills cite sections of this file in their findings (e.g. `violates: conventions#shell-vs-modules`). Generic best practice is a fallback, not an override: where this file and a linter default disagree, this file wins.

## Repository layout

```
ansible/
  inventories/<env>/hosts.yml       # one inventory per environment
  inventories/<env>/group_vars/
  inventories/<env>/host_vars/
  roles/<role>/                     # standard role layout (tasks, defaults, handlers, templates, meta)
  playbooks/*.yml                   # thin playbooks: hosts + roles + minimal vars only
terraform/
    modules/<module>/                 # reusable modules, no provider blocks inside
    stacks/<env>/<stack>/             # root modules; one state per stack
```

Rules derived from layout:
- Playbooks contain no `tasks:` blocks except trivial glue; real logic lives in roles.
- Terraform modules never declare `provider` blocks or backends; only stacks do.
- No environment-specific values hardcoded in roles or modules — they arrive via inventory vars or stack tfvars.

## Ansible

### shell-vs-modules
`shell`/`command`/`raw` are permitted only when no module covers the operation. Every `shell`/`command` task requires:
- a `creates:`/`removes:` guard or an explicit `changed_when:` that reflects reality (never a blanket `changed_when: false` to silence idempotency checks), and
- a one-line comment stating why no module was used.

`raw` is permitted only for bootstrap (pre-Python) tasks.

### error-handling
- `ignore_errors: true` is banned. Use `failed_when:` with a real condition, or `block/rescue` with explicit recovery.
- `failed_when: false` requires a comment explaining which failure modes are acceptable and why.

### idempotency
Every playbook must converge: a second run against an already-configured host reports zero changes. Tasks that legitimately change every run (timestamps, notifications) must set accurate `changed_when:` so reporting stays truthful.

### packages-and-versions
- `state: present` with an explicit version variable (defined in `defaults/main.yml`) — never `state: latest`.
- Version variables named `<thing>_version`, overridable per environment.

### variables
- Role defaults in `defaults/main.yml`; environment overrides in `group_vars`; host-specific values in `host_vars`. Nothing in `vars/main.yml` unless it is a true constant.
- No variable defined at more than two precedence levels. `-e` extra-vars only for one-off operator actions, never encoded in scripts/CI.
- Naming: `<role>_<name>` prefix for all role variables to avoid collisions.

### secrets
- No plaintext secrets anywhere in the repo, including defaults, test fixtures, and comments.
- Secrets arrive via ansible-vault files (named `vault.yml`, encrypted, referenced from group_vars) or an external lookup. A `vault.yml` that is not vault-encrypted is a critical finding.

### handlers-and-services
Service restarts happen via handlers, not inline tasks, so a config change and restart stay coupled and a no-op run restarts nothing.

## Terraform

### pinning
- `required_version` set in every stack; provider versions pinned with `~>` to a minor version.
- Module sources referencing git pin to a tag or SHA, never a branch.
- `.terraform.lock.hcl` is committed.

### state-and-structure
- One state per stack; no monolithic root module spanning environments.
- Cross-stack references via `terraform_remote_state` data sources or explicit variables — never hardcoded IDs copied from another stack's outputs.

### escape-hatches
- `local-exec`/`remote-exec` provisioners are banned; configuration management is Ansible's job. Exception requires a comment naming why and a linked issue.
- `lifecycle { ignore_changes }` requires a comment explaining what external process owns the attribute.
- No changelog requirement for `-target` applies or manual state surgery (`state rm`/`mv`). A narrative log is a bad guardrail — a fresh agent has to trust the author's judgment of what mattered, and it can enforce a bad decision just by looking like a considered one. If a manual state operation reveals a standing risk (e.g. no remote backend), encode it at the point of danger instead: a `lifecycle` block, an inline comment on the resource/stack it actually concerns, or fixing the risk outright — not a log entry.

### module-interfaces
- Every variable and output has a `description`. Variables have explicit `type`. Booleans default to the safe/off value.
- Modules validate their inputs (`validation` blocks) where an invalid value would produce a confusing downstream error.

## Definition of done

A change is done when:
1. `ansible-lint` / `terraform fmt -check` + `terraform validate` pass with no new suppressions.
2. New/changed roles pass a double-run idempotency check.
3. No new `# noqa`, `ignore_errors`, `ignore_changes`, or lint suppression without an accompanying comment and justification.
4. Docs updated if the role/module interface changed.

## Suppression policy

Any suppression (`# noqa <rule>`, tflint ignore annotations, checkov skips) must carry an inline justification. A bare suppression is itself a finding, regardless of whether the suppressed rule mattered.
