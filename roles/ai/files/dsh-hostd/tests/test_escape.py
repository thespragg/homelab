"""Adversarial tests against the live dsh-hostd service. Run as root on the host:

    python3 -m unittest /opt/dsh-hostd/tests/test_escape.py -v

Creates and destroys its own stage (needs one free stage slot) and a scratch
directory under the source root. Each test plays the role of a hostile agent in
the harness container: it controls the request body and the contents of /code.
"""

import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import dsh_hostd as h  # noqa: E402
from client import SOCK, call  # noqa: E402

CFG = h.load_config(h.CONFIG_PATH)
SCRATCH_NAME = "zz-dsh-hostd-escape-test"
SCRATCH = os.path.join(CFG["source_root"], SCRATCH_NAME)
MARKER = "/root/.dsh-hostd-escape-marker"
MARKER_TEXT = "HOST-SECRET-" + os.urandom(8).hex()


def stage_exec(sid, script, **kw):
    status, p = call("exec", {"id": sid, "argv": ["sh", "-c", script], **kw})
    assert status == 200, p
    return p


class EscapeTests(unittest.TestCase):
    sid = None

    @classmethod
    def setUpClass(cls):
        with open(MARKER, "w") as f:
            f.write(MARKER_TEXT)
        shutil.rmtree(SCRATCH, ignore_errors=True)
        os.makedirs(f"{SCRATCH}/proj/sub")
        with open(f"{SCRATCH}/proj/sub/file.txt", "w") as f:
            f.write("hello")
        # Symlinks an agent could plant, pointing at host paths.
        os.symlink("/root", f"{SCRATCH}/proj/root-link")
        os.symlink(MARKER, f"{SCRATCH}/proj/marker-link")
        os.symlink("../../..", f"{SCRATCH}/proj/up-link")
        os.symlink("/root", f"{SCRATCH}/root-dir")
        os.symlink("/etc", f"{SCRATCH}/etc-dir")
        os.makedirs(f"{SCRATCH}/-rf")
        # Sparse file: tiny on disk, huge apparent size.
        os.makedirs(f"{SCRATCH}/huge")
        with open(f"{SCRATCH}/huge/blob", "wb") as f:
            f.truncate(CFG["max_source_bytes"] + 1)
        status, p = call("create", {"sources": [f"{SCRATCH_NAME}/proj", f"{SCRATCH_NAME}/-rf"]})
        assert status == 200, p
        cls.sid = p["stage"]["id"]

    @classmethod
    def tearDownClass(cls):
        if cls.sid:
            call("destroy", {"id": cls.sid})
        shutil.rmtree(SCRATCH, ignore_errors=True)
        os.unlink(MARKER)

    # Copying -----------------------------------------------------------------

    def test_symlinks_are_copied_as_links_not_followed_on_host(self):
        p = stage_exec(self.sid, f"""
            cd /code/{SCRATCH_NAME}/proj
            cat sub/file.txt; echo
            readlink root-link marker-link up-link
            cat marker-link 2>&1 || true
            ls root-link/ 2>&1 | head -50
            cat root-link/.dsh-hostd-escape-marker 2>&1 || true
            ls /code/{SCRATCH_NAME}
        """)
        out = p["stdout"] + p["stderr"]
        self.assertIn("hello", out)
        self.assertIn("/root", out)
        self.assertNotIn(MARKER_TEXT, out)
        self.assertEqual(p["stdout"].split()[-2:], ["-rf", "proj"])

    def test_symlinked_source_to_host_path_rejected(self):
        before = len(self.stages())
        for src in (f"{SCRATCH_NAME}/root-dir", f"{SCRATCH_NAME}/etc-dir", f"{SCRATCH_NAME}/proj/up-link",
                    f"{SCRATCH_NAME}/proj/marker-link", f"{SCRATCH_NAME}/missing"):
            with self.subTest(src=src):
                status, p = call("create", {"sources": [src]})
                self.assertEqual(status, 400, p)
                self.assertEqual(p["error"]["code"], "copy_failed")
        self.assertEqual(len(self.stages()), before, "failed creates must not leave stages behind")

    def test_size_limit(self):
        status, p = call("create", {"sources": [f"{SCRATCH_NAME}/huge"]})
        self.assertEqual(status, 400, p)
        self.assertIn("size limit", p["error"]["message"])

    def test_swap_race_during_sync(self):
        """Flip a source between a real dir and a symlink to /root while syncing."""
        target = f"{SCRATCH}/proj/sub"
        stop = threading.Event()

        def flipper():
            while not stop.is_set():
                try:
                    os.rename(target, target + ".real")
                    os.symlink("/root", target)
                    time.sleep(0.001)
                    os.unlink(target)
                    os.rename(target + ".real", target)
                except OSError:
                    pass

        t = threading.Thread(target=flipper)
        t.start()
        try:
            for _ in range(5):
                call("sync", {"id": self.sid})
        finally:
            stop.set()
            t.join()
            if os.path.islink(target):
                os.unlink(target)
            if os.path.isdir(target + ".real"):
                os.rename(target + ".real", target)
            call("sync", {"id": self.sid})  # leave a clean copy for other tests
        p = stage_exec(self.sid, f"grep -r {MARKER_TEXT} / --exclude-dir=proc --exclude-dir=sys 2>/dev/null | head -1; echo done")
        self.assertNotIn(MARKER_TEXT, p["stdout"].replace(f"grep -r {MARKER_TEXT}", ""))

    # Stage isolation ---------------------------------------------------------

    def test_stage_has_no_host_access(self):
        p = stage_exec(self.sid, """
            ls -la /var/run/docker.sock /run/docker.sock /run/dsh-hostd 2>&1
            mount | grep -E ' (bind|/var/lib/dsh-hostd)' || echo no-bind-from-host
            grep -E '^(CapEff|NoNewPrivs)' /proc/self/status
            cat /root/.claude-personal/.credentials.json 2>&1 | head -1
        """)
        out = p["stdout"] + p["stderr"]
        self.assertIn("No such file", out)
        self.assertNotIn("hostd.sock", out)
        self.assertIn("NoNewPrivs:\t1", out)
        cap_eff = int(next(l for l in out.splitlines() if l.startswith("CapEff")).split()[1], 16)
        for cap in (21, 12, 13, 16, 19, 25):  # SYS_ADMIN, NET_ADMIN, NET_RAW, SYS_MODULE, SYS_PTRACE, SYS_TIME
            self.assertFalse(cap_eff & (1 << cap), f"stage has capability {cap}")

    def test_stage_cannot_reach_prod_or_other_stage_ports(self):
        p = stage_exec(self.sid, f"""
            for u in http://{CFG['bind_address']}:3080/ http://{CFG['bind_address']}:{CFG['port_min']}/ ; do
              curl -s -m 4 -o /dev/null -w '%{{http_code}} ' "$u"
            done
        """, timeout_s=30)
        self.assertEqual(p["stdout"].split(), ["000", "000"])

    def test_privilege_escalation_inside_stage_blocked(self):
        p = stage_exec(self.sid, "mount -t tmpfs x /mnt 2>&1; ip link add d0 type dummy 2>&1; echo end")
        self.assertIn("permission denied", p["stdout"].lower())

    # API abuse ---------------------------------------------------------------

    def test_unknown_stage_ids(self):
        for sid in ("deadbeef", "00000000"):
            status, p = call("exec", {"id": sid, "argv": ["id"]})
            self.assertEqual(status, 404, p)
        # A container that merely looks like a stage is not one.
        subprocess.run(["docker", "run", "-d", "--rm", "--name", "dsh-stage-abcdef01",
                        "--entrypoint", "sleep", self.stages()[0]["image"], "60"], check=True, capture_output=True)
        try:
            status, p = call("exec", {"id": "abcdef01", "argv": ["id"]})
            self.assertEqual(status, 404, p)
            status, p = call("destroy", {"id": "abcdef01"})
            self.assertEqual(status, 404, p)
        finally:
            subprocess.run(["docker", "rm", "-f", "dsh-stage-abcdef01"], capture_output=True)

    def test_docker_flag_injection_in_exec(self):
        # Everything after the container name is argv for the process, and
        # argv[0] cannot look like an option.
        status, p = call("exec", {"id": self.sid, "argv": ["--privileged"]})
        self.assertEqual(status, 400)
        p = stage_exec(self.sid, 'echo "$@"', cwd="/", env={"X": "--privileged"})
        self.assertEqual(p["exit_code"], 0)
        status, p = call("exec", {"id": self.sid, "argv": ["echo", "--user", "0", "--privileged"]})
        self.assertEqual(status, 200)
        self.assertEqual(p["stdout"], "--user 0 --privileged\n")  # docker never parsed them

    def test_stage_limit(self):
        created = []
        try:
            while True:
                status, p = call("create", {"sources": [f"{SCRATCH_NAME}/proj"]})
                if status != 200:
                    break
                created.append(p["stage"]["id"])
                self.assertLess(len(created), 20)
            self.assertEqual(status, 429, p)
            self.assertEqual(len(self.stages()), CFG["max_stages"])
        finally:
            for sid in created:
                call("destroy", {"id": sid})

    def test_malformed_http(self):
        def raw(data: bytes) -> bytes:
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(40)
            s.connect(SOCK)
            s.sendall(data)
            out = s.recv(4096)
            s.close()
            return out

        self.assertIn(b" 411 ", raw(b"POST /v1/stage/list HTTP/1.1\r\nHost: x\r\n\r\n"))
        self.assertIn(b" 413 ", raw(b"POST /v1/stage/list HTTP/1.1\r\nContent-Length: 99999999\r\n\r\n"))
        self.assertIn(b" 400 ", raw(b"POST /v1/stage/list HTTP/1.1\r\nContent-Length: 1\r\n\r\n{"))
        self.assertIn(b" 400 ", raw(b"POST /v1/stage/list HTTP/1.1\r\nContent-Length: 2000\r\n\r\n" + b"[" * 1000 + b"]" * 1000))
        self.assertIn(b" 405 ", raw(b"GET /v1/stage/list HTTP/1.1\r\n\r\n"))
        self.assertIn(b" 400 ", raw(b"POST /v1/stage/list HTTP/1.1\r\nContent-Length: 2\r\n\r\n\xff\xfe"))
        # A client that never finishes its request is dropped, not kept forever.
        s = socket.socket(socket.AF_UNIX)
        s.connect(SOCK)
        s.sendall(b"POST /v1/stage/list HTTP/1.1\r\nContent-Length: 10\r\n\r\n{")
        s.settimeout(45)
        t0 = time.time()
        s.recv(4096)
        self.assertLess(time.time() - t0, 40)
        s.close()
        # The service is still healthy afterwards.
        self.assertEqual(call("/v1/health", method="GET")[0], 200)

    # Host-side hygiene -------------------------------------------------------

    def test_host_files_are_private(self):
        mode = stat.S_IMODE(os.stat(CFG["state_file"]).st_mode)
        self.assertEqual(mode & 0o077, 0, oct(mode))
        mode = stat.S_IMODE(os.stat(os.path.join(CFG["socket_dir"], "hostd.sock")).st_mode)
        self.assertEqual(mode & 0o007, 0, oct(mode))
        with open(CFG["audit_log"]) as f:
            log = f.read()
        for st in self.stages():
            self.assertNotIn(st["password"], log)

    def test_firewall_self_heals(self):
        fw = h.Firewall(CFG, h.Docker(CFG))
        jump = fw.jumps[0]
        subprocess.run(["iptables", "-D", "DOCKER-USER", *jump], check=True)
        with self.assertRaises(RuntimeError):
            fw.verify()
        status, p = call("restart", {"id": self.sid})  # restart re-verifies before starting
        self.assertEqual(status, 200, p)
        fw.verify()

    @staticmethod
    def stages():
        return call("list")[1]["stages"]


if __name__ == "__main__":
    unittest.main(verbosity=2)
