"""Black-box integration tests. Only local Git and disposable PostgreSQL."""

import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ".chainguard/ci/services/rehearsal/probe.py"
ADD = 'op.add_column("accounts", sa.Column("note", sa.Text()))'
UNDO = 'op.drop_column("accounts", "note")'
DROP = 'op.drop_column("accounts", "email")'
RESTORE = 'op.add_column("accounts", sa.Column("email", sa.Text(), nullable=True))'
LOSS = """op.execute("UPDATE accounts SET email = 'removed-' || id")"""
ALLOW = {"revision": "002", "table": "accounts", "column": "email",
         "reason": "Remove retired contact addresses per retention policy"}


def revision(up, down, name="002", parent="001"):
    return (f"import sqlalchemy as sa\nfrom alembic import op\nrevision = {name!r}\n"
            f"down_revision = {parent!r}\n\ndef upgrade():\n{textwrap.indent(up, '    ')}"
            f"\n\ndef downgrade():\n{textwrap.indent(down, '    ')}\n")


class Rehearsal(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", "-c", "commit.gpgsign=false", "-c",
                                        "user.name=Fixture", "-c", "user.email=test@example.invalid",
                                        *args], text=True, cwd=self.root).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "--allow-empty", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        shutil.copytree(ROOT / ".chainguard", self.root / ".chainguard")
        shutil.copytree(ROOT / "migrations", self.root / "migrations")
        shutil.copy(ROOT / "alembic.ini", self.root)
        self.versions = self.root / "migrations/versions"
        self.base = self.commit()

    def check(self, code, *messages, up=None, down="pass", allow=None):
        if up:
            (self.versions / "002.py").write_text(revision(up, down))
        if allow is not None:
            (self.root / ".chainguard/migration-rehearsal.json").write_text(json.dumps([allow]))
        self.commit()
        env = {"PATH": os.environ["PATH"], "HOME": str(self.root),
               "CHAINGUARD_BASE_REVISION": self.base, "PGHOST": "/does/not/exist",
               "DATABASE_URL": "invalid://never-use-this"}
        result = subprocess.run(["python3", "-EsB", SCRIPT], cwd=self.root, env=env,
                                text=True, capture_output=True, timeout=60)
        log = result.stdout + result.stderr
        self.assertEqual(code, result.returncode, log)
        for message in messages:
            self.assertIn(message, log)
        return log

    def test_dropped_column(self):
        self.check(1, "002.py revision=002 table=accounts column=email rows_affected=2/2",
                   "FAIL downgrade", up=DROP, down=RESTORE)

    def test_dropped_table(self):
        self.check(1, "FAIL upgrade", "table=accounts column=email rows_affected=2/2",
                   up='op.drop_table("accounts")')

    def test_truncation(self):
        self.check(1, "column=email rows_affected=2/2",
                   up="""op.alter_column("accounts", "email", type_=sa.String(3),
    postgresql_using="email::varchar(3)")""",
                   down='op.alter_column("accounts", "email", type_=sa.Text())')

    def test_empty_downgrade(self):
        self.check(1, "FAIL downgrade", "schema=column object=accounts field=note", up=ADD)

    def test_not_null(self):
        self.check(2, "revision=002", "null values", "backfill", "rows_missing_before_revision=2/2",
                   up='op.add_column("accounts", sa.Column("code", sa.Text(), nullable=False))')

    def test_bad_rename(self):
        self.check(1, "column=email rows_affected=2/2", up=DROP + "\n" + ADD,
                   down=UNDO + "\n" + RESTORE)

    def test_multiple_heads(self):
        (self.versions / "003.py").write_text(revision(ADD, UNDO, "003"))
        self.check(2, "multiple heads", up=ADD, down=UNDO)

    def test_safe_add(self):
        self.check(0, "PASS 1 revision", up=ADD, down=UNDO)

    def test_safe_rename(self):
        self.check(0, "PASS 1 revision",
                   up='op.alter_column("accounts", "email", new_column_name="contact")',
                   down='op.alter_column("accounts", "contact", new_column_name="email")')

    def test_chain(self):
        (self.versions / "003.py").write_text(revision(
            'op.create_index("ix_note", "accounts", ["note"])',
            'op.drop_index("ix_note")', "003", "002"))
        self.check(0, "PASS 2 revision", up=ADD, down=UNDO)

    def test_foreign_keys_enum_unique_and_check(self):
        (self.versions / "001_accounts.py").write_text(revision("""
op.create_table("teams", sa.Column("id", sa.Integer(), primary_key=True),
    sa.Column("name", sa.String(20), nullable=False, unique=True))
op.create_table("accounts", sa.Column("id", sa.Integer(), primary_key=True),
    sa.Column("team", sa.Integer(), sa.ForeignKey("teams.id"), nullable=False, unique=True),
    sa.Column("state", sa.Enum("open", "closed", name="state_kind"), nullable=False),
    sa.Column("age", sa.Integer(), nullable=False),
    sa.Column("email", sa.Text(), nullable=False, unique=True),
    sa.CheckConstraint("age BETWEEN 21 AND 70"))
""", "pass", "001", None))
        self.base = self.commit()
        self.check(0, "seeded table=teams rows=2", "seeded table=accounts rows=2",
                   up=ADD, down=UNDO)

    def test_allow(self):
        self.check(0, "ALLOWED upgrade", "ALLOWED downgrade", ALLOW["reason"],
                   up=LOSS, allow=ALLOW)

    def test_allow_does_not_hide_schema(self):
        self.check(1, "ALLOWED upgrade", "FAIL downgrade", up=DROP, down=RESTORE, allow=ALLOW)

    def test_invalid_allow(self):
        self.check(2, "invalid allow entry", up=LOSS, allow={**ALLOW, "reason": " "})

    def test_unsafe_python(self):
        log = self.check(2, "expected a direct op.* call", up='open("danger", "w")')
        self.assertFalse((self.root / "danger").exists(), log)

    def test_no_migration(self):
        (self.root / "notes.txt").write_text("docs")
        self.assertNotIn("PostgreSQL", self.check(0, "PASS no migration changes"))

    def test_missing_base(self):
        self.base = ""
        self.check(2, "invalid CHAINGUARD_BASE_REVISION")

    def test_rewrite(self):
        (self.versions / "001_accounts.py").write_text("pass")
        self.check(2, "do not rewrite")

    def test_no_values_lost_with_default(self):
        self.check(0, "PASS 1 revision", up="""op.add_column("accounts",
    sa.Column("note", sa.Text(), nullable=False, server_default="unknown"))""", down=UNDO)

    def test_nested_project(self):
        service = self.root / "backend"
        service.mkdir()
        (self.root / "alembic.ini").rename(service / "alembic.ini")
        (self.root / "migrations").rename(service / "migrations")
        self.versions = service / "migrations/versions"
        self.base = self.commit()
        self.check(0, "config=backend/alembic.ini", up=ADD, down=UNDO)

    def test_pyproject(self):
        (self.root / "alembic.ini").unlink()
        (self.root / "pyproject.toml").write_text('[tool.alembic]\nscript_location="migrations"')
        self.base = self.commit()
        self.check(0, "config=pyproject.toml", up=ADD, down=UNDO)

    def test_seed_failure(self):
        (self.versions / "001_accounts.py").write_text(revision(
            'op.create_table("blocked", sa.Column("id", sa.Integer(), primary_key=True), '
            'sa.CheckConstraint("id < 0"))', "pass", "001", None))
        self.base = self.commit()
        self.check(2, "cannot seed blocked", up=ADD, down=UNDO)

    def test_loss_in_later_revision(self):
        (self.versions / "003.py").write_text(revision(LOSS, "pass", "003", "002"))
        self.check(1, "003.py revision=003 table=accounts column=email", up=ADD, down=UNDO)

    def test_unavailable_base(self):
        self.base = "0" * 40
        self.check(2, "ERROR rehearsal incomplete")

    def test_rollback_only_loss(self):
        self.check(1, "FAIL downgrade", "column=email rows_affected=2/2",
                   up=ADD, down=UNDO + "\n" + LOSS)

    def test_improper_exception(self):
        self.check(2, "unused allow entries", up=ADD, down=UNDO, allow=ALLOW)

    def test_missing_index_rollback(self):
        self.check(1, "schema=index object=accounts field=ix_email unexpected=",
                   up='op.create_index("ix_email", "accounts", ["email"])')

    def test_unrestored_function(self):
        self.check(1, "schema=routine object=get_one",
                   up='op.execute("CREATE FUNCTION get_one() RETURNS int LANGUAGE SQL AS $$ SELECT 1 $$")')

    def test_safe_table_rename(self):
        self.check(0, "PASS 1 revision", up='op.rename_table("accounts", "customers")',
                   down='op.rename_table("customers", "accounts")')

    def test_delete_one_row(self):
        self.check(1, "table=accounts column=email rows_affected=1/2",
                   up='op.execute("DELETE FROM accounts WHERE id=1")')


if __name__ == "__main__":
    unittest.main(verbosity=2)
