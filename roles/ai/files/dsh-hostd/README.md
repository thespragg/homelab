# dsh-hostd

A small host service that lets agents in the dsh harness container create and
use **stages**: disposable copies of the harness. This is the harness
container's only way to affect the host, and it can do nothing else.

The source lives in the homelab repo (`roles/ai/files/dsh-hostd`), which
deploys it to `/opt/dsh-hostd`. The host runs only that deployed copy. The
harness container can write to `/code`, so the host must never run anything
straight from a checkout there. Changes reach the host only through a reviewed
Ansible deploy.

## Trust model

Everything the harness container can reach is treated as hostile: the agent is
root in there and controls `/code`.

| Risk | Mitigation |
|---|---|
| Agent passes Docker flags, mounts, images or names | The API has a fixed set of verbs. Unknown fields are rejected. The only inputs are stage IDs, source paths, and an exec's argv, cwd, env, stdin and timeout. |
| Symlink or TOCTOU tricks in `/code` | The host never resolves a path the caller supplied. A throwaway container with `/code` mounted read-only (no network, few capabilities, read-only root filesystem) copies the sources into a Docker volume, so symlinks resolve inside that container. Git is never run on the host. |
| Stage escapes | A stage gets no host bind mounts, no Docker socket and no broker socket. It runs with `cap-drop ALL` plus a few basic capabilities and `no-new-privileges`, and has limits on memory (1.5 GB), CPU (1) and process count (1024). |
| Stage web UI exposed to the LAN | Ports 3081–3089 are published on `bind_address` only. The `DSH-HOSTD` chain, jumped to from `DOCKER-USER`, allows only `allowed_sources` plus the prod harness container's IP. The rules are re-checked every minute and before any stage starts or restarts. If they can't be verified, stages are refused and running ones are stopped. |
| Stage talks to prod | The existing prod `DOCKER-USER` rule already drops traffic to port 3080 except from Caddy, and Docker keeps bridge networks apart. Each stage has its own random web password, not prod's. |
| Prod secrets in stages | Stages get prod's settings, profile, `.env` and API-key references. They don't get sessions or stored credential records, which include prod's browser-session signing secret. |
| Resource exhaustion | At most 2 stages. A 4 GiB copy limit, a check for 5 GiB free disk, a 15-minute copy timeout, and exec timeouts enforced inside the stage. Exec output is capped at 256 KiB (the start and end are kept). Limits on concurrent execs and connections, and a 30 s timeout for reading requests. |
| Forgotten stages | Deleted after 2 hours idle or 8 hours total. Leftover containers, volumes and networks with our labels are removed. |
| Broker compromise | systemd hardening: `ProtectSystem=strict` (so `/code` is read-only to the service), `ProtectHome` (no `/root`), `NoNewPrivileges`, and capabilities limited to `NET_ADMIN`/`NET_RAW`. It only needs the Docker socket and netfilter. |
| Tampering or hiding | An audit log at `/var/log/dsh-hostd/audit.log` records every request (never stdin, env values or passwords). The container can't reach it. |

### Remaining exposure (accepted)

- A stage has open internet access, and can reach other LAN hosts and the
  host's `sshd`, just like prod.
- A stage holds prod's API keys, as prod does.
- Anything that can use the socket (the whole prod harness container) can use
  every verb. The broker can't tell the harness process apart from an agent's
  shell, and doesn't need to.

## API

HTTP/1.1 JSON over `/var/lib/dsh-hostd/sock/hostd.sock`. The harness sees it
at `/run/dsh-hostd/hostd.sock`, mounted read-only. Every call is `POST
/v1/stage/<verb>`:

| Verb | Body | Returns |
|---|---|---|
| `create` | `{sources: ["dsh-plugins", ...]}` | `stage` |
| `list` | `{}` | `stages` |
| `get` | `{id}` | `stage` |
| `sync` | `{id}` | `stage` (copies the sources again) |
| `restart` | `{id}` | `stage` |
| `exec` | `{id, argv, cwd?, env?, stdin?, timeout_s?}` | `exit_code, timed_out, stdout, stderr, …` |
| `logs` | `{id, tail?}` | `output, truncated` |
| `destroy` | `{id}` | — |

`GET /v1/health` is a liveness check. A stage looks like this:
`{id, status, running, sources, url, username, password, image, created_at,
expires_at, workdir}`.

## Operating it

```sh
systemctl status dsh-hostd
journalctl -u dsh-hostd -f
tail -f /var/log/dsh-hostd/audit.log

dsh-hostd list                                   # from the state file
dsh-hostd destroy <id>
dsh-hostd firewall                               # apply and show the rules
docker exec -it dsh-stage-<id> bash              # look inside a stage yourself

# Kill switch: stop the service, then delete everything it created.
systemctl stop dsh-hostd && dsh-hostd reap-all
```

Ansible renders `/etc/dsh-hostd/config.json` from the `ai_hostd_*` vars and
`ai_allowed_hosts` (see `roles/ai/defaults/main.yml`); local edits are
overwritten. `DEFAULT_CONFIG` in `dsh_hostd.py` lists every key. To reach a
stage from your own machine, add its IP to `ai_allowed_hosts`.

The ai role's ufw `after.rules` block also declares the `DSH-HOSTD` chain and
its `DOCKER-USER` jumps. It allows only `ai_allowed_hosts` and drops everything
else, so after a `ufw reload` stage ports are closed even before the service
re-applies its rules (which adds the prod harness IP, within a minute).

## Tests

```sh
python3 -m unittest /opt/dsh-hostd/tests/test_unit.py     # no Docker needed
cd /opt/dsh-hostd/tests && python3 -m unittest test_escape.py -v   # live service; needs a free stage slot
```

`test_escape.py` plays a hostile agent. It tries:
- symlinks to host paths, and flipping a source between a directory and a
  symlink while a sync runs
- oversized sparse files
- fake and unknown stage IDs
- Docker flags smuggled into exec
- going over the stage limit
- malformed and slow HTTP requests
- privilege escalation inside a stage
- reaching prod from a stage
- deleting a firewall jump rule, to check it comes back

## Files

- `/opt/dsh-hostd/`: the code and tests
- `/etc/dsh-hostd/config.json`: config
- `/etc/systemd/system/dsh-hostd.service`: the unit file
- `/usr/local/sbin/dsh-hostd`: CLI wrapper
- `/var/lib/dsh-hostd/`: state (mode 0700) and the socket directory
- `/var/log/dsh-hostd/audit.log`: audit log
