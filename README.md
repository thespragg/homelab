# Homelab

## Prerequisites
- Ansible, Terraform installed
- SSH key access to hosts
- Vault password file at `~/.ansible/vault-password`

## First-time Proxmox setup (Apollo)

Run the Ansible proxmox playbook, then create the Terraform API token on Apollo:

```bash
pveum user add terraform@pve
pveum role add Terraform -privs "Datastore.Allocate Datastore.AllocateSpace Datastore.AllocateTemplate Datastore.Audit Pool.Allocate Sys.Audit Sys.Console Sys.Modify VM.Allocate VM.Audit VM.Clone VM.Config.CDROM VM.Config.Cloudinit VM.Config.CPU VM.Config.Disk VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options VM.Migrate VM.PowerMgmt SDN.Use"
pveum aclmod / -user terraform@pve -role Terraform
pveum user token add terraform@pve terraform --privsep 0
```

```bash
# Set vars
cp terraform/apollo/terraform.tfvars.example terraform/apollo/terraform.tfvars

cd terraform/apollo && terraform init && terraform apply
```

## First-time Proxmox setup (Titan)

Titan is a second, separately-managed Proxmox host (not part of the `proxmox` Ansible group/role - only its LXCs are managed from this repo). To let Terraform provision containers on it, create an API token the same way as on Apollo, run on Titan itself:

```bash
pveum user add terraform@pve
pveum role add Terraform -privs "Datastore.Allocate Datastore.AllocateSpace Datastore.AllocateTemplate Datastore.Audit Pool.Allocate Sys.Audit Sys.Console Sys.Modify VM.Allocate VM.Audit VM.Clone VM.Config.CDROM VM.Config.Cloudinit VM.Config.CPU VM.Config.Disk VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options VM.Migrate VM.PowerMgmt SDN.Use"
pveum aclmod / -user terraform@pve -role Terraform
pveum user token add terraform@pve terraform --privsep 0
```

Then:

```bash
cp terraform/titan/terraform.tfvars.example terraform/titan/terraform.tfvars
# edit terraform.tfvars — add the token secret

cd terraform/titan && terraform init && terraform apply
```

This provisions the `paperless` LXC (10.0.40.9) using the `debian-12-standard` template already cached on Titan's `local` storage. Once it's up, run:

```bash
ansible-playbook playbooks/paperless.yml
```

**Assumptions baked into `terraform/titan/paperless.tf` that haven't been verified against a live apply yet** — check these before running `terraform apply`:
- Storage pool `ContainerStorage` is used for the container rootfs (confirmed present via `pvesm status`, but not exercised by Terraform yet).
- The container attaches to `vmbr0` (10.0.40.0/24, gateway 10.0.40.1) — this is Titan's primary LAN bridge, not the legacy `10.10.0.0/24` internal network (`vmbr1`) that postgres/grafana/osrs-clan-bot/immich (Titan's LXC copy) currently sit on. That network is currently unreachable and is being phased out; `inventory/hosts.yml` and `postgres_host` in `inventory/group_vars/all/vars.yaml` already assume postgres will be reachable at `10.0.40.7` — the actual migration to `vmbr0` still needs to happen.
- Caddy runs on Apollo at `10.0.40.4`, on the same subnet as `paperless` (10.0.40.9), so the reverse proxy entry in `inventory/host_vars/caddy/vars.yml` should work once `playbooks/caddy.yml` is re-run — it just needs postgres to be reachable first for paperless itself to come up.

## Building the installed OPNsense image

Build and configure the installed disk once, upload it privately to R2, and set
`opnsense_img_url` to a presigned download URL. The complete build procedure is
in `bootstrap/opnsense/README.md`.

Proxmox applies the VLAN tags before frames reach the VM. Do not create VLAN
subinterfaces in OPNsense. Terraform fixes the NIC order and MAC addresses as:

