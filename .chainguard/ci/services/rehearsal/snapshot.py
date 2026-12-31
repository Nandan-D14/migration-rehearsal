"""Compare PostgreSQL catalog definitions and every original cell by primary key."""

from dataclasses import dataclass

import sqlalchemy as sa

CATALOG = """
SELECT 'column', c.relname, a.attname,
       concat_ws('|', format_type(a.atttypid,a.atttypmod), a.attnotnull,
                 a.attidentity, a.attgenerated, a.attcollation::regcollation::text,
                 pg_get_expr(d.adbin,d.adrelid))
FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
WHERE c.relnamespace='public'::regnamespace AND c.relkind='r'
      AND a.attnum>0 AND NOT a.attisdropped
UNION ALL
SELECT 'constraint', conrelid::regclass::text, conname, pg_get_constraintdef(oid)
FROM pg_constraint WHERE connamespace='public'::regnamespace
UNION ALL
SELECT 'index', tablename, indexname, indexdef FROM pg_indexes WHERE schemaname='public'
UNION ALL
SELECT 'enum', t.typname, e.enumsortorder::text, e.enumlabel
FROM pg_enum e JOIN pg_type t ON t.oid=e.enumtypid WHERE t.typnamespace='public'::regnamespace
UNION ALL
SELECT 'sequence', sequencename, '', concat_ws('|',data_type,start_value,min_value,max_value,
       increment_by,cycle,cache_size) FROM pg_sequences WHERE schemaname='public'
UNION ALL
SELECT 'trigger', tgrelid::regclass::text, tgname, pg_get_triggerdef(oid)
FROM pg_trigger WHERE NOT tgisinternal AND tgrelid IN
(SELECT oid FROM pg_class WHERE relnamespace='public'::regnamespace)
UNION ALL
SELECT 'view', viewname, '', definition FROM pg_views WHERE schemaname='public'
UNION ALL
SELECT 'routine', proname, pg_get_function_identity_arguments(oid), pg_get_functiondef(oid)
FROM pg_proc WHERE pronamespace='public'::regnamespace AND prokind IN ('f','p')
UNION ALL
SELECT 'table', relname, '', concat_ws('|',relpersistence,relrowsecurity,relforcerowsecurity)
FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r'
"""


@dataclass
class Table:
    oid: int
    columns: dict
    pk: list
    rows: dict


def capture(db):
    unsupported = db.exec_driver_sql("""
        SELECT nspname FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
        AND nspname !~ '^pg_' UNION ALL
        SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace
        AND relkind NOT IN ('r','S','i','v') UNION ALL
        SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace
        AND (relrowsecurity OR relhassubclass) UNION ALL
        SELECT typname FROM pg_type WHERE typnamespace='public'::regnamespace
        AND typtype IN ('d','r','m')
    """).all()
    if unsupported:
        raise ValueError(f"unsupported schemas or relations: {unsupported}")
    tables = {}
    inspector = sa.inspect(db)
    quote = db.dialect.identifier_preparer.quote_identifier
    for name in inspector.get_table_names(schema="public"):
        pk = inspector.get_pk_constraint(name, schema="public")["constrained_columns"]
        if not pk:
            raise ValueError(f"{name}: cannot track rows without a primary key")
        oid = inspector.get_table_oid(name, schema="public")
        cols = dict(db.execute(sa.text("""
            SELECT attname,attnum FROM pg_attribute
            WHERE attrelid=:oid AND attnum>0 AND NOT attisdropped ORDER BY attnum
        """), {"oid": oid}).all())
        projection = ", ".join(f"{quote(c)}::text" for c in cols)
        records = db.exec_driver_sql(f"SELECT {projection} FROM public.{quote(name)}")
        data = {}
        for record in records:
            row = dict(zip(cols, record))
            key = tuple(row[k] for k in pk)
            if key in data:
                raise ValueError(f"{name}: non-unique primary key representation")
            data[key] = row
        tables[name] = Table(oid, cols, pk, data)
    return tables, set(db.exec_driver_sql(CATALOG).all())


def compare(before, after, rev, stage, allowed, used):
    errors = 0
    old, schema = before
    new, current = after
    label = f"{stage} file={rev.path} revision={rev.name}"
    for name, table in old.items():
        # Stable object and attribute IDs distinguish real renames from drop/add.
        target = next((t for t in new.values() if t.oid == table.oid), new.get(name))
        for col, num in table.columns.items():
            dest = col
            if target and target.oid == table.oid:
                dest = next((c for c, i in target.columns.items() if i == num), col)
            missing = not target or dest not in target.columns
            count = sum(missing or k not in target.rows or target.rows[k][dest] != row[col]
                        for k, row in table.rows.items())
            if not count:
                continue
            key = (rev.name, name, col)
            detail = f"{label} table={name} column={col} rows_affected={count}/{len(table.rows)}"
            if key in allowed:
                print(f"ALLOWED {detail} reason={allowed[key]!r}")
                used.add(key)
            else:
                errors += 1
                print(f"FAIL {detail}. Preserve values with a rename or reversible backfill.")
    if stage == "downgrade":
        for item in sorted(schema ^ current):
            kind, name, col, definition = item
            change = "missing" if item in schema else "unexpected"
            errors += 1
            print(f"FAIL {label} schema={kind} object={name} field={col} "
                  f"{change}={definition!r}. Restore the original definition in downgrade().")
        for name in old.keys() & new.keys():
            extra = new[name].rows.keys() - old[name].rows.keys()
            if extra:
                errors += 1
                print(f"FAIL {label} table={name} extra_rows={len(extra)}. Undo inserted rows.")
    return errors
