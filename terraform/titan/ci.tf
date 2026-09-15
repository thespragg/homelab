resource "proxmox_virtual_environment_container" "ci" {
  node_name = "pve"
  vm_id     = 126

  unprivileged = true

  # nesting (and likely keyctl, added via Ansible/pct like paperless) is
  # required for Docker-based CI jobs to run inside an unprivileged LXC.
  features {
    nesting = true
  }

  # initialization.user_account: the provider's Read doesn't return
  # cloud-init SSH keys for a container it didn't itself create - re-declaring
  # it here after `terraform import` reads back as a ForceNew diff every plan
  # (same class of issue as seafile.tf/paperless.tf/goaly.tf/immich.tf,
  # which all guard this the same way; this resource was missing it, which
  # is what actually surfaced when var.ssh_public_keys gained a third key -
  # user_account.keys turned out to be a forces-replacement attribute here).
  lifecycle {
    ignore_changes = [features, initialization[0].user_account]
  }

  operating_system {
    type             = "debian"
    template_file_id = "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
  }

  cpu {
    cores = 2
  }

  memory {
    dedicated = 1024
  }

  disk {
    datastore_id = "ContainerStorage"
    size         = 32
  }

  # Primary LAN (vmbr0, 10.0.40.0/24) - see note in paperless.tf about the
  # legacy 10.10.0.0/24 network.
  network_interface {
    name   = "eth0"
    bridge = "vmbr0"
  }

  initialization {
    hostname = "ci"

    ip_config {
      ipv4 {
        address = "10.0.40.12/24"
        gateway = "10.0.40.1"
      }
    }

    dns {
      servers = ["10.0.40.3"]
    }

    user_account {
      keys = var.ssh_public_keys
    }
  }

  started = true

  tags = ["ansible"]
}