| OPNsense NIC | Purpose | VLAN | Address |
|---|---|---:|---|
| `vtnet0` | WAN1 | 901 | PPPoE/ISP configuration baked into image |
| `vtnet1` | WAN2 | 902 | Reserved until adoption |
| `vtnet2` | MGMT | 10 | `10.0.10.1/24` |
| `vtnet3` | DEVICES | 20 | `10.0.20.1/24` |
| `vtnet4` | IOT | 30 | `10.0.30.1/24` |
| `vtnet5` | HOMELAB | 40 | `10.0.40.1/24` |
| `vtnet6` | GUEST | 50 | `10.0.50.1/24` |

**Set interface addresses:**
```
MGMT: 10.0.10.1/24, no gateway or DHCP
DEVICES: 10.0.20.1/24, DHCP 10.0.20.100–200
IOT: 10.0.30.1/24, DHCP 10.0.30.100–200
HOMELAB: 10.0.40.1/24, DHCP 10.0.40.100–200
GUEST: 10.0.50.1/24, DHCP 10.0.50.100–200
```

The renderer also disables hardware offloading and adds the initial MGMT rule
allowing Apollo (`10.0.10.2`) to reach OPNsense. WAN1 is rendered as PPPoE on
`vtnet0`; its username and password come from `vault_opnsense_pppoe_username`
and `vault_opnsense_pppoe_password` in Apollo's encrypted vault. Ansible owns
later changes.

## Running

```bash
ansible-playbook playbooks/proxmox.yml
ansible-playbook playbooks/osrs-clan-bot.yml
ansible-playbook playbooks/postgres.yml
ansible-playbook playbooks/paperless.yml
ansible-playbook playbooks/monitoring.yml
ansible-playbook playbooks/goaly.yml
ansible-playbook playbooks/caddy.yml
cd terraform/apollo && terraform apply
```

Terraform — provision LXCs on Titan:
```bash
cd terraform/titan && terraform apply
```

## Dev box

