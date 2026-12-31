"""Deterministic candidate rows. PostgreSQL has final say on every constraint."""

import datetime as dt
import itertools
import re
import uuid

import sqlalchemy as sa


def candidates(column, index, checks):
    t = column.type
    number = index + 1
    quoted, integers = [], []
    for check in checks:
        if re.search(r"\b" + re.escape(column.name) + r"\b", check):
            quoted.extend(re.findall(r"'([^']*)'", check))
            integers.extend(int(n) for n in re.findall(r"(?<!\w)-?\d+\b", check))
    if isinstance(t, sa.Enum):
        return t.enums[index:] + t.enums[:index]
    if isinstance(t, sa.String):
        values = [f"{number}-rehearsal-long-value", f"{number}@example.invalid",
                  *quoted, str(number), chr(65 + index), "active", "pending"]
        if "email" in column.name.lower():
            values[0:2] = values[1::-1]
        return list(dict.fromkeys(v[:t.length] for v in values))
    if isinstance(t, sa.Boolean):
        return [bool(index % 2), not bool(index % 2)]
    if isinstance(t, (sa.Integer, sa.Numeric, sa.Float)):
        values = [number, 10 + number, 100 + number, 0, -number, 18 + index]
        for bound in integers:
            values.extend([bound, bound + number, bound - number])
        return list(dict.fromkeys(values))
    if isinstance(t, sa.Uuid):
        return [uuid.UUID(int=number)]
    if isinstance(t, sa.DateTime):
        return [dt.datetime(2024, 1, number, 12)]
    if isinstance(t, sa.Date):
        return [dt.date(2024, 1, number)]
    if isinstance(t, sa.Time):
        return [dt.time(number)]
    if isinstance(t, sa.JSON):
        return [{"sample": number}]
    if isinstance(t, sa.LargeBinary):
        return [bytes([number])]
    raise ValueError(f"cannot seed {column}: unsupported type {t}")


def seed(db):
    meta = sa.MetaData()
    meta.reflect(db, schema="public")
    remaining = list(meta.tables.values())
    rows = {}
    inspector = sa.inspect(db)
    while remaining:
        table = next((t for t in remaining if all(f.column.table in rows for f in t.foreign_keys)), None)
        if table is None:
            raise ValueError(f"cyclic foreign keys: {[t.name for t in remaining]}")
        remaining.remove(table)
        if not list(table.primary_key):
            raise ValueError(f"{table.name}: primary key required for row tracking")
        checks = [c["sqltext"] for c in inspector.get_check_constraints(table.name, schema="public")]
        samples = []
        for index in range(2):
            choices = {}
            for column in table.columns:
                if column.computed is not None or column.identity is not None:
                    continue
                if column.foreign_keys:
                    if len(column.foreign_keys) != 1:
                        raise ValueError(f"{column}: ambiguous foreign keys")
                    target = next(iter(column.foreign_keys)).column
                    choices[column.name] = [rows[target.table][index][target.name]]
                elif column.primary_key and column.server_default is not None and \
                        "nextval(" in str(column.server_default.arg):
                    continue
                else:
                    choices[column.name] = candidates(column, index, checks)
            last = "no candidate"
            # Vary early columns too, even when the Cartesian product is huge.
            groups = list(choices.values())
            baseline = [g[0] for g in groups]
            singles = (baseline[:i] + [v] + baseline[i + 1:]
                       for i, group in enumerate(groups) for v in group[1:])
            attempts = itertools.islice(itertools.chain([baseline], singles,
                                                        itertools.product(*groups)), 256)
            for values in attempts:
                try:
                    with db.begin_nested():
                        stmt = table.insert().values(**dict(zip(choices, values))).returning(*table.c)
                        row = db.execute(stmt).mappings().one()
                        db.exec_driver_sql("SET CONSTRAINTS ALL IMMEDIATE")
                    samples.append(row)
                    break
                except (sa.exc.IntegrityError, sa.exc.DataError) as exc:
                    last = exc.orig.diag.message_primary
            else:
                raise ValueError(f"cannot seed {table.name} row {index + 1}: {last}")
        rows[table] = samples
        print(f"seeded table={table.name} rows={len(samples)}")
    return rows
