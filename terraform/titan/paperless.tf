resource "proxmox_virtual_environment_container" "paperless" {
  node_name = "pve"
  vm_id     = 123

  unprivileged = true

  # keyctl (unlike nesting) can only be set by root@pam, not by the terraform
  # API token, so Ansible manages it via pct (playbooks/paperless.yml) like
  # Apollo's tailscale/unifi containers.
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
    cores = 3
  }

  # Bumped from 2048 for Tika + Gotenberg (roles/paperless), added to
  # convert/index Office documents - Tika's JVM and Gotenberg's
  # LibreOffice/Chromium conversions both add real memory pressure on top
  # of the webserver/broker containers already running here.
  memory {
    dedicated = 3072
  }

  disk {
    datastore_id = "ContainerStorage"
    size         = 16
  }

  # Primary LAN (vmbr0, 10.0.40.0/24) - the existing 10.10.0.0/24 internal
  # network (postgres/grafana/osrs-clan-bot/immich's LXC) is legacy and
  # currently unreachable; new services go on 10.0.40.0/24 instead. Caddy is
  # already on vmbr0 (10.0.40.4), not part of that legacy group.
  network_interface {
    name   = "eth0"
    bridge = "vmbr0"
  }

  initialization {
    hostname = "paperless"

    ip_config {
      ipv4 {
        address = "10.0.40.9/24"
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
