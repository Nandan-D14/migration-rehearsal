"""Own a fresh Unix-socket-only PostgreSQL cluster for exactly one probe."""

import os
import pwd
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

SERVICE = Path("/tmp/migration-rehearsal-service")
ROLE = "rehearsal"


def server_args(root):
    return [
        "postgres", "-D", str(root / "data"), "-h", "", "-k", str(root),
        "-p", "5432", "-c", "unix_socket_permissions=0700",
    ]


def verify_server(root):
    # Refuse a stale directory, another process or a different server command.
    pid = int((root / "data/postmaster.pid").read_text().splitlines()[0])
    args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:-1]
    if args != list(map(os.fsencode, server_args(root))):
        raise RuntimeError("cannot verify isolated rehearsal server")


@contextmanager
def cluster(service=False):
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="rehearsal-") as tmp:
        root = SERVICE if service else Path(tmp)
        if service:
            root.mkdir(mode=0o700)  # Never reuse an existing directory.
        try:
            env = {"PATH": os.environ["PATH"], "LC_ALL": "C", "HOME": str(root)}
            subprocess.run(
                ["initdb", "-D", root / "data", "-U", ROLE, "--auth-local=trust",
                 "--auth-host=reject", "--no-sync", "--encoding=UTF8", "--locale=C"],
                env=env, check=True, stdout=subprocess.DEVNULL,
            )
            with subprocess.Popen(server_args(root), env=env) as server:
                try:
                    deadline = time.monotonic() + 30
                    pidfile = root / "data/postmaster.pid"
                    while server.poll() is None:
                        if pidfile.exists() and pidfile.read_text().rstrip().endswith("ready"):
                            verify_server(root)
                            yield root, server
                            return
                        if time.monotonic() >= deadline:
                            raise TimeoutError("PostgreSQL startup timed out")
                        time.sleep(0.1)
                    raise RuntimeError(f"PostgreSQL exited during startup ({server.returncode})")
                finally:
                    if server.poll() is None:
                        server.send_signal(signal.SIGINT)
                        server.wait(timeout=10)
        finally:
            if service:
                import shutil

                shutil.rmtree(root)


def stop(*_):
    raise SystemExit(0)


if __name__ == "__main__":
    if os.getuid() == 0:
        account = pwd.getpwnam("nobody")
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
    signal.signal(signal.SIGTERM, stop)
    with cluster(service=True) as (_, process):
        print("::service-ready::", flush=True)
        raise SystemExit(process.wait() or 1)
