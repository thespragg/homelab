"""Unit tests for dsh-hostd request handling. No Docker needed.

    python3 -m unittest discover -s /opt/dsh-hostd/tests -p 'test_unit.py'
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import dsh_hostd as h  # noqa: E402

CFG = h.load_config("/nonexistent")


class FakeStages:
    """Records calls; the API layer must only ever pass validated values."""

    cfg = CFG

    def __init__(self):
        self.calls = []

    def list(self):
        self.calls.append(("list",))
        return []

    def create(self, sources):
        self.calls.append(("create", sources))
        return {"id": "00000000"}

    def _get(self, sid, touch=True):
        self.calls.append(("get", sid))
        return {"id": sid}

    def view(self, st):
        return st

    def sync(self, sid):
        self.calls.append(("sync", sid))
        return {}

    def restart(self, sid):
        self.calls.append(("restart", sid))
        return {}

    def logs(self, sid, tail):
        self.calls.append(("logs", sid, tail))
        return {"output": "", "truncated": False}

    def exec(self, req):
        self.calls.append(("exec", req))
        return {"exit_code": 0}

    def destroy(self, sid):
        self.calls.append(("destroy", sid))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.stages = FakeStages()
        self.api = h.Api(self.stages, audit=None)

    def err(self, path, body, code):
        with self.assertRaises(h.ApiError) as cm:
            self.api.handle("POST", path, body)
        self.assertEqual(cm.exception.code, code, cm.exception.message)
        self.assertEqual(self.stages.calls, [], "nothing may run for a rejected request")

    def test_unknown_route_and_method(self):
        self.err("/v1/stage/../../x", {}, "no_route")
        self.err("/v1/docker/run", {}, "no_route")
        with self.assertRaises(h.ApiError) as cm:
            self.api.handle("DELETE", "/v1/stage/destroy", {})
        self.assertEqual(cm.exception.code, "method")

    def test_unknown_fields_rejected_everywhere(self):
        self.err("/v1/stage/list", {"all": True}, "unknown_field")
        self.err("/v1/stage/create", {"sources": ["a"], "image": "alpine"}, "unknown_field")
        self.err("/v1/stage/create", {"sources": ["a"], "mounts": ["/:/host"]}, "unknown_field")
        self.err("/v1/stage/exec", {"id": "0123abcd", "argv": ["sh"], "privileged": True}, "unknown_field")
        self.err("/v1/stage/exec", {"id": "0123abcd", "argv": ["sh"], "user": "0"}, "unknown_field")
        self.err("/v1/stage/destroy", {"id": "0123abcd", "force": True}, "unknown_field")

    def test_body_must_be_object(self):
        for body in (None, [], "x", 1):
            self.err("/v1/stage/list", body, "bad_request")

    def test_stage_ids(self):
        for bad in ("ai_harness", "0123ABCD", "0123abc", "0123abcd\n", "../../x", "0123abcd0", 12345678, None):
            path = "/v1/stage/destroy"
            with self.subTest(bad=bad):
                self.stages.calls.clear()
                with self.assertRaises(h.ApiError):
                    self.api.handle("POST", path, {"id": bad})
                self.assertEqual(self.stages.calls, [])
        self.api.handle("POST", "/v1/stage/destroy", {"id": "0123abcd"})
        self.assertEqual(self.stages.calls, [("destroy", "0123abcd")])

    def test_sources(self):
        bad = [
            [], [""], ["/"], [".."], ["../etc"], ["a/../../etc"], ["a/./b"],
            ["."], ["a//b"], ["a\nb"], ["a b"], ["$(id)"], ["a;b"], ["a\x00b"], ["~root"],
            ["/etc"], ["/dsh-plugins/"], [" a"], [1], ["a", "a"], ["a", "a/b"], ["x"] * 5, ["a/" * 9 + "b"], ["a" * 101],
        ]
        for value in bad:
            with self.subTest(value=value):
                self.err("/v1/stage/create", {"sources": value}, "bad_sources")
        self.err("/v1/stage/create", {"sources": "dsh-plugins"}, "bad_type")
        ok = self.api.handle("POST", "/v1/stage/create", {"sources": ["dsh-plugins/", "deepseek-harness", "a/.b/c-d_e@1+2"]})
        self.assertEqual(ok[0], 200)
        self.assertEqual(self.stages.calls, [("create", ["dsh-plugins", "deepseek-harness", "a/.b/c-d_e@1+2"])])

    def test_leading_dash_source_is_harmless(self):
        # "-x" is a valid directory name; it is always passed after "--" and
        # prefixed with "/src/" inside the copy script, so it cannot be an option.
        self.api.handle("POST", "/v1/stage/create", {"sources": ["-x"]})
        self.assertIn('"/src/$s"', h.COPY_SCRIPT)

    def test_exec_validation(self):
        base = {"id": "0123abcd", "argv": ["echo", "hi"]}
        cases = [
            ({**base, "argv": []}, "bad_argv"),
            ({**base, "argv": "echo hi"}, "bad_type"),
            ({**base, "argv": [1]}, "bad_argv"),
            ({**base, "argv": ["--privileged", "sh"]}, "bad_argv"),
            ({**base, "argv": ["-u", "0"]}, "bad_argv"),
            ({**base, "argv": [""]}, "bad_argv"),
            ({**base, "argv": ["a\x00b"]}, "bad_value"),
            ({**base, "argv": ["x"] * 257}, "bad_argv"),
            ({**base, "argv": ["x" * 70000]}, "too_large"),
            ({**base, "cwd": "relative"}, "bad_cwd"),
            ({**base, "cwd": "/a\x00"}, "bad_value"),
            ({**base, "env": {"A B": "x"}}, "bad_env"),
            ({**base, "env": {"A\n": "x"}}, "bad_env"),
            ({**base, "env": {"A": 1}}, "bad_env"),
            ({**base, "env": {"A": "\x00"}}, "bad_value"),
            ({**base, "timeout_s": 0}, "bad_timeout"),
            ({**base, "timeout_s": 999999}, "bad_timeout"),
            ({**base, "timeout_s": True}, "bad_type"),
            ({**base, "timeout_s": 1.5}, "bad_type"),
            ({**base, "stdin": "x" * (1024 * 1024 + 1)}, "too_large"),
            ({**base, "stdin": "\ud800"}, "bad_value"),
            ({**base, "id": "nope"}, "bad_id"),
        ]
        for body, code in cases:
            with self.subTest(code=code, body=str(body)[:80]):
                self.err("/v1/stage/exec", body, code)
        self.api.handle("POST", "/v1/stage/exec", {**base, "env": {"FOO": "a=b"}, "cwd": "/code", "timeout_s": 5})
        (_, req), = self.stages.calls
        self.assertEqual(req["argv"], ["echo", "hi"])
        self.assertEqual(req["env"], {"FOO": "a=b"})

    def test_logs_tail_bounds(self):
        self.err("/v1/stage/logs", {"id": "0123abcd", "tail": 0}, "bad_value")
        self.err("/v1/stage/logs", {"id": "0123abcd", "tail": 5001}, "bad_value")
        self.api.handle("POST", "/v1/stage/logs", {"id": "0123abcd"})
        self.assertEqual(self.stages.calls, [("logs", "0123abcd", 200)])


class CappedBufferTests(unittest.TestCase):
    def test_keeps_head_and_tail(self):
        buf = h.CappedBuffer(100)
        for i in range(100):
            buf.add(f"{i:04d}\n".encode())
        self.assertTrue(buf.truncated)
        text = buf.text()
        self.assertTrue(text.startswith("0000\n"))
        self.assertTrue(text.endswith("0099\n"))
        self.assertIn("bytes omitted", text)
        self.assertLessEqual(len(buf.head) + len(buf.tail), 100)

    def test_small_output_untouched(self):
        buf = h.CappedBuffer(100)
        buf.add(b"hello")
        self.assertFalse(buf.truncated)
        self.assertEqual(buf.text(), "hello")

    def test_run_capped_bounds_memory_and_time(self):
        code, out, _ = h.run_capped(["/bin/sh", "-c", "yes | head -c 50000000"], timeout=30, limit=4096)
        self.assertEqual(code, 0)
        self.assertEqual(out.total, 50_000_000)
        self.assertLessEqual(len(out.head) + len(out.tail), 4096)
        code, _, _ = h.run_capped(["/bin/sleep", "10"], timeout=0.5, limit=10)
        self.assertIsNone(code)


class AuditTests(unittest.TestCase):
    def test_no_secrets_in_audit(self):
        summary = h.audit_summary("/v1/stage/exec", {
            "id": "0123abcd", "argv": ["x"], "env": {"TOKEN": "s3cret"}, "stdin": "s3cret",
        })
        self.assertNotIn("s3cret", repr(summary))
        self.assertEqual(summary["env_keys"], ["TOKEN"])


class ConfigTests(unittest.TestCase):
    def test_port_range_must_exclude_internal_port(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"port_min": 3070, "port_max": 3089}, f)
        try:
            with self.assertRaises(SystemExit):
                h.load_config(f.name)
        finally:
            os.unlink(f.name)

    def test_unknown_config_keys_rejected(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"extra_mounts": ["/:/host"]}, f)
        try:
            with self.assertRaises(SystemExit):
                h.load_config(f.name)
        finally:
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()
