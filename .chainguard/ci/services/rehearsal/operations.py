"""Interpret a restricted declarative subset. Never import the app or env.py."""

import ast

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import postgresql

TYPES = set("""
Column ForeignKey ForeignKeyConstraint CheckConstraint UniqueConstraint
PrimaryKeyConstraint Identity Computed Integer BigInteger SmallInteger Text String
Unicode UnicodeText Boolean Date DateTime Time Float Numeric DECIMAL LargeBinary
Enum JSON Uuid UUID VARCHAR CHAR TEXT INTEGER BOOLEAN TIMESTAMP ARRAY JSONB ENUM
BIGINT SMALLINT DOUBLE_PRECISION REAL NUMERIC DATE BYTEA text true false
""".split())
ACTIONS = set("""
create_table drop_table rename_table add_column drop_column alter_column
create_index drop_index create_unique_constraint create_check_constraint
create_foreign_key create_primary_key drop_constraint execute f
""".split())


def apply(db, rev, direction, tables=None):
    op = Operations(MigrationContext.configure(db))

    def evaluate(node):
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Attribute) or any(k.arg is None for k in node.keywords):
                raise ValueError("expanded keyword arguments")
            fn = evaluate(node.func)
            if not callable(fn):
                raise ValueError("unsupported function")
            return fn(*(evaluate(a) for a in node.args),
                      **{k.arg: evaluate(k.value) for k in node.keywords})
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            prefix = node.value.id
            if prefix == "op" and node.attr in ACTIONS:
                return getattr(op, node.attr)
            if prefix in ("sa", "postgresql") and node.attr in TYPES:
                return getattr(sa if prefix == "sa" else postgresql, node.attr)
        if isinstance(node, (ast.Tuple, ast.List)):
            return [evaluate(item) for item in node.elts]
        return ast.literal_eval(node)

    for node in rev.functions[direction]:
        if isinstance(node, ast.Pass) or (isinstance(node, ast.Expr)
                                        and isinstance(node.value, ast.Constant)):
            continue
        try:
            if (not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call)
                    or not ast.unparse(node.value.func).startswith("op.")):
                raise ValueError("expected a direct op.* call")
            evaluate(node.value)
        except Exception as exc:
            diag = getattr(getattr(exc, "orig", None), "diag", None)
            detail = diag.message_primary if diag else str(exc)
            hint = "Check the operation and supported syntax."
            if diag and diag.sqlstate == "23502":
                hint = "Add a default or backfill existing rows before setting NOT NULL."
                if tables and diag.table_name in tables:
                    table = tables[diag.table_name]
                    count = sum(row.get(diag.column_name) is None for row in table.rows.values())
                    detail += (f" table={diag.table_name} column={diag.column_name}"
                               f" rows_missing_before_revision={count}/{len(table.rows)}")
            raise ValueError(f"{rev.path}:{node.lineno} revision={rev.name} {direction}: "
                             f"{detail}. {hint}") from exc
