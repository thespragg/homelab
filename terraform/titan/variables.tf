variable "proxmox_api_token" {
  description = "Proxmox API token in the format USER@REALM!TOKENID=SECRET"
  type        = string
  sensitive   = true
}

variable "ssh_public_keys" {
  description = "SSH public keys injected into new containers at creation time (Ansible's common role manages authorized_keys afterwards)."
  type        = list(string)
  default = [
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDybCE37umMe9ncx/tui+ahFL5cFCPXfY8GElM9ib0HM alistair.spragg@gmail.com",
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIgl6d6O1IfW9QO/0m7n0pUsxehSSz660IbBOOPFfzYB thespragg@alistair-desktop",
    # devbox's fleet-access key (roles/devbox/roles/common) - without this,
    # devbox has no key valid on a container fresh out of `terraform apply`:
    # it doesn't hold either personal key above, and its own fleet key only
    # gets added by the *first* common role run against a host, which
    # itself needs SSH access to already exist. Discovered when gitolite's
    # container needed a manual `pct exec` backfill for this exact gap
    # (see playbooks/gitolite.yml) - added here so it doesn't recur for the
    # next new host. ignore_changes on initialization[0].user_account (see
    # each container resource) means this only affects containers created
    # from here on, not a retroactive change to existing ones.
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIM+eicVY3Lhrn0KCFKMJ0u58lg7ZEyrZF73zxhjaCuYW root@devbox (fleet access)",
  ]
}