`devbox` is a personal .NET development VM on Titan (10.0.40.10, 4 cores/16GB/128GB), so
Rider (JetBrains Gateway) and VS Code (Remote-SSH) give the same environment from both an
arm64 Mac and an x64 workstation without syncing files between them. It's a VM rather than
an LXC (unlike the rest of Titan's workloads) because it needs both nested Docker
(Testcontainers) and a kernel NFS server, and NFS server support doesn't work inside an LXC
container — even privileged — without giving up most of the isolation LXC exists for.
Provision it from a Debian cloud image:

```bash
cd terraform/titan && terraform apply
ansible-playbook playbooks/devbox.yml
```

The role installs Docker (for Testcontainers), the .NET SDKs listed in
`devbox_dotnet_versions` (currently 9.0 and 10.0), zsh/oh-my-zsh with your git identity
set from `devbox_git_user_name`/`devbox_git_user_email` in
`inventory/host_vars/devbox/vars.yml`, and an NFSv4-only export of `devbox_nfs_export_path`
(default `/root`) for Finder-level folder access — restricted by ufw to
`devbox_nfs_allowed_hosts` (also in `inventory/host_vars/devbox/vars.yml`; defaults to the
same client machines already trusted for direct postgres access — add your machine's IP if
it's not one of those). It's reachable directly at 10.0.40.10 on the LAN, or from anywhere
via the existing Tailscale subnet router (see `playbooks/tailscale.yml`). It also runs its
own Tailscale client (plain client, not a router — `tailscale_advertise_routes` stays empty;
auth key in `inventory/host_vars/devbox/vault.yml`, see `vault.yml.example`), so it has its
own tailnet identity and can reach other tailnet peers directly — e.g. `adb` over Tailscale
to a phone that's on the tailnet but not part of any advertised subnet. It also resolves internally at
`dev.host.internal.thespragg.dev` (direct to the VM, not through Caddy — devbox doesn't run a
web service to proxy), and is pre-added to `postgres_allowed_hosts` in
`inventory/host_vars/postgres/vars.yml` so local dev work can reach the shared postgres
without another Ansible run.

**Client-side setup (per machine, not Ansible-managed):**

Add an SSH alias so both Rider Gateway and VS Code Remote-SSH can just target `devbox`:
```
# ~/.ssh/config
Host devbox
    HostName 10.0.40.10
    User root
    IdentityFile ~/.ssh/id_ed25519
```

For Finder-level folder access (in addition to editing through Rider/VS Code, which needs
none of this), mount the NFS export:
```bash
mkdir -p ~/devbox
sudo mount -t nfs -o vers=4,resvport 10.0.40.10:/root ~/devbox
# Unmount with: sudo umount ~/devbox
```

If NFS ports aren't reachable (e.g. off-LAN without Tailscale), SSHFS works over plain SSH
instead:
```bash
brew install --cask macfuse
brew install gromgit/fuse/sshfs-mac
# Approve the macFUSE system extension in System Settings > Privacy & Security, then reboot if prompted.

mkdir -p ~/devbox
sshfs devbox:/root ~/devbox -o volname=devbox,reconnect,ServerAliveInterval=15,ServerAliveCountMax=3
# Unmount with: umount ~/devbox
```

## Skylight

`skylight` is a local-LAN web UI for the [pi.dev](https://pi.dev) coding agent (from the
`skylight` repo). It was previously served at `https://ai.internal.thespragg.dev` — that
name now belongs to the DeepSeek Harness below — and currently runs on devbox without a
Caddy front end (reachable only on the box itself or via SSH). It runs as a systemd unit
directly **on devbox itself** rather than in its own LXC/VM — Skylight wraps pi's agent SDK
in-process (local filesystem + child-process calls against `SKYLIGHT_CWD`, not RPC to a
remote host), so colocating it on devbox is what gives it genuinely zero added latency to
the dev environment it operates against, the same toolchain Rider/VS Code Remote-SSH already
treat as the real dev machine. Deploy it after devbox itself:

```bash
ansible-playbook playbooks/devbox.yml
ansible-playbook playbooks/skylight.yml
```

The role installs the global `pi` CLI (pinned via `skylight_pi_version`), clones/pulls
`skylight_repo_url` (default `git@github.com:thespragg/Skylight.git`, branch
`skylight_repo_version`, default `main`) into `/opt/skylight/src` over the SSH keypair the
devbox role already registered with GitHub, runs `npm ci && npm run build` when the checkout
changes, and runs the built server as root (matching devbox's own single-root-user model —
the agent needs the same filesystem/toolchain access an interactive root session there
already has). `SKYLIGHT_CWD` defaults to a scratchpad directory
(`skylight_scratchpad_dir`, default `/root/skylight-scratchpad`) for chats that aren't tied
to a project folder; point it at a real checkout instead once you know what you want the
agent working against by default — Skylight only supports one `cwd` per running process, no
per-session folder switching yet. Like goaly, the app has no auth of its own, so ufw only
admits Caddy (`skylight_allowed_hosts` in `inventory/host_vars/devbox/vars.yml`).

**Manual, one-time step (can't be Ansible-automated):** Skylight has no login flow of its
own yet — it just reads whatever's already at `~/.pi/agent` (i.e. `/root/.pi/agent` on
devbox). SSH into devbox as root and run `pi` interactively to log into a model provider
before Skylight will be usable:

```bash
ssh devbox
pi   # log into a model provider; Ctrl+C once done
```

## DeepSeek Harness (ai)

`ai` is an LXC on Titan (10.0.40.16, 2 cores/6GB/32GB) running the
[`smanx/deepseek-harness`](https://hub.docker.com/r/smanx/deepseek-harness) image —
DeepSeek's DSH coding-agent web UI — served at `https://ai.internal.thespragg.dev`
(Caddy + the pre-existing AdGuard rewrite; this hostname previously fronted Skylight,
above). It works on the code in `Media/code` — a dedicated ZFS dataset on Titan,
bind-mounted into the LXC at `/code` (the Immich/Seafile mp0 pattern) and into the
harness container at `/code` via the compose `working_dir`, since DSH uses its invoking
directory as the workspace root. The image is the `devtools` variant (git/python/build
tools preinstalled) with a .NET 10 SDK layered on top via a small Dockerfile overlay
(`roles/ai/templates/Dockerfile.j2`). Both base images are digest-pinned moving tags —
update = pull → take the new digest → bump `ai_dsh_digest`/`ai_dotnet_sdk_digest` in
`roles/ai/defaults/main.yml` → re-run the playbook; compose rebuilds the overlay onto
the new base.

Before the first run, create the ZFS dataset on Titan (not Ansible-managed — same
reasoning as Immich's `Media/immich-data`):

```bash
zfs create -o compression=zstd -o atime=off -o xattr=sa Media/code
```

Then provision it like any other Titan LXC:

```bash
cd terraform/titan && terraform apply
ansible-playbook playbooks/ai.yml
ansible-playbook playbooks/caddy.yml
```

The harness proxy enforces HTTP Basic Auth (`PROXY_USERNAME`/`PROXY_PASSWORD` from
`inventory/host_vars/ai/vault.yml` — both must be set or the proxy silently runs open;
that same credential is the browser login). ufw + `DOCKER-USER` restrict direct access
to Caddy only. `/code` gets sanoid snapshots on Titan but deliberately no restic job —
its contents live on GitHub by design; DSH session state lives in a separate docker
volume (`dsh-data`), not in `/code`. DSH itself expects DeepSeek API credentials on
first use — configure them in the web UI.

**Manual, one-time steps:**

```bash
cp inventory/host_vars/ai/vault.yml.example inventory/host_vars/ai/vault.yml
# edit inventory/host_vars/ai/vault.yml with real values, then:
ansible-vault encrypt inventory/host_vars/ai/vault.yml
```

## Goaly

`goaly` is a personal time-and-earnings tracker (Node/Express, from the `../goaly` repo)
in its own LXC on Titan (10.0.40.11, 1 core/1GB/8GB). It uses the shared Postgres LXC —
the `goaly` database/user are declared in `inventory/host_vars/postgres/vars.yml`, and the
same `vault_goaly_db_password` lives in both the postgres and goaly vaults. Provision it
like any other Titan LXC:

```bash
cd terraform/titan && terraform apply
ansible-playbook playbooks/goaly.yml
```

The playbook builds the release tarball locally from the checkout at `goaly_repo_dir`
(default `../goaly` next to this repo; needs Node 22 + pnpm on your machine) via Goaly's
`scripts/build-release.sh`, ships it to `/opt/goaly/releases/`, flips the `current`
symlink, and restarts the systemd unit — re-running it deploys the latest local commit.
Rollback is repointing the symlink at an older release and `systemctl restart goaly`.
The app has no auth, so ufw only admits Caddy: it's served at
`https://goaly.internal.thespragg.dev` (Caddy + AdGuard rewrite), not directly.

## Seafile

`seafile` is a self-hosted file sync/share server (Community Edition) in its own LXC on
Titan (10.0.40.14, 2 cores/2GB/16GB), for you and your wife. Its library data lives on a
dedicated ZFS dataset (`Media/seafile-data`, sanoid snapshots + weekly restic backup to B2),
bind-mounted into the container the same way Immich's is — see the `## Dev box`-adjacent
Immich notes in this repo's git history / `audits/` for the pattern this followed.

Before the first run, create the ZFS dataset on Titan (not Ansible-managed — same reasoning
as Immich's `Media/immich-data`):

```bash
zfs create -o compression=zstd -o atime=off -o xattr=sa Media/seafile-data
```

Then provision it like any other Titan LXC:

```bash
cd terraform/titan && terraform apply
ansible-playbook playbooks/seafile.yml
```

The role runs Docker CE with `seafileltd/seafile-mc` + MariaDB + Redis + memcached +
`notification-server` (docker-compose, pinned versions in `roles/seafile/defaults/main.yml`).
No full-text file-content search — that's a Seafile Pro-only feature (free for ≤3 users, but
a separate closed-source image/license), not available in CE regardless of what's deployed
alongside it. It's served at `https://files.internal.thespragg.dev` (Caddy + AdGuard
rewrite), ufw + `DOCKER-USER` restrict direct access to the LAN.

Backups (`roles/restic`, `inventory/host_vars/seafile/vars.yml`): weekly (Sun 03:30, matching
Immich's cadence), `mysqldump` of all three Seafile databases (`ccnet_db`/`seafile_db`/
`seahub_db`) plus the library data under `/data/seafile`, retention `weekly:8/monthly:12/
yearly:3`. A Grafana dead-man's-switch alert fires if no successful backup check-in arrives
within 1.5x that interval (`roles/monitoring`'s alerting templates, generalized to loop over
`monitoring_deadmansswitches` in `inventory/group_vars/all/vars.yaml` when this was added —
Immich's existing alert now goes through the same mechanism).

**Manual, one-time steps:**

```bash
cp inventory/host_vars/seafile/vault.yml.example inventory/host_vars/seafile/vault.yml
# edit inventory/host_vars/seafile/vault.yml with real values, then:
ansible-vault encrypt inventory/host_vars/seafile/vault.yml
```

After the first deploy, log into Seahub as the provisioned admin
(`seafile_admin_email`/`vault_seafile_admin_password`) and add your wife's account from the
admin panel — Seafile's docker env only provisions one admin account declaratively,
registration is otherwise closed.

## OPNsense web UI

`http://10.0.10.1` from the management VLAN, or `http://10.0.20.1` from LAN.

## Network layout

| Switch port | Mode | Native/PVID | Tagged VLANs |
|---|---|---:|---|
| WAN1 | Access | 901 | None |
| Apollo | Trunk | 999 | 10, 20, 30, 40, 50, 901, 902 |
| Access point | Trunk | 10 | 20, 30, 50 and optionally 40 |
| Future WAN2 | Access | 902 | None; leave disconnected |

VLAN 999 is an unused native VLAN. It must not have an address or DHCP server.
Apollo's management address is `10.0.10.2`; OPNsense MGMT is `10.0.10.1`.

## Vault

```bash
ansible-vault edit inventory/host_vars/<host>/vault.yml
```

`inventory/host_vars/ci/vault.yml` doesn't exist yet — copy
`inventory/host_vars/ci/vault.yml.example`, fill in `vault_github_repo_pat` and
`vault_ghcr_pat`, and encrypt it before `playbooks/ci.yml` can run:

```bash
cp inventory/host_vars/ci/vault.yml.example inventory/host_vars/ci/vault.yml
# edit inventory/host_vars/ci/vault.yml with real values
ansible-vault encrypt inventory/host_vars/ci/vault.yml
```

## UniFi Network automation

After the first UniFi Network onboarding, create an API key under **Settings >
Control Plane > Integrations**. Copy `inventory/host_vars/unifi/vault.yml.example`
to `vault.yml`, replace its values, and encrypt it with `ansible-vault encrypt`.

The `unifi_network` role creates the VLAN-only networks in UniFi and reconciles
one WPA2 PPSK SSID named `thespragg`. Its Devices, IoT, and Guest passwords map
clients to VLANs 20, 30, and 50 respectively. PPSK does not support WPA3 or the
6 GHz band. OPNsense provides routing, DHCP, and isolation; Guest can reach
AdGuard and the internet but is blocked from other private networks.
