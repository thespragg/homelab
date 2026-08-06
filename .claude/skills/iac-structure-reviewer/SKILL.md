---
name: iac-structure-reviewer
description: Architectural review of an Ansible/Terraform repo — role/module boundaries, variable sprawl and shadowing, duplication, state layout, interface consistency — producing a refactor proposal document, never applied changes. Use whenever the user asks about repo structure, organization, refactoring, role or module design, variable precedence problems, group_vars sprawl, splitting or merging roles/stacks, or whether the repo will scale. Pure static analysis; no credentials needed. Load iac-conventions first.
---

# IaC Structure Reviewer

Purpose: assess whether the repo's *shape* — not individual lines — matches its conventions and will bear more weight. Output is a proposal document with migration steps, effort estimates, and risk notes. Never apply structural changes; refactors move state and break git history, so they get human review by construction.

Load `iac-conventions` first. `conventions#repository-layout`, `#variables`, `#state-and-structure`, and `#module-interfaces` are the rubric; deviations from them are findings, other observations are proposals.

## Analysis passes

Run all passes, cheapest first, before writing anything — structural findings interact (variable sprawl is often a symptom of bad role boundaries, and proposing fixes for the symptom wastes the user's time).

### 1. Layout conformance
Map the actual tree against `conventions#repository-layout`. Flag: logic in playbooks instead of roles, provider blocks inside `modules/`, env-specific values inside shared code, stray top-level dirs, roles missing standard subdirs they clearly need (templates inline-heredoc'd in tasks instead of `templates/`).

### 2. Variable topology (Ansible)
Build a table of every variable: name → every definition site (defaults / vars / group_vars per group / host_vars / playbook vars / extra-vars in scripts) → precedence level. Then flag:
- **Shadowing**: same variable at 3+ precedence levels, or defined in both `defaults/` and `vars/` (the latter silently wins and defeats overriding).
- **Sprawl**: group_vars files >~200 lines, variables in `all` that only one group uses, host_vars that should be group_vars (same value repeated across hosts).
- **Naming**: role variables missing the `<role>_` prefix (collision risk).
- **Orphans**: defined nowhere-consumed, or consumed nowhere-defined (relying on implicit env/facts).

### 3. Duplication and boundaries
- Near-duplicate task blocks across roles (compare task names + modules + key params; >~70% overlap across 5+ tasks = extraction candidate).
- Roles doing more than one job (install + configure + deploy-app in one role) vs. roles too thin to justify their interface.
- Terraform: repeated resource groups across stacks that should be a module; modules with a single caller and a leaky interface (caller passes 15+ variables that mirror resource arguments 1:1 — the module adds no abstraction).

### 4. State and dependency layout (Terraform)
- Stack granularity: states so large that `plan` is slow and blast radius spans unrelated systems, or so fragmented that one logical change touches 4 states.
- Cross-stack coupling: hardcoded IDs vs. `terraform_remote_state`/variables (findings per `conventions#state-and-structure`); dependency cycles between stacks.
- Environment parity: stacks that exist in one env but not another with no comment explaining why; per-env code that has diverged where only tfvars should differ. Diff `stacks/<envA>/<stack>` against `stacks/<envB>/<stack>` structurally.

### 5. Interface consistency
Across modules and roles: inconsistent naming for the same concept (`env` vs `environment` vs `stage`), inconsistent tagging/labeling schemes, missing `description`/`type` (per `conventions#module-interfaces`), boolean defaults that default risky behavior on.

## Output

This auditor's report has an extra section — proposals are distinct from findings:

```markdown
# Structure Review — <ISO date>
## Summary
<state of the repo in 3–5 sentences; top 3 structural risks>
## Findings
### [<severity>] <short title>
- location: <path(s)>
- violates: conventions#<section>
- evidence: <what was observed>
## Proposals
### P<N>: <title>   (priority: high|medium|low)
- problem: <which findings this addresses>
- change: <target structure, concrete — show before/after tree or interface>
- migration: <ordered steps; call out state-moving steps (`terraform state mv`, inventory renames) explicitly>
- risk: <what breaks if done wrong; rollback note>
- effort: S | M | L
```

Severity for findings follows the shared scale (`critical` reserved for structure that hides secrets or couples prod to non-prod state; most structural findings are `medium`/`low`). Proposals are never severities — they are options, ordered by leverage. Where two proposals conflict, present both and say which you'd pick and why. Do not pad: if the structure is sound, say so and keep the proposals section short or empty.
