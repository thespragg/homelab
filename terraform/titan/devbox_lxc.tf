# devbox as an LXC, replacing the VM in devbox.tf.
#
# devbox was a VM for exactly one reason: it ran a kernel NFS server to export
# its own /root, which an unprivileged container cannot do. That job now
# belongs to Titan itself (roles/code_share), so the last thing forcing a full
# VM is gone - and an LXC gets the shared code dataset as a bind mount at
# native ZFS speed instead of over the network.
#
# The two coexist deliberately: this container is built alongside the running
# VM so the home directory can be copied across, then the VM is stopped and
# this one takes over 10.0.40.10. See the migration runbook in README.md.
resource "proxmox_virtual_environment_container" "devbox_lxc" {
  node_name = "pve"
  vm_id     = 131

  unprivileged = true

  # keyctl (unlike nesting) can only be set by root@pam, not by the terraform
  # API token, so Ansible manages it via pct (playbooks/devbox.yml), same
  # pattern as ai.tf/seafile.tf/immich.tf. Docker needs both: nesting to run
  # containers at all, keyctl for Testcontainers' own runtime. The mp0 bind
  # mount and the /dev/net/tun entry Tailscale needs have the same root@pam
  # restriction, so they are also Ansible-managed, not declared here.
  features {
    nesting = true
  }

  # features: keyctl is Ansible-managed (see above). operating_system and
  # initialization.user_account: the provider's Read doesn't return
  # template_file_id or cloud-init SSH keys for a container it didn't itself
  # create, so after any future `terraform import` these read back as a
  # ForceNew diff on every plan (same class of issue as ai.tf/seafile.tf).
  # mount_point: mp0 is Ansible-managed too - it's on the real container but
  # deliberately absent from this config, which would otherwise read as
  # "remove it" (also ForceNew) every plan.
  lifecycle {
    ignore_changes = [features, operating_system, initialization[0].user_account, mount_point]

    # devbox holds state the rest of the fleet doesn't - dotfiles, three
    # distinct SSH identities, Docker volumes - and the same reasoning that
    # guarded the VM applies here. Any plan that would destroy or replace it,
    # including a forced replacement from an attribute change, must error out
    # rather than proceed.
    prevent_destroy = true
  }

  # Debian 12, not 13, unlike the newer containers on this host. roles/devbox
  # keys its Docker apt repo off ansible_distribution_release and installs
  # Microsoft's packages-microsoft-prod.deb for
  # ansible_distribution_major_version - so matching the outgoing VM's
  # bookworm keeps this a pure VM-to-LXC move with no toolchain risk. Moving
  # devbox to Debian 13 is a separate change with its own verification.
  operating_system {
    type             = "debian"
    template_file_id = "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
  }

  cpu {
    cores = 4
  }

  # The VM had 14336 dedicated and reserved it whether or not it was in use.
  # A container's limit is a cgroup ceiling, so this can sit higher than the
  # VM's without costing Titan anything at idle - which matters on a host
  # already running 20 guests in 54GB.
  memory {
    dedicated = 16384
    swap      = 4096
  }

  # Source checkouts live on the mp0 bind mount, not here, so this only has to
  # hold /usr, /opt (Flutter, the Android SDK, Rider's backend), /var/lib/docker
  # and regenerable caches. Note ContainerStorage is `sparse 0`: Proxmox
  # reserves this whole size against the pool up front, which
  # playbooks/devbox.yml clears immediately afterwards.
  disk {
    datastore_id = "ContainerStorage"
    size         = 80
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

  # No `protection = true`, unlike the VM in devbox.tf. Proxmox's protection
  # mode blocks mountpoint and disk changes, not just deletion - and the mp0
  # bind mount of the code dataset has to be applied with `pct set` from
  # playbooks/devbox.yml, because the terraform API token can't set it
  # (root@pam only). The two are mutually exclusive: with protection on,
  # `pct set --mp0` fails with "protection mode enabled", and a later
  # `pct resize` of the rootfs would fail the same way. This is why none of
  # the other Titan containers set it either. prevent_destroy above still
  # stops Terraform destroying or replacing this container; what is given up
  # is the guard against a manual deletion through the Proxmox GUI.
  #
  # The state that made the VM worth locking has also moved: source now lives
  # on Media/code, which is bind-mounted, sanoid-snapshotted, and outlives the
  # container entirely.

  tags = ["ansible"]
}
