"""Minimal client for tests and manual use: python3 client.py <verb> '<json>'."""

import http.client
import json
import socket
import sys

SOCK = "/var/lib/dsh-hostd/sock/hostd.sock"


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float = 3600) -> None:
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def call(verb: str, body=None, *, raw: bytes | None = None, method: str = "POST", sock: str = SOCK):
    conn = UnixConnection(sock)
    data = raw if raw is not None else json.dumps(body if body is not None else {}).encode()
    path = verb if verb.startswith("/") else f"/v1/stage/{verb}"
    conn.request(method, path, body=data if method == "POST" else None,
                 headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    payload = json.loads(resp.read())
    conn.close()
    return resp.status, payload


if __name__ == "__main__":
    status, payload = call(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else {})
    print(status, json.dumps(payload, indent=2))
