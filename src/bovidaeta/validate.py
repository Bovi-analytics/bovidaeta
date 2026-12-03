"""Check that a SQLite file follows the bovidaeta format.

    python -m bovidaeta.validate dairy_farm.db            # report problems, exit 1 if any
    python -m bovidaeta.validate dairy_farm.db --migrate  # first bring an older file up to date
    python -m bovidaeta.validate dairy_farm.db --json     # the report as JSON

From Python:

    from bovidaeta.validate import validate_sqlite

    report = validate_sqlite("dairy_farm.db")
    if not report.ok:
        print(report.summary())

The checks, in order (a step that fails stops the ones after it):

1. **File**: it is an intact SQLite database holding only tables and
   indexes. Views and triggers are refused, so opening an untrusted file
   runs no code from it.
2. **Version and tables**: every table and column of `schemas/sqlite.sql`
   is there. A file made with an older version gets the migrations it needs
   named (or applied, with `migrate_sqlite`); one made with a newer version
   (its recorded format version is higher than `FORMAT_VERSION`) is
   reported as such, since this copy of bovidaeta can't judge it.
3. **Rows**: every row is checked with the package's own models: `Herd`,
   `Cow` (its JSON metadata), `Event` plus the metadata model of its event
   type, and the study models. Each problem is reported once, with how many
   rows have it and the ids of the first few.
4. **References**: ids are unique, every cow's herd and every event's cow
   exist, and study rows point at a study in the file.

Opening is read-only: validating never changes the file.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from .cow import Cow
from .event import Event
from .event_metadata import METADATA_BY_EVENT_TYPE
from .herd import Herd
from .schemas import (
    SQLITE_SCHEMA,
    SQLITE_SIRE_EAR_TAG_MIGRATION,
    SQLITE_STUDIES_MIGRATION,
    SQLITE_STUDY_DETAILS_MIGRATION,
    read_schema,
)
from .study import (
    GroupDiet,
    GroupDietIngredient,
    GroupDietNutrient,
    Study,
    StudyAnimal,
    StudyDevice,
)

__all__ = [
    "FORMAT_VERSION",
    "Problem",
    "ValidationReport",
    "migrate_sqlite",
    "validate_sqlite",
]

SQLITE_HEADER = b"SQLite format 3\x00"
MAX_PROBLEMS = (
    100  # distinct problems kept; a broken file shouldn't produce a huge report
)
BATCH = 10_000


@dataclass
class Problem:
    """One kind of problem, and how many rows have it."""

    table: str
    message: str
    count: int = 0
    examples: list[str] = field(default_factory=list)  # ids of the first few rows
    severity: str = "error"  # "error" fails validation, "warning" doesn't

    def __str__(self) -> str:
        mark = "x" if self.severity == "error" else "!"
        rows = f" ({self.count:,} rows)" if self.count > 1 else ""
        text = f"{mark} {self.table}{rows}: {self.message}"
        if self.examples:
            text += "\n    e.g. " + ", ".join(self.examples)
        return text


@dataclass
class ValidationReport:
    """What `validate_sqlite` found. `ok` is True when there are no errors."""

    path: str
    problems: list[Problem] = field(default_factory=list)
    rows: dict[str, int] = field(default_factory=dict)  # rows per table
    truncated: bool = False  # more distinct problems than MAX_PROBLEMS
    format_version: int | None = None  # as recorded in the file; 0 before versions were

    @property
    def ok(self) -> bool:
        return not any(p.severity == "error" for p in self.problems)

    @property
    def errors(self) -> list[Problem]:
        return [p for p in self.problems if p.severity == "error"]

    def summary(self) -> str:
        name = Path(self.path).name
        if self.ok:
            counts = ", ".join(
                f"{n:,} {label}{'s' * (n != 1)}"
                for t, label in (
                    ("Herds", "herd"),
                    ("Cows", "cow"),
                    ("AnimalEvents", "event"),
                )
                for n in [self.rows.get(t, 0)]
            )
            head = f"{name} follows the bovidaeta format: {counts}."
        else:
            n = len(self.errors)
            head = f"{name} does not follow the bovidaeta format: {n} problem{'s' * (n != 1)}."
        lines = [head, *map(str, self.problems)]
        if self.truncated:
            lines.append(f"(only the first {MAX_PROBLEMS} kinds of problem are listed)")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "path": self.path,
            "rows": self.rows,
            "problems": [asdict(p) for p in self.problems],
            "truncated": self.truncated,
            "format_version": self.format_version,
        }


class _Collector:
    """Groups problems by (table, message), counting rows and keeping a few ids."""

    def __init__(self, report: ValidationReport, max_examples: int):
        self.report = report
        self.max_examples = max_examples
        self.index: dict[tuple[str, str, str], Problem] = {}

    def add(
        self,
        table: str,
        message: str,
        example: str | None = None,
        severity: str = "error",
        count: int = 1,
    ) -> None:
        key = (table, message, severity)
        p = self.index.get(key)
        if p is None:
            if len(self.index) >= MAX_PROBLEMS:
                self.report.truncated = True
                return
            p = self.index[key] = Problem(table, message, severity=severity)
            self.report.problems.append(p)
        p.count += count
        if example is not None and len(p.examples) < self.max_examples:
            p.examples.append(example)

    def add_validation_error(
        self, table: str, error: ValidationError, example: str, prefix: str = ""
    ) -> None:
        for e in error.errors():  # only loc and msg are used, never the input
            loc = ".".join(str(x) for x in (prefix, *e["loc"]) if x != "")
            self.add(table, f"{loc}: {e['msg']}" if loc else e["msg"], example)


# --- migrations ---------------------------------------------------------------


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


# Each migration, and how to tell a file still needs it. In order.
MIGRATIONS: list[tuple[str, Callable[[sqlite3.Connection], bool]]] = [
    (SQLITE_STUDIES_MIGRATION, lambda c: "study_id" not in _columns(c, "AnimalEvents")),
    (SQLITE_SIRE_EAR_TAG_MIGRATION, lambda c: "sire_ear_tag" in _columns(c, "Cows")),
    (SQLITE_STUDY_DETAILS_MIGRATION, lambda c: "design" not in _columns(c, "Studies")),
]
CORE_TABLES = ("Herds", "Cows", "AnimalEvents")


def _pending_migrations(conn: sqlite3.Connection) -> list[str]:
    if not all(_columns(conn, t) for t in CORE_TABLES):
        return []  # not an older bovidaeta file, but no bovidaeta file at all
    return [name for name, needed in MIGRATIONS if needed(conn)]


def migrate_sqlite(path: str | Path) -> list[str]:
    """Apply the migrations an older bovidaeta SQLite file needs, in place.

    Returns the migrations applied (empty when the file is up to date).
    Only adds tables and columns, and drops `Cows.sire_ear_tag`, which was
    never filled in. Needs SQLite 3.35 or newer for that drop.
    """
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA trusted_schema = OFF")
        if not all(_columns(conn, t) for t in CORE_TABLES):
            return []
        if _user_version(conn) > FORMAT_VERSION:
            return []  # from a newer bovidaeta: leave it alone
        applied = []
        for name, needed in MIGRATIONS:
            if needed(conn):
                conn.executescript(read_schema(name))
                applied.append(name)
        # Files made before versions were recorded say 0; record what they now have.
        if _user_version(conn) < FORMAT_VERSION:
            conn.execute(f"PRAGMA user_version = {FORMAT_VERSION}")
        return applied
    finally:
        conn.close()


# --- validation ---------------------------------------------------------------


def _user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


@lru_cache(maxsize=1)
def _reference() -> tuple[dict[str, list[str]], int]:
    """Tables, columns and format version of a database made from sqlite.sql."""
    ref = sqlite3.connect(":memory:")
    ref.executescript(read_schema(SQLITE_SCHEMA))
    tables = [
        r[0]
        for r in ref.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY rowid"
        )
    ]
    schema = {
        t: [r[1] for r in ref.execute(f'PRAGMA table_info("{t}")')] for t in tables
    }
    version = _user_version(ref)
    ref.close()
    return schema, version


# The format version this copy of bovidaeta reads and writes (see sqlite.sql).
FORMAT_VERSION = _reference()[1]


def _open_read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    # Never run SQL functions from the file's schema, and never write.
    conn.execute("PRAGMA trusted_schema = OFF")
    conn.execute("PRAGMA query_only = ON")
    return conn


def _check_file(path: Path, out: _Collector) -> sqlite3.Connection | None:
    if not path.is_file():
        out.add("file", "file not found")
        return None
    with path.open("rb") as f:
        if f.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
            out.add("file", "not a SQLite database")
            return None
    try:
        conn = _open_read_only(path)
        result = [r[0] for r in conn.execute("PRAGMA quick_check")]
    except sqlite3.DatabaseError as e:
        out.add("file", f"cannot be read as SQLite: {e}")
        return None
    if result != ["ok"]:
        out.add("file", "the database is damaged: " + "; ".join(result[:3]))
        conn.close()
        return None
    others = conn.execute(
        "SELECT type, name FROM sqlite_master"
        " WHERE type NOT IN ('table', 'index') ORDER BY type, name"
    ).fetchall()
    for kind, name in others:
        out.add(
            "file",
            f'contains a {kind} ("{name}"); a bovidaeta file holds only tables and indexes',
        )
    if others:
        conn.close()
        return None
    return conn


def _check_tables(
    conn: sqlite3.Connection, ref: dict[str, list[str]], out: _Collector
) -> bool:
    present = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    pending = _pending_migrations(conn)
    if pending:
        names = ", ".join(Path(m).name.split(".")[0] for m in pending)
        out.add(
            "file",
            f"made with an older version of bovidaeta; run the migrations {names}"
            " (python -m bovidaeta.validate <file> --migrate does this)",
        )
        return False
    ok = True
    for table, columns in ref.items():
        if table not in present:
            out.add(table, "table is missing")
            ok = False
            continue
        have = _columns(conn, table)
        for col in columns:
            if col not in have:
                out.add(table, f'column "{col}" is missing')
                ok = False
        for col in sorted(have - set(columns)):
            out.add(table, f'unknown column "{col}" is ignored', severity="warning")
    for table in sorted(present - set(ref)):
        out.add(table, "unknown table is ignored", severity="warning")
    return ok


def _rows(conn: sqlite3.Connection, table: str) -> Iterator[sqlite3.Row]:
    cur = conn.execute(f'SELECT rowid AS _rowid, * FROM "{table}"')
    while batch := cur.fetchmany(BATCH):
        yield from batch


def _json_object(value: Any) -> dict | None:
    try:
        parsed = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _check_model_table(
    conn: sqlite3.Connection,
    table: str,
    model: type[BaseModel],
    columns: list[str],
    id_of: Callable[[sqlite3.Row], str],
    out: _Collector,
    json_columns: tuple[str, ...] = (),
) -> int:
    n = 0
    for row in _rows(conn, table):
        n += 1
        data = {k: row[k] for k in columns}  # unknown columns were only warned about
        bad_json = False
        for col in json_columns:
            if data[col] is not None:
                parsed = _json_object(data[col])
                if parsed is None:
                    out.add(table, f"{col}: not a JSON object", id_of(row))
                    bad_json = True
                data[col] = parsed
        if bad_json:
            continue
        try:
            model.model_validate(data)
        except ValidationError as e:
            out.add_validation_error(table, e, id_of(row))
    return n


def _check_cows(conn: sqlite3.Connection, out: _Collector) -> int:
    n = 0
    for row in _rows(conn, "Cows"):
        n += 1
        meta = _json_object(row["metadata"])
        if meta is None:
            out.add("Cows", "metadata: not a JSON object", str(row["animal_id"]))
            continue
        try:
            Cow.model_validate(
                {**meta, "animal_id": row["animal_id"], "herd_id": row["herd_id"]}
            )
        except ValidationError as e:
            out.add_validation_error("Cows", e, str(row["animal_id"]))
    return n


def _check_events(conn: sqlite3.Connection, out: _Collector) -> int:
    n = 0
    for row in _rows(conn, "AnimalEvents"):
        n += 1
        event_id = str(row["event_id"])
        table = f"AnimalEvents ({row['event_type']})"
        meta = _json_object(row["metadata"])
        if meta is None:
            out.add(table, "metadata: not a JSON object", event_id)
            continue
        try:
            event = Event.model_validate(
                {
                    "event_id": row["event_id"],
                    "event_type": row["event_type"],
                    "animal_id": row["animal_id"],
                    # Not stored in SQLite; required by the model, so pass the id.
                    "animal_id_source": str(row["animal_id"]),
                    "datetime": row["datetime"],
                    "study_id": row["study_id"],
                    "metadata": meta,
                }
            )
        except ValidationError as e:
            out.add_validation_error(table, e, event_id)
            continue
        model = METADATA_BY_EVENT_TYPE.get(event.event_type)
        if model is not None:
            try:
                model.model_validate(meta)
            except ValidationError as e:
                out.add_validation_error(table, e, event_id, prefix="metadata")
    return n


# (table, key columns): ids that must be unique.
UNIQUE = [
    ("Herds", ("herd_id",)),
    ("Cows", ("animal_id",)),
    ("AnimalEvents", ("event_id",)),
    ("Studies", ("study_id",)),
    ("StudyAnimals", ("study_id", "animal_id")),
    ("GroupDiets", ("study_id", "study_group")),
    ("StudyDevices", ("study_id", "device_id")),
]

# (table, column, referenced table, referenced column, what it means)
REFERENCES = [
    ("Cows", "herd_id", "Herds", "herd_id", "herd_id is not in Herds"),
    ("AnimalEvents", "animal_id", "Cows", "animal_id", "animal_id is not in Cows"),
    ("AnimalEvents", "study_id", "Studies", "study_id", "study_id is not in Studies"),
    ("StudyAnimals", "study_id", "Studies", "study_id", "study_id is not in Studies"),
    ("StudyAnimals", "animal_id", "Cows", "animal_id", "animal_id is not in Cows"),
    ("GroupDiets", "study_id", "Studies", "study_id", "study_id is not in Studies"),
    (
        "GroupDietIngredients",
        "study_id",
        "Studies",
        "study_id",
        "study_id is not in Studies",
    ),
    (
        "GroupDietNutrients",
        "study_id",
        "Studies",
        "study_id",
        "study_id is not in Studies",
    ),
    ("StudyDevices", "study_id", "Studies", "study_id", "study_id is not in Studies"),
]


def _check_references(conn: sqlite3.Connection, out: _Collector) -> None:
    for table, keys in UNIQUE:
        cols = ", ".join(keys)
        for row in conn.execute(
            f'SELECT {cols}, COUNT(*) FROM "{table}" GROUP BY {cols} HAVING COUNT(*) > 1'
        ):
            example = " / ".join(str(v) for v in tuple(row)[:-1])
            out.add(table, f"{cols} is not unique", example, count=row[-1])
    for table, col, ref_table, ref_col, message in REFERENCES:
        query = (
            f'SELECT DISTINCT t."{col}" FROM "{table}" t'
            f' WHERE t."{col}" IS NOT NULL AND NOT EXISTS'
            f' (SELECT 1 FROM "{ref_table}" r WHERE r."{ref_col}" = t."{col}")'
        )
        missing = [str(r[0]) for r in conn.execute(query)]
        for value in missing:
            out.add(table, message, value)


def validate_sqlite(path: str | Path, *, max_examples: int = 5) -> ValidationReport:
    """Check a bovidaeta SQLite file; see the module docstring for what is checked.

    Never changes the file. Returns a `ValidationReport`; `report.ok` says
    whether the file follows the format, `report.summary()` explains why not.
    """
    path = Path(path)
    report = ValidationReport(str(path))
    out = _Collector(report, max_examples)
    conn = _check_file(path, out)
    if conn is None:
        return report
    try:
        report.format_version = _user_version(conn)
        if report.format_version > FORMAT_VERSION:
            out.add(
                "file",
                f"made with a newer version of bovidaeta (format version"
                f" {report.format_version}) than the one checking it (format version"
                f" {FORMAT_VERSION}); update bovidaeta to check this file",
            )
            return report
        ref = _reference()[0]
        if not _check_tables(conn, ref, out):
            return report
        report.rows["Herds"] = _check_model_table(
            conn, "Herds", Herd, ref["Herds"], lambda r: str(r["herd_id"]), out
        )
        report.rows["Cows"] = _check_cows(conn, out)
        report.rows["AnimalEvents"] = _check_events(conn, out)
        report.rows["Studies"] = _check_model_table(
            conn, "Studies", Study, ref["Studies"], lambda r: str(r["study_id"]), out
        )
        for table, model, json_columns in (
            ("StudyAnimals", StudyAnimal, ()),
            ("GroupDiets", GroupDiet, ()),
            ("GroupDietIngredients", GroupDietIngredient, ()),
            ("GroupDietNutrients", GroupDietNutrient, ()),
            ("StudyDevices", StudyDevice, ("settings",)),
        ):
            report.rows[table] = _check_model_table(
                conn,
                table,
                model,
                ref[table],
                lambda r: f"row {r['_rowid']}",
                out,
                json_columns,
            )
        _check_references(conn, out)
        for table in ("Cows", "AnimalEvents"):
            if report.rows[table] == 0:
                out.add(table, "table is empty", severity="warning")
    finally:
        conn.close()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m bovidaeta.validate",
        description="Check that a SQLite file follows the bovidaeta format.",
    )
    parser.add_argument("file", type=Path)
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="first apply the migrations an older file needs (changes the file)",
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    if args.migrate and args.file.is_file():
        try:
            for name in migrate_sqlite(args.file):
                print(f"applied {name}", file=sys.stderr)
        except sqlite3.DatabaseError:
            pass  # not a usable SQLite file; validation says why
    report = validate_sqlite(args.file)
    print(json.dumps(report.to_dict(), indent=1) if args.json else report.summary())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
