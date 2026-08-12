resource "proxmox_virtual_environment_container" "goaly" {
  node_name = "pve"
  vm_id     = 125

  unprivileged = true

  # nesting is required for the systemd mount-namespace sandboxing in
  # goaly.service (ProtectSystem= etc.) to work inside an unprivileged LXC.
  features {
    nesting = true
  }

  # features: keyctl is Ansible-managed (see comment above). operating_system
  # and initialization.user_account: the provider's Read doesn't return
  # template_file_id or cloud-init SSH keys for a container it didn't itself
  # create - re-declaring them here after `terraform import` reads back as a
  # ForceNew diff every plan (same class of issue as devbox_image's `url` in
  # devbox.tf), destroying and recreating a live container for no real change.
  lifecycle {
    ignore_changes = [features, operating_system, initialization[0].user_account]
  }

  operating_system {
    type             = "debian"
    template_file_id = "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
  }

  cpu {
    cores = 1
  }

  memory {
    dedicated = 1024
  }

  disk {
    datastore_id = "ContainerStorage"
    size         = 8
  }

  # Primary LAN (vmbr0, 10.0.40.0/24) - see note in paperless.tf about the
  # legacy 10.10.0.0/24 network.
  network_interface {
    name   = "eth0"
    bridge = "vmbr0"
  }

  initialization {
    hostname = "goaly"

    ip_config {
      ipv4 {
        address = "10.0.40.11/24"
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
