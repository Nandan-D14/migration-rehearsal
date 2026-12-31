"""Read immutable Git blobs and require a single append-only Alembic chain."""

import ast
import configparser
import json
import os
import posixpath
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import PurePosixPath

ALLOW = ".chainguard/migration-rehearsal.json"


def git(*args):
    return subprocess.check_output(["git", "--no-lazy-fetch", *args]).decode()


def blob(ref, path):
    return git("cat-file", "blob", f"{ref}:{path}")


def location(ref, path, files):
    directory = posixpath.dirname(path) or "."
    if path.endswith(".toml"):
        options = tomllib.loads(blob(ref, path))["tool"]["alembic"]
    else:
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(blob(ref, path))
        options = config["alembic"]
    if options.get("version_locations") or options.get("recursive_version_locations"):
        raise ValueError(f"{path}: custom version locations are unsupported")
    raw = options["script_location"].replace("%(here)s", directory)
    if raw.startswith("/") or ":" in raw or "%" in raw or "\\" in raw:
        raise ValueError(f"{path}: unsupported script_location {raw}")
    result = posixpath.normpath(raw)
    if ".." in result.split("/"):
        raise ValueError("script_location outside repository")
    candidates = {result, posixpath.normpath(posixpath.join(directory, result))}
    matches = [p for p in candidates if posixpath.join(p, "env.py").removeprefix("./") in files
               or any(f.startswith(posixpath.join(p, "versions/").removeprefix("./")) for f in files)]
    if len(matches) != 1:
        raise ValueError(f"{path}: cannot resolve one script directory for {raw}")
    return posixpath.join(matches[0], "versions").removeprefix("./")


@dataclass
class Revision:
    path: str
    name: str
    parent: str | None
    functions: dict


def read_revision(ref, path):
    fields, functions = {}, {}
    for node in ast.parse(blob(ref, path), filename=path).body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            # Imports are never executed. Reject shadowing the three evaluator names.
            expected = {"op": "alembic.op", "sa": "sqlalchemy",
                        "postgresql": "sqlalchemy.dialects.postgresql"}
            for item in node.names:
                alias = item.asname or item.name.split(".")[0]
                source = (node.module + "." if isinstance(node, ast.ImportFrom)
                          and node.module else "") + item.name
                if alias == "*" or (alias in expected and expected[alias] != source):
                    raise ValueError(f"{path}:{node.lineno}: unsupported import {source}")
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                key = targets[0].id
                if key in ("revision", "down_revision", "branch_labels", "depends_on"):
                    fields[key] = ast.literal_eval(node.value)
                    continue
        if (isinstance(node, ast.FunctionDef) and node.name in ("upgrade", "downgrade")
                and not node.decorator_list and not node.args.args and node.name not in functions):
            functions[node.name] = node.body
            continue
        raise ValueError(f"{path}:{node.lineno}: unsupported module statement")
    if fields.get("depends_on") or fields.get("branch_labels"):
        raise ValueError(f"{path}: unsupported dependencies or labels")
    name, parent = fields["revision"], fields["down_revision"]
    if not isinstance(name, str) or not name or not isinstance(parent, (str, type(None))):
        raise ValueError(f"{path}: unsupported revision or merge")
    if set(functions) != {"upgrade", "downgrade"}:
        raise ValueError(f"{path}: missing upgrade or downgrade")
    return Revision(path, name, parent, functions)


def ordered(items):
    revisions = {r.name: r for r in items}
    if len(revisions) != len(items):
        raise ValueError("duplicate revision IDs")
    heads = set(revisions) - {r.parent for r in items}
    if len(heads) > 1:
        raise ValueError(f"multiple heads: {sorted(heads)}. Rebase onto one head.")
    result = []
    key = next(iter(heads), None)
    while key is not None:
        if key not in revisions:
            raise ValueError(f"missing or cyclic parent {key}")
        rev = revisions.pop(key)
        result.append(rev)
        key = rev.parent
    if revisions:
        raise ValueError("cyclic or disconnected migrations")
    return result[::-1]


