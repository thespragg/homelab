resource "proxmox_virtual_environment_container" "gitolite" {
  node_name = "pve"
  vm_id     = 129

  unprivileged = true

  # No docker here (gitolite is a plain SSH + git-shell setup, see
  # roles/gitolite), so unlike every other app LXC in this file this one
  # needs no nesting/keyctl feature at all.

  # operating_system and initialization.user_account: the provider's Read
  # doesn't return template_file_id or cloud-init SSH keys for a container it
  # didn't itself create - re-declaring them here after `terraform import`
  # reads back as a ForceNew diff every plan (same class of issue as
  # seafile.tf/paperless.tf).
  lifecycle {
    ignore_changes = [operating_system, initialization[0].user_account]
  }

  operating_system {
    type             = "debian"
    template_file_id = "local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst"
  }

  cpu {
    cores = 1
  }

  # Git object storage + gitolite's own SSH dispatch - light enough that this
  # is generous headroom, not a sized-for-load guess.
  memory {
    dedicated = 512
  }

  disk {
    datastore_id = "ContainerStorage"
    size         = 16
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

  initialization {
    hostname = "gitolite"

    ip_config {
      ipv4 {
        address = "10.0.40.15/24"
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
