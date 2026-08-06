resource "proxmox_virtual_environment_container" "immich" {
  node_name = "pve"
  # 126 is occupied by a stale/orphaned terraform state entry ("obsidian",
  # already-destroyed real container - see the terraform state drift flagged
  # to the repo owner) - using 127 to stay clear of it entirely.
  vm_id = 127

  unprivileged = true

  # keyctl (unlike nesting) can only be set by root@pam, not by the terraform
  # API token, so Ansible manages it via pct (playbooks/immich.yml), same
  # pattern as paperless.tf/goaly.tf. The mp0 bind mount below has the same
  # root@pam restriction (confirmed via a failed apply: "mount point type
  # bind is only allowed for root@pam") so it's also Ansible-managed, not
  # declared here.
  features {
    nesting = true
  }

  lifecycle {
    ignore_changes = [features]
  }

  operating_system {
    type             = "debian"
    template_file_id = "local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst"
  }

  cpu {
    cores = 8
    # Titan runs ~18 other guests on 4 physical cores; pin cpuunits so Immich
    # (and its ML workload) can't starve every other guest's CPU share.
    units = 2048
  }

  memory {
    dedicated = 12288
    swap      = 2048
  }

  disk {
    datastore_id = "ContainerStorage"
    size         = 32
  }

  start_on_boot = true

  startup {
    order = 10
  }

  # Primary LAN (vmbr0, 10.0.40.0/24) - see note in paperless.tf about the
  # legacy 10.10.0.0/24 network.
  network_interface {
    name   = "eth0"
    bridge = "vmbr0"
  }

  # mp0 (bind mount of the dedicated Media/immich-data ZFS dataset onto
  # /data/immich) is set via `pct set` in playbooks/immich.yml instead of
  # here - see the features{} comment above.

  initialization {
    hostname = "immich"

    ip_config {
      ipv4 {
        address = "10.0.40.13/24"
        gateway = "10.0.40.1"
      }
    }

    dns {
      servers = ["8.8.8.8", "8.8.4.4"]
    }

    user_account {
      keys = var.ssh_public_keys
    }
  }

  started = true

  tags = ["ansible"]
}
