resource "proxmox_virtual_environment_container" "devbox" {
  node_name = "pve"
  vm_id     = 124

  unprivileged = true

  # keyctl (unlike nesting) can only be set by root@pam, not by the terraform
  # API token, so Ansible manages it via pct (playbooks/devbox.yml) like
  # Apollo's tailscale/unifi containers.
  features {
    nesting = true
  }

  lifecycle {
    ignore_changes = [features]
  }

  operating_system {
    type             = "debian"
    template_file_id = "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
  }

  cpu {
    cores = 4
  }

  memory {
    dedicated = 12288
  }

  disk {
    datastore_id = "ContainerStorage"
    size         = 100
  }

  # Primary LAN (vmbr0, 10.0.40.0/24) - see note in paperless.tf about the
  # legacy 10.10.0.0/24 network.
  network_interface {
    name   = "eth0"
    bridge = "vmbr0"
  }

  initialization {
    hostname = "devbox"

    ip_config {
      ipv4 {
        address = "10.0.40.10/24"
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
