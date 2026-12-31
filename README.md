# Migration Rehearsal

A successful Alembic downgrade can recreate a deleted column while leaving every
value empty. This Chainguard Check puts sample rows into a disposable PostgreSQL
cluster, runs each proposed revision, then runs each downgrade in reverse.
It compares values by primary key and checks the schema after each rollback.

**Local verification only.** All 30 integration tests passed with PostgreSQL
17.0 and 18.7 on Linux under WSL, using Python 3.12.7. The
Chainguard VM, hosted base SHA injection and GitHub status have yet to be verified.

## Install

1. In a Checks-enabled repository, copy this project's **`.chainguard/ci/` folder**
   into your `.chainguard/` directory. Keep the directory structure. No code edits,
   app dependencies, database URLs or secrets are needed. If you already use the
   directory layout, merge the folder without replacing unrelated files. Chainguard's
   single-file `.chainguard/ci.yaml` layout must be converted to the directory
   layout before installation.
2. Run `chainctl checks validate .` and `chainctl checks explain .` at the repository root.
   Commit the folder. A presubmit job runs on PRs. To prevent merging on failure,
   require the **Chainguard Checks (presubmit)** status in the repository's branch rules.
3. For a first trial, add a reversible nullable column. Then try a separate PR that
   drops a populated column. Check that the reported base SHA matches the PR base.