def permissions(added, files):
    if ALLOW not in files:
        return {}
    entries = json.loads(blob("HEAD", ALLOW))
    if not isinstance(entries, list):
        raise ValueError(f"{ALLOW} must contain a list")
    result = {}
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"revision", "table", "column", "reason"}
                or not all(isinstance(v, str) and v.strip() and "*" not in v for v in entry.values())):
            raise ValueError(f"invalid allow entry in {ALLOW}")
        key = tuple(entry[k] for k in ("revision", "table", "column"))
        if key in result:
            raise ValueError(f"duplicate allow entry {key}")
        result[key] = entry["reason"]
    return {k: v for k, v in result.items() if k[0] in added}


def discover():
    base = os.getenv("CHAINGUARD_BASE_REVISION", "")
    if not re.fullmatch("[0-9a-f]{40}", base):
        raise ValueError("missing or invalid CHAINGUARD_BASE_REVISION")
    git("merge-base", "--is-ancestor", base, "HEAD")
    print(f"base={base} head={git('rev-parse', 'HEAD').strip()}", flush=True)
    changed = set(git("diff", "--no-renames", "--name-only", "-z", base, "HEAD").split("\0")) - {""}
    if not changed:
        return None
    files = set(git("ls-tree", "-r", "--name-only", "-z", "HEAD").split("\0"))
    configs = [p for p in files if PurePosixPath(p).name == "alembic.ini"]
    if not configs:
        configs = [p for p in files if PurePosixPath(p).name == "pyproject.toml"
                   and "alembic" in tomllib.loads(blob("HEAD", p)).get("tool", {})]
    suspected = {p for p in changed if "versions" in p.split("/") or
                 PurePosixPath(p).name in ("alembic.ini", "env.py")}
    if not configs:
        if suspected or any(p.endswith("pyproject.toml") and p in base_files(base)
                            and "alembic" in blob(base, p) for p in changed):
            raise ValueError("migration change without a supported Alembic configuration")
        return None
    if len(configs) != 1:
        if suspected or changed.intersection(configs):
            raise ValueError(f"ambiguous Alembic configurations: {configs}")
        return None
    config = configs[0]
    if not suspected and config not in changed:
        return None
    directory = location("HEAD", config, files)
    env = posixpath.join(posixpath.dirname(directory), "env.py")
    touched = {p for p in changed if p.startswith(directory + "/")}
    if suspected - touched - {config, env}:
        raise ValueError("migration changes outside configured history")
    if not touched and config not in changed and env not in changed:
        return None
    previous = base_files(base)
    config_changed = config in changed
    if config.endswith(".toml") and config in previous and config_changed:
        config_changed = (tomllib.loads(blob(base, config)).get("tool", {}).get("alembic")
                          != tomllib.loads(blob("HEAD", config))["tool"]["alembic"])
        if not config_changed and not touched and env not in changed:
            return None
    if config in previous and (config_changed or env in changed):
        raise ValueError("changed Alembic configuration or environment needs separate review")
    if not touched or touched & previous:
        raise ValueError("expected only new revisions; do not rewrite existing history")
    versions = {p for p in files if p.startswith(directory + "/") and p.endswith(".py")
                and not p.endswith("/__init__.py")}
    if touched - versions - {directory + "/__init__.py"} or any(
            posixpath.dirname(p) != directory for p in versions):
        raise ValueError("expected flat Python revisions")
    old = ordered([read_revision(base, p) for p in sorted(versions - touched)])
    full = ordered(old + [read_revision("HEAD", p) for p in sorted(touched & versions)])
    if full[:len(old)] != old or len(old) == len(full):
        raise ValueError("new revisions must extend the base head")
    new = full[len(old):]
    print(f"config={config} base_revision={old[-1].name if old else 'empty'}")
    return old, new, permissions({r.name for r in new}, files)


def base_files(base):
    return set(git("ls-tree", "-r", "--name-only", "-z", base).split("\0"))
