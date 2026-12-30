"""Phase 1 only. Exercise the known accounts fixture and one new revision."""

import os
import re
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from cluster import ROLE, SERVICE, cluster, verify_server

BASE_FILES = ("alembic.ini", "migrations/env.py", "migrations/versions/001_accounts.py")
VERSION_DIR = "migrations/versions/"


def git(*args):
    return subprocess.check_output(["git", *args])


def candidate():
    base = os.getenv("CHAINGUARD_BASE_REVISION", "")
    if not re.fullmatch("[0-9a-f]{40}", base):
        raise ValueError("missing or invalid CHAINGUARD_BASE_REVISION")
    git("merge-base", "--is-ancestor", base, "HEAD")
    print(f"base={base} head={git('rev-parse', 'HEAD').decode().strip()}", flush=True)
    changes = git("diff", "--no-renames", "--name-status", "-z", base, "HEAD",
                  "--", "alembic.ini", "migrations")
    if not changes:
        return None
    parts = changes.decode().rstrip("\0").split("\0")
    if (len(parts) != 2 or parts[0] != "A"
            or not re.fullmatch(VERSION_DIR + r"[\w.-]+\.py", parts[1])):
        raise ValueError("Phase 1 requires one added revision and unchanged demo history")
    return base, parts[1]


def rehearse(root, base, filename):
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    verify_server(root)
    url = sa.URL.create("postgresql+psycopg", username=ROLE, database="postgres",
                        query={"host": str(root), "port": "5432"})
    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    with TemporaryDirectory() as tmp, engine.begin() as db:
        print(f"PostgreSQL {db.scalar(sa.text('SHOW server_version'))}", flush=True)
        if db.scalar(sa.text("SHOW data_directory")) != str(root / "data"):
            raise RuntimeError("unexpected PostgreSQL cluster")
        work = Path(tmp)
        (work / VERSION_DIR).mkdir(parents=True)
        for path in BASE_FILES:
            (work / path).write_bytes(git("show", f"{base}:{path}"))
        cfg = Config(str(work / "alembic.ini"))
        cfg.attributes["connection"] = db
        command.upgrade(cfg, "001")
        db.execute(sa.text("INSERT INTO accounts (id, email) VALUES "
                           "(1, 'one@example.invalid'), (2, 'two@example.invalid')"))

        def snapshot():
            return dict(db.execute(sa.text("SELECT id, to_jsonb(a)->>'email' "
                                           "FROM accounts a")).tuples().all())

        before = snapshot()
        if len(before) != 2 or not all(before.values()):
            raise RuntimeError("base fixture did not seed two email values")
        (work / filename).write_bytes(git("show", f"HEAD:{filename}"))
        scripts = ScriptDirectory.from_config(cfg)
        rev = scripts.get_revision(scripts.get_current_head())
        if rev.down_revision != "001" or Path(rev.path) != work / filename:
            raise ValueError("expected one direct child of 001")
        print(f"base_revision=001 seeded={len(before)} revision={rev.revision} file={filename}",
              flush=True)
        command.upgrade(cfg, rev.revision)
        after = snapshot()
        lost = sum(after.get(key) != value for key, value in before.items())
        if lost:
            print(f"FAIL upgrade accounts.email rows_affected={lost}/{len(before)}. "
                  "Preserve the column or backfill its values before removal.", flush=True)
        command.downgrade(cfg, "001")
        restored = snapshot()
        mismatch = sum(restored.get(key) != value for key, value in before.items())
        print(f"downgrade accounts.email unrestored={mismatch}/{len(before)}", flush=True)
        if restored != before:
            print("FAIL downgrade did not restore the original accounts and email values")
        return int(bool(lost) or restored != before)


def main(mode):
    if mode not in ("service", "package"):
        raise ValueError("expected service or package")
    for name in list(os.environ):
        if name.startswith("PG") or name == "DATABASE_URL":
            del os.environ[name]
    change = candidate()
    if change is None:
        print("PASS no demo migration changes")
        return 0
    context = cluster() if mode == "package" else nullcontext((SERVICE, None))
    with context as (root, _):
        result = rehearse(root, *change)
    if not result:
        print("PASS two demo emails survived upgrade and downgrade")
    return result


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except Exception as exc:
        print(f"ERROR rehearsal incomplete: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
