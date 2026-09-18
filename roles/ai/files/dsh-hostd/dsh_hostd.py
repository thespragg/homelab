#!/usr/bin/env python3
"""dsh-hostd: a deliberately narrow host broker for dsh harness stages.

The dsh harness runs in a Docker container that has no Docker socket. This
service is the only way anything in that container can affect the host, and it
exposes exactly one capability: ephemeral "stage" copies of the harness.

Trust model
-----------
Everything reachable from the harness container is treated as fully
attacker-controlled (the agent is root in there and can read and write /code).
Consequently:

* The API is a fixed set of verbs with strict schemas; unknown fields are
  rejected. Callers never supply Docker flags, mounts, image names, container
  names, ports or networks.
* The host never resolves a caller-supplied path. Source copies happen inside a
  throwaway container that sees /code read-only, so symlinks resolve inside
  that container, never on the host. Git is never run on the host.
* Stages get no host bind mounts, no Docker socket and no broker socket, drop
  most capabilities, and have memory/CPU/pid caps and a hard lifetime.
* Published stage ports are guarded by our own DOCKER-USER chain. If that
  chain cannot be verified, stages are not started and running ones are
  stopped (fail closed).
* This file and its config live outside /code, which the container can write.

Standard library only; Python 3.11+.
"""

from __future__ import annotations

import argparse
import copy
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from typing import Any

CONFIG_PATH = os.environ.get("DSH_HOSTD_CONFIG", "/etc/dsh-hostd/config.json")

DEFAULT_CONFIG: dict[str, Any] = {
    "socket_dir": "/var/lib/dsh-hostd/sock",
    "state_file": "/var/lib/dsh-hostd/state.json",
    "audit_log": "/var/log/dsh-hostd/audit.log",
    "docker_bin": "/usr/bin/docker",
    "iptables_bin": "/usr/sbin/iptables",
    "iptables_restore_bin": "/usr/sbin/iptables-restore",
    # The production harness container: stages clone its image id and seed
    # their dsh config from the volume it mounts at prod_data_mount.
    "prod_container": "ai_harness",
    "prod_data_mount": "/root/.dsh",
    # Host directory copied (read-only, inside a throwaway container) into
    # stages. Mounted at the same path in the stage.
    "source_root": "/code",
    # Stage web UIs are published on bind_address:port_min..port_max.
    "bind_address": "10.0.40.16",
    "port_min": 3081,
    "port_max": 3089,
    # Sources allowed to reach published stage ports, besides the production
    # harness container's own IPs (allow_prod_container).
    "allowed_sources": ["10.0.40.4"],
    "allow_prod_container": True,
    "firewall_chain": "DSH-HOSTD",
    "max_stages": 2,
    "idle_ttl_s": 7200,
    "max_ttl_s": 28800,
    "stage_memory": "1536m",
    "stage_cpus": "1",
    "stage_pids": 1024,
    "max_sources": 4,
    "max_source_bytes": 4 * 1024**3,
    "min_free_bytes": 5 * 1024**3,
    "docker_root": "/var/lib/docker",
    "copy_timeout_s": 900,
    "exec_default_timeout_s": 300,
    "exec_max_timeout_s": 1800,
    "exec_output_max_bytes": 256 * 1024,
    "exec_per_stage": 4,
    "exec_global": 8,
    "max_connections": 32,
    "reap_interval_s": 60,
}

