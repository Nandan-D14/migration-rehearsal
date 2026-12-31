"""Replay both local PR branches without publishing or changing the checkout."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def run(*args, cwd=ROOT):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def replay(branch, expected, evidence):
    with TemporaryDirectory() as tmp:
        def git(*args):
            return run("git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
                       "-c", "commit.gpgsign=false", *args, cwd=tmp)

        base = run("git", "rev-parse", "refs/heads/main")
        head = run("git", "rev-parse", f"refs/heads/{branch}")
        git("init", "-q")
        git("fetch", "-q", "--no-tags", str(ROOT), "main", branch)
        tree = git("merge-tree", "--write-tree", base, head)
        merge = git("commit-tree", tree, "-p", base, "-p", head, "-m", "Local test merge")
        git("checkout", "-q", "--detach", merge)
        workflow = json.loads(run("chainctl", "checks", "explain", ".", "--output=json", cwd=tmp))
        [job] = workflow["jobs"].values()
        [step] = job["steps"]
        env = {"PATH": os.environ["PATH"], "HOME": tmp, **job.get("variables", {}),
               "CHAINGUARD_BASE_REVISION": base}
        result = subprocess.run(step["cmd"], env=env, cwd=tmp, capture_output=True,
                                text=True, timeout=90)
        print(branch, result.stdout.strip(), f"exit={result.returncode}", sep="\n")
        if result.returncode != expected or evidence not in result.stdout:
            raise RuntimeError(result.stderr or "unexpected demo result")


if __name__ == "__main__":
    replay("demo/drop-email", 1, "table=accounts column=email rows_affected=2/2")
    replay("demo/add-note", 0, "PASS 1 revision(s) rehearsed")
