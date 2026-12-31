# Migration Rehearsal

**Phase 1 feasibility probe. Hosted verification is pending.**

An Alembic downgrade can succeed while leaving every restored email empty.
The `demo/drop-email` branch adds one such revision to the `main` fixture.
This probe checks whether two synthetic email values survive both directions.
It only understands this demo schema and a single added revision.

## Results

Both workflows passed `chainctl checks validate .`. On Linux under WSL,
the Python replay ran the commands resolved by `chainctl checks explain`
against a detached two-parent test merge without branches or tags. Both
detected the loss with PostgreSQL 17.0 and 18.7. The replay supplies the
base SHA itself. It cannot verify the hosted VM, package installation,
service supervision, GitHub reporting or the actual injected SHA.

Selected local output from PostgreSQL 18.7

```text
base=53a902ccda63441e5ea260b5b84c082011f24972 head=ddfa756f41e34f44900a7bfa88af523af48b7a06
PostgreSQL 18.7
base_revision=001 seeded=2 revision=002 file=migrations/versions/002_drop_email.py
FAIL upgrade accounts.email rows_affected=2/2. Preserve the column or backfill its values before removal.
downgrade accounts.email unrestored=2/2
FAIL downgrade did not restore the original accounts and email values
package exit=1
::service-ready::
service exit=1
no changes exit=0
missing base exit=2
unknown base exit=2
```

## Two startup options

| Configuration | PostgreSQL lifecycle | Consequence |
| --- | --- | --- |
| [Package](.chainguard/ci/package.yaml) | One unprivileged command starts the server after checking Git and shuts it down on exit | Skips cluster initialization when there is no migration. Keep the whole rehearsal in that command. |
| [Service](.chainguard/ci/service.yaml) | Checks starts a foreground process before the probe and waits for its readiness marker | Useful across steps. The server starts even when there is no migration. |

Prefer the package option if both succeed on Chainguard. Both use Wolfi packages
and declare no network egress or credentials. The Python launcher creates a
new private data directory, disables TCP, verifies the local process and uses
only its Unix socket. The fixture has no configured database URL.

## Replay locally

Use Linux as a non-root user with Git supporting `merge-tree --write-tree`,
an up-to-date `chainctl`, Python 3.12 or 3.13 and PostgreSQL's `initdb` and
`postgres` on PATH. Run from the repository root with local branches
`main` and `demo/drop-email`. Only run this on the trusted demo. Alembic
executes Python and the local replay provides no VM sandbox.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install alembic==1.20.1 'psycopg[binary]==3.3.11' SQLAlchemy==2.1.10
chainctl checks validate .
python3 tests/phase1.py
```

The replay exits successfully only when both commands detect the intended
failure and the control cases produce the expected results. The probe reads
the original migration from `CHAINGUARD_BASE_REVISION` and the new revision
from `HEAD`. An inaccessible base or an unsupported change to the demo
migration tree fails the probe. A zero exit covers only the two sampled
values or an unchanged demo migration tree. There is no general schema
comparison, constraint-aware data generator or allow list yet.

## Hosted verification

Open the one-file demo change against a branch containing the base fixture
in a Checks-enabled GitHub repository. Verify that both presubmit jobs
report the PR base SHA, PostgreSQL version, revision 002, two lost emails
and exit 1. A startup failure or a missing SHA is a failed feasibility test.

References include the [Checks overview](https://www.chainguard.dev/docs/chainguard/checks),
[Git and configuration reference](https://www.chainguard.dev/docs/chainguard/checks/configuration)
and [service lifecycle and PostgreSQL example](https://www.chainguard.dev/docs/chainguard/checks/variations-services-caches).
