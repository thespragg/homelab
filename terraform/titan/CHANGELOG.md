# Changelog — terraform/titan

Manual state surgery and `-target` applies for this stack, per
`iac-conventions#escape-hatches`.

## 2026-08-05

- `terraform state rm proxmox_virtual_environment_container.plex` and
  `terraform state rm proxmox_virtual_environment_container.obsidian` —
  cleanup, no live infrastructure changed.

  Context: `5673ba9` ("feat: bring plex and obsidian under Terraform, add
  Caddy/AdGuard entries") added `plex.tf`/`obsidian.tf`; `efd6431` reverted
  those files the same day without first running `state rm`, leaving both
  resources orphaned in `terraform.tfstate` with no matching config. Any bare
  `terraform apply` would have proposed **destroying the live Plex container**
  (vm_id 103, still running) since Terraform saw it as "no longer in
  configuration". `obsidian` (vm_id 126) was already gone from real
  infrastructure by this point — that removal was pure state cleanup.

  Discovered while running `terraform plan` in this stack ahead of adding
  `immich.tf` (see `audits/2026-08-05-immich-remediation-plan.md`); fixed
  before any apply ran, on repo-owner confirmation.
