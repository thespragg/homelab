resource "proxmox_virtual_environment_container" "ai" {
  node_name = "pve"
  vm_id     = 130

  unprivileged = true

  # keyctl (unlike nesting) can only be set by root@pam, not by the terraform
  # API token, so Ansible manages it via pct (playbooks/ai.yml), same pattern
  # as seafile.tf/immich.tf/paperless.tf. The mp0 bind mount below has the
  # same root@pam restriction, so it's also Ansible-managed, not declared
  # here.
  features {
    nesting = true
  }

  # features: keyctl is Ansible-managed (see comment above). operating_system
  # and initialization.user_account: the provider's Read doesn't return
  # template_file_id or cloud-init SSH keys for a container it didn't itself
  # create - re-declaring them here after `terraform import` reads back as a
  # ForceNew diff every plan (same class of issue as seafile.tf/immich.tf).
  # mount_point: mp0 is Ansible-managed too - it's on the real container but
  # deliberately absent from this config, which would otherwise read as
  # "remove it" (also ForceNew) every plan.
  lifecycle {
    ignore_changes = [features, operating_system, initialization[0].user_account, mount_point]
  }

  operating_system {
    type             = "debian"
    template_file_id = "local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst"
  }

  cpu {
    cores = 2
  }

  memory {
    dedicated = 6144
    # The harness drives .NET builds in /code - Roslyn/NuGet restores spike
    # well past the idle web-UI footprint in a way seafile/goaly's flat
    # services don't.
    swap = 2048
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

  # mp0 (bind mount of the dedicated Media/code ZFS dataset onto /code) is
  # set via `pct set` in playbooks/ai.yml instead of here - see the
  # features{} comment above.

  initialization {
    hostname = "ai"

    ip_config {
      ipv4 {
        address = "10.0.40.16/24"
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