LABEL_MANAGED = "dsh-hostd.managed"
LABEL_STAGE = "dsh-hostd.stage"
LABEL_COPY = "dsh-hostd.copy"
STAGE_ID_RE = re.compile(r"\A[0-9a-f]{8}\Z")
# One path segment of a source: no separators, not "." or "..", printable.
SEGMENT_RE = re.compile(r"\A[A-Za-z0-9._+@-]{1,100}\Z")
ENV_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
MAX_BODY_BYTES = 2 * 1024 * 1024
STAGE_CAPS_ADD = ["CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "SETGID", "SETUID", "NET_BIND_SERVICE"]
COPY_CAPS_ADD = ["CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID"]
STAGE_INTERNAL_DSH_PORT = 3079

log = logging.getLogger("dsh-hostd")


class ApiError(Exception):
    """A client-visible failure with a stable code."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def load_config(path: str) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    try:
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
    except FileNotFoundError:
        user = {}
    unknown = set(user) - set(DEFAULT_CONFIG)
    if unknown:
        raise SystemExit(f"unknown config keys in {path}: {sorted(unknown)}")
    cfg.update(user)
    for src in cfg["allowed_sources"]:
        ipaddress.ip_network(src, strict=False)
    ipaddress.ip_address(cfg["bind_address"])
    if not (1024 < cfg["port_min"] <= cfg["port_max"] < 65536):
        raise SystemExit("invalid port range")
    if cfg["port_min"] <= STAGE_INTERNAL_DSH_PORT <= cfg["port_max"]:
        raise SystemExit("port range must not include the stage's internal dsh port")
    return cfg


# ── Request validation ──────────────────────────────────────────────────


def check_fields(body: Any, required: dict[str, type | tuple], optional: dict[str, type | tuple]) -> dict[str, Any]:
    """Reject non-objects, unknown keys, missing keys and wrong types."""
    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "request body must be a JSON object")
    unknown = set(body) - set(required) - set(optional)
    if unknown:
        raise ApiError(400, "unknown_field", f"unknown field(s): {', '.join(sorted(unknown))}")
    for key, typ in {**required, **optional}.items():
        if key not in body:
            if key in required:
                raise ApiError(400, "missing_field", f"missing field: {key}")
            continue
        value = body[key]
        # bool is an int subclass; never accept it where an int is expected.
        if isinstance(value, bool) and typ is int:
            raise ApiError(400, "bad_type", f"{key} must be an integer")
        if not isinstance(value, typ):
            raise ApiError(400, "bad_type", f"{key} has the wrong type")
    return body


def no_nul(value: str, what: str, max_len: int) -> str:
    if "\x00" in value:
        raise ApiError(400, "bad_value", f"{what} must not contain NUL")
    if len(value.encode("utf-8", "surrogatepass")) > max_len:
        raise ApiError(400, "too_large", f"{what} exceeds {max_len} bytes")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ApiError(400, "bad_value", f"{what} must be valid UTF-8") from None
    return value


def validate_stage_id(value: Any) -> str:
    if not isinstance(value, str) or not STAGE_ID_RE.match(value):
        raise ApiError(400, "bad_id", "id must be 8 lowercase hex characters")
    return value


def validate_sources(value: Any, max_sources: int) -> list[str]:
    """Relative paths under the source root, as plain segment lists.

    This is purely lexical: the host never touches these paths. Resolution
    (including symlinks) happens inside the copy container.
    """
    if not isinstance(value, list) or not value:
        raise ApiError(400, "bad_sources", "sources must be a non-empty list")
    if len(value) > max_sources:
        raise ApiError(400, "bad_sources", f"at most {max_sources} sources")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ApiError(400, "bad_sources", "each source must be a string")
        if item.startswith("/"):
            raise ApiError(400, "bad_sources", f"sources must be relative to the source root, not absolute: {item!r}")
        item = item.rstrip("/")
        segments = item.split("/")
        if not item or len(item) > 300 or len(segments) > 8:
            raise ApiError(400, "bad_sources", f"invalid source: {item!r}")
        for seg in segments:
            if seg in (".", "..") or not SEGMENT_RE.match(seg):
                raise ApiError(400, "bad_sources", f"invalid source: {item!r}")
        out.append("/".join(segments))
    for a in out:
        for b in out:
            if a != b and (b + "/").startswith(a + "/"):
                raise ApiError(400, "bad_sources", f"overlapping sources: {a!r} contains {b!r}")
    if len(set(out)) != len(out):
        raise ApiError(400, "bad_sources", "duplicate sources")
    return out


def validate_exec(body: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    check_fields(
        body,
        {"id": str, "argv": list},
        {"cwd": str, "env": dict, "stdin": str, "timeout_s": int},
    )
    argv = body["argv"]
    if not 1 <= len(argv) <= 256:
        raise ApiError(400, "bad_argv", "argv must have 1..256 items")
    total = 0
    for arg in argv:
        if not isinstance(arg, str):
            raise ApiError(400, "bad_argv", "argv items must be strings")
        no_nul(arg, "argv item", 64 * 1024)
        total += len(arg)
    if total > 256 * 1024:
        raise ApiError(400, "too_large", "argv too large")
    if not argv[0] or argv[0].startswith("-"):
        raise ApiError(400, "bad_argv", "argv[0] must be a program name, not an option")
    cwd = body.get("cwd")
    if cwd is not None:
        no_nul(cwd, "cwd", 1024)
        if not cwd.startswith("/"):
            raise ApiError(400, "bad_cwd", "cwd must be an absolute path")
    env = body.get("env") or {}
    if len(env) > 64:
        raise ApiError(400, "bad_env", "at most 64 env vars")
    for k, v in env.items():
        if not ENV_NAME_RE.match(k) or not isinstance(v, str):
            raise ApiError(400, "bad_env", f"invalid env var: {k!r}")
        no_nul(v, f"env {k}", 16 * 1024)
    stdin = body.get("stdin")
    if stdin is not None:
        try:
            if len(stdin.encode("utf-8")) > 1024 * 1024:
                raise ApiError(400, "too_large", "stdin exceeds 1 MiB")
        except UnicodeEncodeError:
            raise ApiError(400, "bad_value", "stdin must be valid UTF-8") from None
    timeout = body.get("timeout_s", cfg["exec_default_timeout_s"])
    if not 1 <= timeout <= cfg["exec_max_timeout_s"]:
        raise ApiError(400, "bad_timeout", f"timeout_s must be 1..{cfg['exec_max_timeout_s']}")
    return {
        "id": validate_stage_id(body["id"]),
        "argv": list(argv),
        "cwd": cwd,
        "env": dict(env),
        "stdin": stdin,
        "timeout_s": timeout,
    }


# ── Process helpers ─────────────────────────────────────────────────────


class CappedBuffer:
    """Keeps the first and last part of a stream, dropping the middle."""

    def __init__(self, limit: int) -> None:
        self.head_limit = limit // 4
        self.tail_limit = limit - self.head_limit
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.head_limit - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk
            if len(self.tail) > self.tail_limit:
                del self.tail[: len(self.tail) - self.tail_limit]

    @property
    def truncated(self) -> bool:
        return self.total > len(self.head) + len(self.tail)

    def text(self) -> str:
        if not self.truncated:
            return (self.head + self.tail).decode("utf-8", "replace")
        dropped = self.total - len(self.head) - len(self.tail)
        return (
            self.head.decode("utf-8", "replace")
            + f"\n…[{dropped} bytes omitted]…\n"
            + self.tail.decode("utf-8", "replace")
        )


def run_capped(
    argv: list[str],
    *,
    timeout: float,
    limit: int,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int | None, CappedBuffer, CappedBuffer]:
    """Run argv (no shell) with bounded memory; returns (code|None on timeout, out, err)."""
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        close_fds=True,
    )
    out, err = CappedBuffer(limit), CappedBuffer(limit)

    def pump(stream: Any, buf: CappedBuffer) -> None:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            buf.add(chunk)

    threads = [
        threading.Thread(target=pump, args=(proc.stdout, out), daemon=True),
        threading.Thread(target=pump, args=(proc.stderr, err), daemon=True),
    ]
    for t in threads:
        t.start()
    if stdin is not None:
        try:
            proc.stdin.write(stdin)  # type: ignore[union-attr]
            proc.stdin.close()  # type: ignore[union-attr]
        except BrokenPipeError:
            pass
    try:
        code: int | None = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        code = None
    for t in threads:
        t.join(timeout=5)
    for stream in (proc.stdout, proc.stderr):
        stream.close()  # type: ignore[union-attr]
    return code, out, err


class Docker:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.bin = cfg["docker_bin"]
        self.env = {
            "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME": "/var/lib/dsh-hostd",
            "DOCKER_CONFIG": "/var/lib/dsh-hostd/docker-config",
        }

    def run(
        self,
        args: list[str],
        *,
        timeout: float = 60,
        check: bool = True,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(self.env, **(extra_env or {}))
        try:
            proc = subprocess.run(
                [self.bin, *args], capture_output=True, text=True, timeout=timeout, env=env
            )
        except subprocess.TimeoutExpired:
            raise ApiError(504, "docker_timeout", f"docker {args[0]} timed out") from None
        if check and proc.returncode != 0:
            log.warning("docker %s failed: %s", args[0], proc.stderr.strip()[:500])
            raise ApiError(500, "docker_failed", f"docker {args[0]} failed: {proc.stderr.strip()[:300]}")
        return proc

    def inspect(self, kind: str, name: str) -> dict[str, Any] | None:
        proc = self.run([kind, "inspect", "--", name], check=False)
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout)
        return data[0] if data else None

    def names_with_label(self, kind: str, label: str) -> list[tuple[str, str]]:
        """(name, label value) of every object of kind carrying label."""
        fmt = {
            "container": "{{.Names}}\t{{.Label \"%s\"}}" % label,
            "volume": "{{.Name}}\t{{.Label \"%s\"}}" % label,
            "network": "{{.Name}}\t{{.Label \"%s\"}}" % label,
        }[kind]
        args = {
            "container": ["ps", "-a"],
            "volume": ["volume", "ls"],
            "network": ["network", "ls"],
        }[kind]
        proc = self.run([*args, "--filter", f"label={label}", "--format", fmt])
        rows = []
        for line in proc.stdout.splitlines():
            name, _, value = line.partition("\t")
            if name:
                rows.append((name, value))
        return rows


# ── Firewall ────────────────────────────────────────────────────────────


class Firewall:
    """Owns one iptables chain guarding the published stage port range."""

    def __init__(self, cfg: dict[str, Any], docker: Docker) -> None:
        self.cfg = cfg
        self.docker = docker
        self.chain = cfg["firewall_chain"]
        ports = f"{cfg['port_min']}:{cfg['port_max']}"
        # DOCKER-USER sees packets after DNAT, so match both the original
        # (published) destination port and the translated one. Stages listen
        # on the same port inside and out, so both are the same range.
        self.jumps = [
            ["-p", "tcp", "-m", "conntrack", "--ctdir", "ORIGINAL", "--ctorigdstport", ports, "-j", self.chain],
            ["-p", "tcp", "--dport", ports, "-m", "conntrack", "--ctdir", "ORIGINAL", "-j", self.chain],
        ]

    def _ipt(self, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [self.cfg["iptables_bin"], "-w", "10", *args],
            capture_output=True, text=True, timeout=30, env=self.docker.env,
        )
        if check and proc.returncode != 0:
            raise RuntimeError(f"iptables {' '.join(args)}: {proc.stderr.strip()}")
        return proc

    def allowed(self) -> list[str]:
        nets = [str(ipaddress.ip_network(s, strict=False)) for s in self.cfg["allowed_sources"]]
        if self.cfg["allow_prod_container"]:
            info = self.docker.inspect("container", self.cfg["prod_container"])
            if info:
                for net in (info.get("NetworkSettings", {}).get("Networks") or {}).values():
                    ip = net.get("IPAddress")
                    if ip:
                        nets.append(f"{ipaddress.ip_address(ip)}/32")
        return sorted(set(nets))

    def desired_rules(self) -> list[str]:
        rules = [f"-A {self.chain} -s {net} -j RETURN" for net in self.allowed()]
        rules.append(f"-A {self.chain} -j DROP")
        return rules

    def current_rules(self) -> list[str] | None:
        proc = self._ipt(["-S", self.chain], check=False)
        if proc.returncode != 0:
            return None
        return [line for line in proc.stdout.splitlines() if line.startswith("-A ")]

    def ensure(self) -> None:
        desired = self.desired_rules()
        if self.current_rules() != desired:
            # Atomic replacement: with --noflush, declaring the chain flushes
            # only that chain inside the same commit, so there is never a
            # moment where it is empty.
            payload = "*filter\n" + f":{self.chain} - [0:0]\n" + "\n".join(desired) + "\nCOMMIT\n"
            proc = subprocess.run(
                [self.cfg["iptables_restore_bin"], "-w", "10", "--noflush"],
                input=payload, capture_output=True, text=True, timeout=30, env=self.docker.env,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"iptables-restore: {proc.stderr.strip()}")
            log.info("firewall chain %s set: %s", self.chain, desired)
        for jump in self.jumps:
            if self._ipt(["-C", "DOCKER-USER", *jump], check=False).returncode != 0:
                self._ipt(["-I", "DOCKER-USER", "1", *jump])
                log.info("firewall jump inserted: %s", " ".join(jump))
        self.verify()

    def verify(self) -> None:
        rules = self.current_rules()
        if not rules or rules[-1] != f"-A {self.chain} -j DROP" or rules != self.desired_rules():
            raise RuntimeError(f"firewall chain {self.chain} is not in the expected state")
        for jump in self.jumps:
            if self._ipt(["-C", "DOCKER-USER", *jump], check=False).returncode != 0:
                raise RuntimeError("firewall jump missing from DOCKER-USER")


# ── Stage management ────────────────────────────────────────────────────

COPY_SCRIPT = r"""
set -eu
max="$1"; mode="$2"; shift 2
total=0
for s in "$@"; do
  src="/src/$s"
  if [ ! -d "$src" ]; then echo "source is not a directory: $s" >&2; exit 3; fi
  real="$(realpath -e -- "$src")"
  case "$real" in
    /src/*) ;;
    *) echo "source resolves outside the source root: $s" >&2; exit 3 ;;
  esac
  n="$(du -sxb -- "$real" | cut -f1)"
  total=$((total + n))
  if [ "$total" -gt "$max" ]; then
    echo "sources exceed the size limit of $max bytes" >&2; exit 4
  fi
done
for s in "$@"; do
  real="$(realpath -e -- "/src/$s")"
  dst="/dst/$s"
  rm -rf -- "$dst"
  mkdir -p -- "$(dirname -- "$dst")"
  case "$(realpath -e -- "$(dirname -- "$dst")")" in
    /dst|/dst/*) ;;
    *) echo "destination escapes the stage volume: $s" >&2; exit 5 ;;
  esac
  cp -a -- "$real" "$dst"
done
if [ "$mode" = full ]; then
  for f in settings.yaml .env profiles storages; do
    if [ -e "/dshsrc/$f" ]; then cp -a -- "/dshsrc/$f" /dshdst/; fi
  done
  rm -rf -- /dshdst/storages/session_projcache
  # Credentials: keep the API key references, drop stored records (they hold
  # prod's browser-session signing secret, which a stage must not have).
  if [ -e /dshsrc/.credentials.yaml ]; then
    NODE_PATH=/usr/local/lib/node_modules/@deepseek-ai/dsh/node_modules node -e '
      const fs = require("fs"); const YAML = require("yaml");
      const doc = YAML.parse(fs.readFileSync("/dshsrc/.credentials.yaml", "utf8")) || {};
      const out = { version: doc.version, refs: doc.refs || {} };
      fs.writeFileSync("/dshdst/.credentials.yaml", YAML.stringify(out), { mode: 0o600 });
    ' || echo "warning: could not copy credentials" >&2
  fi
fi
echo "copied $total bytes"
"""


class Stages:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.docker = Docker(cfg)
        self.firewall = Firewall(cfg, self.docker)
        self.lock = threading.RLock()  # guards self.state and the state file
        self.stage_locks: dict[str, threading.Lock] = {}
        self.exec_slots: dict[str, threading.BoundedSemaphore] = {}
        self.global_exec = threading.BoundedSemaphore(cfg["exec_global"])
        self.state: dict[str, dict[str, Any]] = self._load_state()

    # State file ------------------------------------------------------------

    def _load_state(self) -> dict[str, dict[str, Any]]:
        try:
            with open(self.cfg["state_file"], encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        return {k: v for k, v in data.get("stages", {}).items() if STAGE_ID_RE.match(k)}

    def _save_state(self) -> None:
        path = self.cfg["state_file"]
        tmp = f"{path}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"stages": self.state}, f, indent=2)
        os.replace(tmp, path)

    # Naming ----------------------------------------------------------------

    @staticmethod
    def names(sid: str) -> dict[str, str]:
        base = f"dsh-stage-{sid}"
        return {"container": base, "network": base, "code": f"{base}-code", "data": f"{base}-data"}

    def _stage_lock(self, sid: str) -> threading.Lock:
        with self.lock:
            return self.stage_locks.setdefault(sid, threading.Lock())

    def _get(self, sid: str, *, touch: bool = True) -> dict[str, Any]:
        with self.lock:
            st = self.state.get(sid)
            if st is None:
                raise ApiError(404, "not_found", f"no stage {sid}")
            if touch:
                st["last_used"] = time.time()
                self._save_state()
            return st

    def _require_ready(self, sid: str) -> dict[str, Any]:
        st = self._get(sid)
        if st["status"] != "ready":
            raise ApiError(409, "not_ready", f"stage {sid} is {st['status']}")
        info = self.docker.inspect("container", self.names(sid)["container"])
        if not info or info.get("Config", {}).get("Labels", {}).get(LABEL_STAGE) != sid:
            raise ApiError(409, "missing", f"stage {sid} container is missing")
        return st

    def view(self, st: dict[str, Any]) -> dict[str, Any]:
        sid = st["id"]
        info = self.docker.inspect("container", self.names(sid)["container"])
        running = bool(info and info.get("State", {}).get("Running"))
        expires = min(st["created"] + self.cfg["max_ttl_s"], st["last_used"] + self.cfg["idle_ttl_s"])
        return {
            "id": sid,
            "status": st["status"],
            "running": running,
            "sources": st["sources"],
            "url": f"http://{self.cfg['bind_address']}:{st['port']}/",
            "username": st["username"],
            "password": st["password"],
            "image": st["image"],
            "created_at": int(st["created"]),
            "expires_at": int(expires),
            "workdir": self.cfg["source_root"],
        }

    # Verbs -----------------------------------------------------------------

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            stages = [dict(st) for st in self.state.values()]
        return [self.view(st) for st in sorted(stages, key=lambda s: s["created"])]

    def create(self, sources: list[str]) -> dict[str, Any]:
        cfg = self.cfg
        prod = self.docker.inspect("container", cfg["prod_container"])
        if not prod or not prod.get("State", {}).get("Running"):
            raise ApiError(503, "prod_unavailable", "production harness container is not running")
        image = prod["Image"]
        data_volume = None
        for m in prod.get("Mounts", []):
            if m.get("Destination") == cfg["prod_data_mount"] and m.get("Type") == "volume":
                data_volume = m["Name"]
        if not data_volume:
            raise ApiError(503, "prod_unavailable", "production dsh data volume not found")
        if shutil.disk_usage(cfg["docker_root"]).free < cfg["min_free_bytes"]:
            raise ApiError(507, "low_disk", "not enough free disk space for a stage")

        with self.lock:
            if len(self.state) >= cfg["max_stages"]:
                raise ApiError(429, "limit", f"at most {cfg['max_stages']} stages; destroy one first")
            used = {st["port"] for st in self.state.values()}
            free = [p for p in range(cfg["port_min"], cfg["port_max"] + 1) if p not in used]
            if not free:
                raise ApiError(429, "limit", "no free stage ports")
            sid = secrets.token_hex(4)
            while sid in self.state:
                sid = secrets.token_hex(4)
            now = time.time()
            st = {
                "id": sid,
                "status": "creating",
                "sources": sources,
                "port": free[0],
                "image": image,
                "username": "stage",
                "password": secrets.token_urlsafe(18),
                "created": now,
                "last_used": now,
            }
            self.state[sid] = st
            self._save_state()

        n = self.names(sid)
        labels = ["--label", f"{LABEL_MANAGED}=1", "--label", f"{LABEL_STAGE}={sid}"]
        try:
            with self._stage_lock(sid):
                self.docker.run(["volume", "create", *labels, n["code"]])
                self.docker.run(["volume", "create", *labels, n["data"]])
                self._copy(sid, image, sources, full=True, data_volume=data_volume)
                self.docker.run(["network", "create", "--driver", "bridge", *labels, n["network"]])
                try:
                    self.firewall.ensure()
                except Exception as exc:
                    log.error("firewall not verified, refusing to publish: %s", exc)
                    raise ApiError(503, "firewall", "stage firewall could not be verified") from None
                self._run_stage(sid, st, labels)
            with self.lock:
                st["status"] = "ready"
                st["last_used"] = time.time()
                self._save_state()
        except BaseException:
            self._teardown(sid)
            raise
        return self.view(st)

    def _run_stage(self, sid: str, st: dict[str, Any], labels: list[str]) -> None:
        cfg = self.cfg
        n = self.names(sid)
        port = st["port"]
        args = [
            "run", "--detach",
            "--name", n["container"],
            "--hostname", n["container"],
            *labels,
            "--network", n["network"],
            "--publish", f"{cfg['bind_address']}:{port}:{port}",
            "--cap-drop", "ALL",
            *[a for cap in STAGE_CAPS_ADD for a in ("--cap-add", cap)],
            "--security-opt", "no-new-privileges",
            "--memory", cfg["stage_memory"],
            "--memory-swap", cfg["stage_memory"],
            "--cpus", str(cfg["stage_cpus"]),
            "--pids-limit", str(cfg["stage_pids"]),
            "--restart", "no",
            "--log-driver", "json-file",
            "--log-opt", "max-size=10m",
            "--log-opt", "max-file=2",
            "--mount", f"type=volume,src={n['code']},dst={cfg['source_root']}",
            "--mount", f"type=volume,src={n['data']},dst={cfg['prod_data_mount']}",
            "--workdir", cfg["source_root"],
            # Values come from the environment, so they never appear in argv.
            "--env", "PROXY_PORT", "--env", "DSH_PORT",
            "--env", "PROXY_USERNAME", "--env", "PROXY_PASSWORD",
            "--env", "DSH_STAGE_ID",
            st["image"],
        ]
        self.docker.run(
            args,
            extra_env={
                "PROXY_PORT": str(port),
                "DSH_PORT": str(STAGE_INTERNAL_DSH_PORT),
                "PROXY_USERNAME": st["username"],
                "PROXY_PASSWORD": st["password"],
                "DSH_STAGE_ID": sid,
            },
        )

    def _copy(self, sid: str, image: str, sources: list[str], *, full: bool, data_volume: str | None = None) -> None:
        cfg = self.cfg
        n = self.names(sid)
        name = f"dsh-hostd-copy-{sid}-{secrets.token_hex(3)}"
        args = [
            "run", "--rm",
            "--name", name,
            "--label", f"{LABEL_MANAGED}=1", "--label", f"{LABEL_COPY}={sid}",
            "--network", "none",
            "--cap-drop", "ALL",
            *[a for cap in COPY_CAPS_ADD for a in ("--cap-add", cap)],
            "--security-opt", "no-new-privileges",
            "--read-only",
            "--memory", "512m",
            "--pids-limit", "256",
            "--mount", f"type=bind,src={cfg['source_root']},dst=/src,readonly",
            "--mount", f"type=volume,src={n['code']},dst=/dst",
        ]
        if full:
            args += [
                "--mount", f"type=volume,src={data_volume},dst=/dshsrc,readonly",
                "--mount", f"type=volume,src={n['data']},dst=/dshdst",
            ]
        args += [
            "--entrypoint", "/bin/sh",
            image,
            "-c", COPY_SCRIPT, "copy",
            str(cfg["max_source_bytes"]), "full" if full else "code",
            *sources,
        ]
        try:
            proc = self.docker.run(args, timeout=cfg["copy_timeout_s"], check=False)
        except ApiError:
            self.docker.run(["rm", "-f", name], check=False)
            raise ApiError(504, "copy_timeout", "copying sources timed out") from None
        if proc.returncode != 0:
            msg = proc.stderr.strip().splitlines()[-1:] or ["copy failed"]
            raise ApiError(400 if proc.returncode in (3, 4, 5) else 500, "copy_failed", msg[0][:300])

    def sync(self, sid: str) -> dict[str, Any]:
        with self._stage_lock(sid):
            st = self._require_ready(sid)
            self._copy(sid, st["image"], st["sources"], full=False)
        return self.view(self._get(sid))

    def restart(self, sid: str) -> dict[str, Any]:
        with self._stage_lock(sid):
            self._require_ready(sid)
            try:
                self.firewall.ensure()
            except Exception as exc:
                log.error("firewall not verified, refusing to restart: %s", exc)
                raise ApiError(503, "firewall", "stage firewall could not be verified") from None
            self.docker.run(["restart", "--time", "10", self.names(sid)["container"]], timeout=60)
        return self.view(self._get(sid))

    def logs(self, sid: str, tail: int) -> dict[str, Any]:
        self._require_ready(sid)
        code, out, err = run_capped(
            [self.docker.bin, "logs", "--tail", str(tail), self.names(sid)["container"]],
            timeout=30, limit=self.cfg["exec_output_max_bytes"], env=self.docker.env,
        )
        return {"output": out.text() + err.text(), "truncated": out.truncated or err.truncated}

    def exec(self, req: dict[str, Any]) -> dict[str, Any]:
        sid = req["id"]
        self._require_ready(sid)
        with self.lock:
            slot = self.exec_slots.setdefault(sid, threading.BoundedSemaphore(self.cfg["exec_per_stage"]))
        if not slot.acquire(blocking=False):
            raise ApiError(429, "busy", "too many concurrent execs in this stage")
        try:
            if not self.global_exec.acquire(blocking=False):
                raise ApiError(429, "busy", "too many concurrent execs")
            try:
                return self._exec(sid, req)
            finally:
                self.global_exec.release()
        finally:
            slot.release()

    def _exec(self, sid: str, req: dict[str, Any]) -> dict[str, Any]:
        args = [self.docker.bin, "exec"]
        if req["stdin"] is not None:
            args.append("--interactive")
        if req["cwd"]:
            args += ["--workdir", req["cwd"]]
        for k, v in req["env"].items():
            args += ["--env", f"{k}={v}"]
        t = req["timeout_s"]
        # The deadline is enforced inside the stage too: killing the docker
        # client alone would leave the process running.
        args += [self.names(sid)["container"], "timeout", "--kill-after=5", str(t), *req["argv"]]
        started = time.monotonic()
        code, out, err = run_capped(
            args,
            timeout=t + 30,
            limit=self.cfg["exec_output_max_bytes"],
            stdin=req["stdin"].encode("utf-8") if req["stdin"] is not None else None,
            env=self.docker.env,
        )
        with self.lock:
            if sid in self.state:
                self.state[sid]["last_used"] = time.time()
                self._save_state()
        return {
            "exit_code": code,
            "timed_out": code is None or (code in (124, 137) and time.monotonic() - started >= t),
            "stdout": out.text(),
            "stderr": err.text(),
            "stdout_truncated": out.truncated,
            "stderr_truncated": err.truncated,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }

    def destroy(self, sid: str) -> None:
        self._get(sid, touch=False)
        with self._stage_lock(sid):
            self._teardown(sid)

    def _teardown(self, sid: str) -> None:
        n = self.names(sid)
        for name, _ in self.docker.names_with_label("container", LABEL_COPY):
            if name.startswith(f"dsh-hostd-copy-{sid}-"):
                self.docker.run(["rm", "-f", name], check=False)
        self.docker.run(["rm", "-f", "--volumes", n["container"]], check=False, timeout=60)
        self.docker.run(["network", "rm", n["network"]], check=False)
        self.docker.run(["volume", "rm", "-f", n["code"], n["data"]], check=False)
        with self.lock:
            self.state.pop(sid, None)
            self.exec_slots.pop(sid, None)
            self._save_state()
        log.info("stage %s removed", sid)

    # Housekeeping ----------------------------------------------------------

    def startup_cleanup(self) -> None:
        with self.lock:
            stale = [sid for sid, st in self.state.items() if st["status"] != "ready"]
        for sid in stale:
            log.info("removing stage %s left in state %s", sid, self.state[sid]["status"])
            self._teardown(sid)
        for name, _ in self.docker.names_with_label("container", LABEL_COPY):
            self.docker.run(["rm", "-f", name], check=False)

    def reap(self) -> None:
        try:
            self.firewall.ensure()
        except Exception as exc:
            log.error("firewall not verified; stopping all stages: %s", exc)
            for name, _ in self.docker.names_with_label("container", LABEL_STAGE):
                self.docker.run(["stop", "--time", "5", name], check=False)
        now = time.time()
        with self.lock:
            snapshot = {sid: dict(st) for sid, st in self.state.items()}
        for sid, st in snapshot.items():
            if st["status"] != "ready":
                continue
            if self.docker.inspect("container", self.names(sid)["container"]) is None:
                log.info("stage %s container is gone; cleaning up", sid)
                self._teardown(sid)
                continue
            idle = now - st["last_used"] > self.cfg["idle_ttl_s"]
            old = now - st["created"] > self.cfg["max_ttl_s"]
            if idle or old:
                log.info("reaping stage %s (%s)", sid, "idle" if idle else "max age")
                lock = self._stage_lock(sid)
                if lock.acquire(blocking=False):
                    try:
                        self._teardown(sid)
                    finally:
                        lock.release()
        # Anything labelled as ours but unknown to the state file is an orphan.
        with self.lock:
            known = set(self.state)
        for kind in ("container", "network", "volume"):
            for name, sid in self.docker.names_with_label(kind, LABEL_STAGE):
                if sid not in known:
                    log.info("removing orphan %s %s", kind, name)
                    cmd = {"container": ["rm", "-f"], "network": ["network", "rm"], "volume": ["volume", "rm", "-f"]}[kind]
                    self.docker.run([*cmd, name], check=False)

    def reap_all(self) -> None:
        with self.lock:
            ids = list(self.state)
        for sid in ids:
            self._teardown(sid)
        for kind in ("container", "network", "volume"):
            for name, _ in self.docker.names_with_label(kind, LABEL_MANAGED):
                cmd = {"container": ["rm", "-f"], "network": ["network", "rm"], "volume": ["volume", "rm", "-f"]}[kind]
                self.docker.run([*cmd, name], check=False)


# ── HTTP over a Unix socket ─────────────────────────────────────────────


class Api:
    def __init__(self, stages: Stages, audit: logging.Logger) -> None:
        self.stages = stages
        self.audit = audit

    def handle(self, method: str, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        cfg = self.stages.cfg
        if method == "GET" and path == "/v1/health":
            return 200, {"ok": True}
        if method != "POST":
            raise ApiError(405, "method", "use POST")
        if path == "/v1/stage/list":
            check_fields(body, {}, {})
            return 200, {"ok": True, "stages": self.stages.list()}
        if path == "/v1/stage/create":
            check_fields(body, {"sources": list}, {})
            sources = validate_sources(body["sources"], cfg["max_sources"])
            return 200, {"ok": True, "stage": self.stages.create(sources)}
        if path == "/v1/stage/get":
            check_fields(body, {"id": str}, {})
            st = self.stages._get(validate_stage_id(body["id"]), touch=False)
            return 200, {"ok": True, "stage": self.stages.view(st)}
        if path == "/v1/stage/sync":
            check_fields(body, {"id": str}, {})
            return 200, {"ok": True, "stage": self.stages.sync(validate_stage_id(body["id"]))}
        if path == "/v1/stage/restart":
            check_fields(body, {"id": str}, {})
            return 200, {"ok": True, "stage": self.stages.restart(validate_stage_id(body["id"]))}
        if path == "/v1/stage/logs":
            check_fields(body, {"id": str}, {"tail": int})
            tail = body.get("tail", 200)
            if not 1 <= tail <= 5000:
                raise ApiError(400, "bad_value", "tail must be 1..5000")
            return 200, {"ok": True, **self.stages.logs(validate_stage_id(body["id"]), tail)}
        if path == "/v1/stage/exec":
            req = validate_exec(body, cfg)
            return 200, {"ok": True, **self.stages.exec(req)}
        if path == "/v1/stage/destroy":
            check_fields(body, {"id": str}, {})
            self.stages.destroy(validate_stage_id(body["id"]))
            return 200, {"ok": True}
        raise ApiError(404, "no_route", "unknown endpoint")


def audit_summary(path: str, body: Any) -> dict[str, Any]:
    """What goes in the audit log: never stdin, env values or passwords."""
    if not isinstance(body, dict):
        return {}
    out: dict[str, Any] = {}
    for key in ("id", "sources", "tail", "cwd", "timeout_s"):
        if key in body:
            out[key] = body[key]
    if isinstance(body.get("argv"), list):
        out["argv"] = [str(a)[:200] for a in body["argv"][:20]]
    if isinstance(body.get("env"), dict):
        out["env_keys"] = sorted(str(k) for k in body["env"])[:64]
    if "stdin" in body:
        out["stdin_bytes"] = len(str(body["stdin"]))
    return out


class Handler(BaseHTTPRequestHandler):
    server: "Server"
    protocol_version = "HTTP/1.1"
    timeout = 30  # applies while reading the request

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def _dispatch(self, method: str) -> None:
        if not self.server.conn_slots.acquire(blocking=False):
            self._send(503, {"ok": False, "error": {"code": "busy", "message": "too many connections"}})
            return
        started = time.monotonic()
        body: Any = None
        status = 500
        code = "internal"
        try:
            try:
                if method == "POST":
                    length = self.headers.get("Content-Length")
                    if length is None or not length.isdigit():
                        raise ApiError(411, "length_required", "Content-Length required")
                    if int(length) > MAX_BODY_BYTES:
                        raise ApiError(413, "too_large", "request body too large")
                    raw = self.rfile.read(int(length))
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except (ValueError, RecursionError):
                        raise ApiError(400, "bad_json", "request body is not valid JSON") from None
                # Execs can legitimately run long; lift the read timeout now
                # that the request is fully read.
                self.connection.settimeout(None)
                status, payload = self.server.api.handle(method, self.path, body)
                code = "ok"
            except ApiError as exc:
                status, code = exc.status, exc.code
                payload = {"ok": False, "error": {"code": exc.code, "message": exc.message}}
            except Exception:
                log.exception("unhandled error on %s", self.path)
                payload = {"ok": False, "error": {"code": "internal", "message": "internal error"}}
            try:
                self._send(status, payload)
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            self.server.conn_slots.release()
            self.server.api.audit.info(json.dumps({
                "t": round(time.time(), 3),
                "method": method,
                "path": self.path[:100],
                "req": audit_summary(self.path, body),
                "status": status,
                "code": code,
                "ms": int((time.monotonic() - started) * 1000),
            }))

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def address_string(self) -> str:
        return "unix"


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str, api: Api, max_connections: int) -> None:
        self.api = api
        self.conn_slots = threading.BoundedSemaphore(max_connections)
        super().__init__(path, Handler)


def setup_logging(cfg: dict[str, Any]) -> logging.Logger:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    audit = logging.getLogger("dsh-hostd.audit")
    audit.propagate = False
    os.makedirs(os.path.dirname(cfg["audit_log"]), mode=0o700, exist_ok=True)
    fh = logging.FileHandler(cfg["audit_log"])
    fh.setFormatter(logging.Formatter("%(message)s"))
    audit.addHandler(fh)
    audit.setLevel(logging.INFO)
    return audit


def serve(cfg: dict[str, Any]) -> None:
    audit = setup_logging(cfg)
    for d in (os.path.dirname(cfg["state_file"]), "/var/lib/dsh-hostd/docker-config"):
        os.makedirs(d, mode=0o700, exist_ok=True)
    sock_dir = cfg["socket_dir"]
    os.makedirs(sock_dir, mode=0o755, exist_ok=True)
    sock_path = os.path.join(sock_dir, "hostd.sock")
    # Only ever remove a stale socket; refuse to touch anything else.
    try:
        st = os.lstat(sock_path)
        if not (st.st_mode & 0o170000 == 0o140000):
            raise SystemExit(f"{sock_path} exists and is not a socket; refusing to start")
        os.unlink(sock_path)
    except FileNotFoundError:
        pass

    stages = Stages(cfg)
    stages.startup_cleanup()
    try:
        stages.firewall.ensure()
    except Exception as exc:
        log.error("firewall setup failed (stages will be refused until fixed): %s", exc)

    old_umask = os.umask(0o117)
    try:
        server = Server(sock_path, Api(stages, audit), cfg["max_connections"])
    finally:
        os.umask(old_umask)
    os.chmod(sock_path, 0o660)

    def reaper() -> None:
        while True:
            time.sleep(cfg["reap_interval_s"])
            try:
                stages.reap()
            except Exception:
                log.exception("reaper failed")

    threading.Thread(target=reaper, daemon=True, name="reaper").start()
    log.info("dsh-hostd listening on %s", sock_path)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="dsh-hostd: host broker for dsh stages")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the broker")
    sub.add_parser("list", help="list stages (from the state file)")
    d = sub.add_parser("destroy", help="destroy one stage")
    d.add_argument("id")
    sub.add_parser("reap-all", help="destroy every stage and every object this service created")
    sub.add_parser("firewall", help="apply and verify the firewall rules")
    args = parser.parse_args()
    cfg = load_config(CONFIG_PATH)

    if args.cmd == "serve":
        serve(cfg)
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    stages = Stages(cfg)
    if args.cmd == "list":
        print(json.dumps(stages.list(), indent=2))
    elif args.cmd == "destroy":
        stages._teardown(validate_stage_id(args.id))
    elif args.cmd == "reap-all":
        stages.reap_all()
    elif args.cmd == "firewall":
        stages.firewall.ensure()
        print("\n".join(stages.firewall.current_rules() or []))


if __name__ == "__main__":
    main()
