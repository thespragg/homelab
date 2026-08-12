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

## 2026-08-08

- `terraform import proxmox_virtual_environment_container.goaly pve/125`,
  `... .immich pve/127`, `... .paperless pve/123`, and
  `terraform import proxmox_virtual_environment_file.devbox_cloud_init
  "pve/local:snippets/devbox-user-data.yaml"` — state reconciliation, no live
  infrastructure changed.

  Context: `terraform/titan/terraform.tfstate` is local-only (no backend
  block in `main.tf`) and had been rebuilt from a much smaller state at some
  point (serial 11-13, tracking only `devbox_image`, `devbox`, and `ci`) -
  `goaly`, `immich`, `paperless`, and `devbox_cloud_init` were live but
  untracked. A bare `terraform plan` therefore proposed *creating* three
  containers at already-occupied vm_ids and, because the untracked cloud-init
  file's ID changed, **replacing the live devbox VM** — `devbox`'s
  `prevent_destroy` correctly refused the apply (see `devbox.tf`).

  Discovered while investigating why `prevent_destroy` was blocking every
  plan for this stack, on repo-owner request. Re-importing surfaced further
  spurious ForceNew diffs on attributes the provider's `Read` can't
  reconstruct from live state (`operating_system.template_file_id`,
  `initialization.user_account`, `immich`'s `mount_point`, and
  `devbox_cloud_init`'s `source_raw`) — addressed with `ignore_changes`
  entries in `goaly.tf`/`immich.tf`/`paperless.tf`/`devbox.tf`, same pattern
  as `devbox_image`'s existing `url` ignore. Plan converges to 0 add / 0
  destroy / 4 in-place changes as of this entry; not yet applied, pending
  repo-owner review.

  (`devbox`'s declared memory was also corrected from 12288 to 16384 to
  match the live VM instead of the other way around — 16GB was the intended
  spec, not drift; README updated to match.)

  The local-only state file remains a standing risk — it's already been
  rebuilt from a partial state once. Worth a remote backend before this
  happens again.