The [workflow](.chainguard/ci/migration-rehearsal.yaml) installs Git, Python,
Alembic, Psycopg and PostgreSQL from system packages. SQLAlchemy comes with
Alembic. It requests no network egress, caches or workload identity. A single
unprivileged command owns the cluster, so a PR without migrations skips database
startup. The service definition alongside the Python files is retained from the
[service comparison](#service-comparison) and is inactive.

## How it works

- Reads `CHAINGUARD_BASE_REVISION` and `HEAD` from the local Git object store.
  No remote branches or network fetches are needed. Only committed files count.
- Resolves a single Alembic configuration, checks for an append-only revision
  chain, then takes old migration files from the base commit and new ones from HEAD.
- Starts a fresh cluster in a private temporary directory with TCP disabled.
  Checks the server process and data directory, removes inherited PostgreSQL
  settings and uses only the private Unix socket. Migrations use a separate
  non-superuser role. The cluster is discarded after the run.
- Reads declarative migration syntax with Python's AST and invokes Alembic
  `Operations` on the supplied connection. It does not run repository imports,
  `env.py`, application startup, custom hooks or an application connection URL.
- Seeds two synthetic rows per existing table in foreign-key order. PostgreSQL
  validates candidate rows in savepoints. The generator tries up to 256 combinations
  per row, including enum labels, string literals and numbers near CHECK bounds.
- Compares all original cell values after each upgrade. PostgreSQL object IDs and
  column numbers help distinguish renames from drop/add operations. Additional
  columns and rows are permitted on upgrade. Rollback must restore each previous
  snapshot, including row membership and covered schema definitions.

| Exit | Meaning |
| --- | --- |
| 0 | No migration changes, or all rehearsed comparisons passed with any documented exceptions shown |
| 1 | Lost or changed values, unexpected rollback rows or a schema difference |
| 2 | Rehearsal incomplete, including missing base, invalid history, seed failure, unsupported syntax or a PostgreSQL error |

## Intentional data loss

Commit a JSON list to `.chainguard/migration-rehearsal.json` at the repository root.
For example, a revision that deliberately redacts the email column while keeping
its schema could use the following entry.

```json
[
  {
    "revision": "002",
    "table": "accounts",
    "column": "email",
    "reason": "Remove retired contact addresses per retention policy"
  }
]
```

The exact revision, pre-upgrade table and column must match. The reason is
mandatory. An entry permits **all value differences for that column in both
directions** of that revision. Each use prints `ALLOWED`, the row count and
the reason. No wildcard, duplicate or unused current-revision entry is accepted.
Past entries may stay for audit. Removing a row affects all its columns.
No entry waives a schema mismatch, execution error, extra rollback rows or a
failed seed. Require review of both the Check and the exceptions file.

## Reproduce locally

Use Linux or WSL as a non-root user with Git 2.47+, Python 3.12 or 3.13,
`chainctl`, and PostgreSQL's `initdb` and `postgres` on PATH. No running database
is needed. Install the local dependencies from PyPI once.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install alembic==1.20.1 'psycopg[binary]==3.3.11' SQLAlchemy==2.1.10
chainctl checks validate .
python3 tests/test_rehearsal.py
python3 tests/demo.py
```

The integration tests generate temporary local repositories. The demo script
needs local branches `main`, `demo/drop-email` and `demo/add-note`. It builds
detached two-parent test merges with no branch refs, supplies the base SHA and
runs the exact command resolved by `chainctl checks explain`. The script
succeeds only when the first Check fails for the intended reason and the second
passes. Neither script publishes anything. Use trusted test inputs locally.
The replay has no hosted VM sandbox.

To check another local branch with the Check installed, check out its proposed
merge commit and run the following, substituting its actual base ref for main.

```sh
CHAINGUARD_BASE_REVISION="$(git rev-parse main)" python3 -EsB .chainguard/ci/services/rehearsal/probe.py
```

### Selected output from the local demos

```text
demo/drop-email
config=alembic.ini base_revision=001
PostgreSQL 18.7
seeded table=accounts rows=2
FAIL upgrade file=migrations/versions/002_drop_email.py revision=002 table=accounts column=email rows_affected=2/2. Preserve values with a rename or reversible backfill.
FAIL downgrade file=migrations/versions/002_drop_email.py revision=002 table=accounts column=email rows_affected=2/2. Preserve values with a rename or reversible backfill.
exit=1

demo/add-note
upgrade file=migrations/versions/002_add_note.py revision=002
downgrade file=migrations/versions/002_add_note.py revision=002
PASS 1 revision(s) rehearsed, 0 documented exception(s)
exit=0
```

## Coverage and limits

- One `alembic.ini` or, if absent, one `[tool.alembic]` in `pyproject.toml`.
  Use a local `script_location` and a flat `versions/*.py` directory. History must
  be linear. Multiple heads, rewritten history, merge revisions and custom
  version locations are unsupported. A new first migration has no existing
  data to seed. Unrecognized migration frameworks and paths are outside detection.
- Supports direct `op.*` calls, literal arguments and common `sa.*` and
  `postgresql.*` constructors listed in [operations.py](.chainguard/ci/services/rehearsal/operations.py).
  Dynamic Python, helpers, application models, batch contexts and offline
  migrations are unsupported. Alembic's version table and application-specific
  transaction settings are not simulated. Literal SQL runs on the disposable
  server. A modified Check or hostile migration needs an isolated runner.
- Ordinary tables in `public` need primary keys. Cyclic foreign keys, custom
  schemas, row-level security, partitions, unsupported types and unsatisfied
  constraints can stop a rehearsal. Two deterministic rows cannot cover every
  production value, trigger, collation, data volume or concurrency scenario.
- Values are compared as PostgreSQL text. Representation changes or intentional
  transformations can be flagged. A change to primary keys can prevent matching.
  Only the initial base tables receive synthetic data. New tables are checked
  using any rows inserted by the migrations themselves.
- Schema comparison covers tables, columns, defaults, types, nullability, keys,
  checks, indexes, enum labels, sequence definitions, triggers, views and
  function/procedure definitions. It is not a complete dump comparison.
  Grants, owners, comments, physical layout, sequence counters, arbitrary SQL
  side effects and details outside the queried catalogs are outside coverage.

## Service comparison

Both approaches caught the local loss in the Phase 1 replay (commit `01f28ce`).
The service starts before the command and can persist across steps. The package
approach starts after Git discovery and needs only one step. The active workflow
uses the latter. Offline validation does not provision Wolfi packages or run a VM.

[Checks overview](https://www.chainguard.dev/docs/chainguard/checks) ·
[Configuration](https://www.chainguard.dev/docs/chainguard/checks/configuration) ·
[Services](https://www.chainguard.dev/docs/chainguard/checks/variations-services-caches) ·
[Checkmate rules](https://www.wemakedevs.org/hackathons/checkmate/rules) ·
[MIT license](LICENSE)
