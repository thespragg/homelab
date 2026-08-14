resource "proxmox_download_file" "devbox_image" {
  content_type = "import"
  datastore_id = "local"
  node_name    = "pve"
  url          = "https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2"
  file_name    = "debian-12-genericcloud-amd64.qcow2"
  overwrite    = false

  # This resource was terraform-imported after the fact (it predates this
  # state file) - the provider's Read doesn't return `url` for a file it
  # didn't itself download, so it reads back empty and would otherwise show
  # a permanent diff that forces replacement (url is ForceNew) on every
  # plan, destroying and re-downloading a file that ci.tf also depends on.
  lifecycle {
    ignore_changes = [url]
  }
}

resource "proxmox_virtual_environment_file" "devbox_cloud_init" {
  content_type = "snippets"
  datastore_id = "local"
  node_name    = "pve"

  source_raw {
    file_name = "devbox-user-data.yaml"
    data      = <<-EOF
      #cloud-config
      users:
        - name: root
          lock_passwd: false
          ssh_authorized_keys:
      %{~for key in var.ssh_public_keys~}
            - ${key}
      %{~endfor~}
    EOF
  }

  # Same class of issue as devbox_image's `url` above: this resource was
  # terraform-imported after the fact, and the provider's Read doesn't return
  # `source_raw` content for a file it didn't itself upload - it reads back
  # empty and would otherwise show a permanent diff that forces replacement
  # (source_raw is ForceNew), which then cascades into replacing devbox
  # itself via user_data_file_id below. Trade-off: editing ssh_public_keys or
  # the cloud-config body now requires `terraform taint` (or re-import) to
  # actually push the change, since drift here is deliberately invisible.
  lifecycle {
    ignore_changes = [source_raw]
  }
}

resource "proxmox_virtual_environment_vm" "devbox" {
  name      = "devbox"
  node_name = "pve"
  vm_id     = 124

  cpu {
    cores = 4
    type  = "host"
  }

  # Was 14336 (14GB) - live usage from inside the guest (`free -h` via `ssh
  # dev`) showed only ~1.1GB actually used, no swap even configured, load
  # average ~0. 8192 (8GB) keeps generous headroom over that for real dev
  # workloads (builds, local docker, editors) while giving the other ~6GB
  # back to the pool - see the 2026-08 RAM/storage investigation. QEMU can't
  # hot-shrink memory, so this needs the VM rebooted to actually take effect.
  memory {
    dedicated = 8192
  }

  scsi_hardware = "virtio-scsi-pci"

  disk {
    datastore_id = "ContainerStorage"
    interface    = "scsi0"
    size         = 128
    import_from  = proxmox_download_file.devbox_image.id
  }

  # Primary LAN (vmbr0, 10.0.40.0/24) - see note in paperless.tf about the
  # legacy 10.10.0.0/24 network.
  network_device {
    bridge = "vmbr0"
    model  = "virtio"
  }

  initialization {
    datastore_id = "ContainerStorage"

    ip_config {
      ipv4 {
        address = "10.0.40.10/24"
        gateway = "10.0.40.1"
      }
    }

    dns {
      servers = ["8.8.8.8", "8.8.4.4"]
    }

    user_data_file_id = proxmox_virtual_environment_file.devbox_cloud_init.id
  }

  operating_system {
    type = "l26"
  }

  on_boot = true
  started = true

  # Proxmox-level delete lock: blocks removal via API/CLI/GUI regardless of
  # Terraform. Belt-and-suspenders alongside the lifecycle guard below.
  protection = true

  tags = ["ansible"]

  # devbox holds state (Testcontainers volumes, NFS exports, dev work) that
  # would be painful to lose. Any plan that would destroy or replace this VM
  # - including forced replacements from attribute changes - must error out
  # instead of proceeding.
  lifecycle {
    prevent_destroy = true
  }
}
