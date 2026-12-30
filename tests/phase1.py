"""Replay the resolved commands on Linux, without a hosted Checks VM."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def run(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


def merge_fixture(work):
    source = Path(run("git", "rev-parse", "--show-toplevel"))
    base = run("git", "rev-parse", "main")
    demo = run("git", "rev-parse", "demo/drop-email")

    def git(*args):
        return run("git", "-c", "user.name=Local test", "-c", "user.email=test@example.invalid",
                   *args, cwd=work)

    git("init", "-q")
    git("fetch", "-q", "--no-tags", str(source), "main", "demo/drop-email")
    tree = git("merge-tree", "--write-tree", base, demo)
    merge = git("commit-tree", tree, "-p", base, "-p", demo, "-m", "Local test merge")
    git("checkout", "-q", "--detach", merge)
    if git("for-each-ref"):
        raise RuntimeError("expected detached checkout without branches or tags")
    return base, merge


def test(work, name, job, base, expected, *messages):
    env = {"PATH": os.environ["PATH"], "HOME": str(work), **job.get("variables", {})}
    if base:
        env["CHAINGUARD_BASE_REVISION"] = base
    service = None
    try:
        services = job["environment"].get("services", [])
        if services:
            [spec] = services
            service = subprocess.Popen(spec["cmd"], cwd=work / spec["workdir"], env=env,
                                       text=True, stdout=subprocess.PIPE)
            if service.stdout.readline().strip() != "::service-ready::":
                raise RuntimeError("missing service readiness marker")
            print("::service-ready::")
        [step] = job["steps"]
        result = subprocess.run(step["cmd"], cwd=work, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        print(result.stdout.rstrip())
        print(f"{name} exit={result.returncode}", flush=True)
        if result.returncode != expected or any(m not in result.stdout for m in messages):
            raise RuntimeError(f"{name} expected exit={expected} and {messages}")
        if service and service.poll() is not None:
            raise RuntimeError("service died while running the probe")
    finally:
        if service:
            service.terminate()
            service.wait(timeout=15)


if __name__ == "__main__":
    if not os.getuid():
        raise SystemExit("Run this local fixture as a non-root user")
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        base, merge = merge_fixture(work)
        jobs = json.loads(run("chainctl", "checks", "explain", ".", "--output=json",
                              cwd=work))["jobs"]
        for mode in ("package", "service"):
            job = jobs[f"{mode}/migration-rehearsal"]
            test(work, mode, job, base, 1, f"base={base} head={merge}",
                 "FAIL upgrade accounts.email rows_affected=2/2", "unrestored=2/2")
        package = jobs["package/migration-rehearsal"]
        test(work, "no changes", package, merge, 0, "PASS no demo migration changes")
        test(work, "missing base", package, None, 2, "invalid CHAINGUARD_BASE_REVISION")
        test(work, "unknown base", package, "0" * 40, 2, "ERROR rehearsal incomplete")
