"""Migration Rehearsal entry point. No application imports, URLs or credentials."""

import os
import sys

from cluster import ROLE, cluster, verify_server
from history import discover


def connect(root, role):
    import sqlalchemy as sa

    verify_server(root)
    url = sa.URL.create("postgresql+psycopg", username=role, database="postgres",
                        query={"host": str(root), "port": "5432"})
    return sa.create_engine(url, poolclass=sa.pool.NullPool)


def rehearse(root, old, new, allowed):
    from operations import apply
    from seed import seed
    from snapshot import capture, compare

    with connect(root, ROLE).begin() as admin:
        if admin.exec_driver_sql("SHOW data_directory").scalar_one() != str(root / "data"):
            raise RuntimeError("unexpected PostgreSQL data directory")
        print(f"PostgreSQL {admin.exec_driver_sql('SHOW server_version').scalar_one()}")
        admin.exec_driver_sql("CREATE ROLE sample_runner LOGIN")
        admin.exec_driver_sql("GRANT CREATE ON SCHEMA public TO sample_runner")
        admin.exec_driver_sql("REVOKE TEMP ON DATABASE postgres FROM PUBLIC")
        admin.exec_driver_sql("ALTER ROLE sample_runner SET statement_timeout='15s'")
    with connect(root, "sample_runner").connect() as db:
        with db.begin():
            for rev in old:
                apply(db, rev, "upgrade")
            capture(db)
            seeded = seed(db)
            if old and not seeded:
                raise ValueError("base has no supported tables to seed")
        stack, used, errors = [], set(), 0
        for rev in new:
            print(f"upgrade file={rev.path} revision={rev.name}", flush=True)
            with db.begin():
                before = capture(db)
                stack.append((rev, before))
                apply(db, rev, "upgrade", before[0])
                after = capture(db)
                errors += compare(before, after, rev, "upgrade", allowed, used)
        for rev, before in reversed(stack):
            print(f"downgrade file={rev.path} revision={rev.name}", flush=True)
            with db.begin():
                apply(db, rev, "downgrade")
                errors += compare(before, capture(db), rev, "downgrade", allowed, used)
        if allowed.keys() - used:
            raise ValueError(f"unused allow entries: {sorted(allowed.keys() - used)}")
        if errors:
            print(f"FAIL {errors} finding(s)")
            return 1
        print(f"PASS {len(new)} revision(s) rehearsed, {len(used)} documented exception(s)")
        return 0


def main():
    for name in list(os.environ):
        if name.startswith("PG") or name == "DATABASE_URL":
            del os.environ[name]
    changes = discover()
    if changes is None:
        print("PASS no migration changes")
        return 0
    with cluster() as (root, _):
        return rehearse(root, *changes)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"ERROR rehearsal incomplete: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
