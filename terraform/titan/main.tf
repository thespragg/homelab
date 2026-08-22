terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.78"
    }
  }

  # No backend block: state is local-only (terraform.tfstate in this dir).
  # It has already been silently rebuilt from a partial state once. Back it
  # up before any manual `state rm`/`mv`/`import`, and treat a remote
  # backend as overdue rather than optional.
}

provider "proxmox" {
  endpoint  = "https://10.0.40.200:8006"
  api_token = var.proxmox_api_token
  insecure  = true # self-signed cert on Titan

  # Snippet uploads (devbox's cloud-init user-data) go over SSH, not the API -
  # Proxmox has no HTTP endpoint for writing arbitrary files to a datastore.
  ssh {
    agent    = true
    username = "root"
  }
}
