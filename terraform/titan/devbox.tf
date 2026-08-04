# devbox is a VM, not an LXC, unlike the rest of Titan's workloads: it needs
# both nested Docker (Testcontainers) and a kernel NFS server, and the latter
# can't run inside an LXC container (even privileged) without giving up most
# of the isolation LXC exists for. A VM gets both natively.

resource "proxmox_download_file" "devbox_image" {
  content_type = "import"
  datastore_id = "local"
  node_name    = "pve"
  url          = "https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2"
  file_name    = "debian-12-genericcloud-amd64.qcow2"
  overwrite    = false
}

# Proxmox's own cloud-init (ciuser) doesn't actually enable root SSH login on
# Debian's cloud image - the image ships with cloud-init's disable_root=true,
# which redirects the top-level ssh_authorized_keys shorthand to the distro's
# default user instead of root. An explicit `users:` entry for root bypasses
# that redirect.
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
}

resource "proxmox_virtual_environment_vm" "devbox" {
  name      = "devbox"
  node_name = "pve"
  vm_id     = 124

  cpu {
    cores = 4
    type  = "host"
  }

  memory {
    dedicated = 12288
  }

  scsi_hardware = "virtio-scsi-pci"

  disk {
    datastore_id = "ContainerStorage"
    interface    = "scsi0"
    size         = 64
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

  tags = ["ansible"]
}
