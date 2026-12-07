"""Write herds from the multi-farm Delta tables back to bovidaeta SQLite files.

The reverse of `pipelines/sqlite_to_delta.py`: a file written here holds
the herds asked for in the format of `schemas/sqlite.sql`, so it opens
with `DairyData.from_sqlite(...)` exactly like a farm's own database, and
passes `bovidaeta.validate.validate_sqlite`. It is how data reaches code
that is meant to run on a farm (a federated-learning client, say) while it
is still being run in the cloud.

    from bovidaeta.io.delta_to_sqlite import export_herds, list_herds

    herds = list_herds("bovidaeta.farms")
    wanted = [h.herd_id for h in herds if h.has({"MilkRecording": ["milking_yield"]})]
    export_herds("bovidaeta.farms", "/Volumes/bovidaeta/fl/files/run-1", wanted)

Herd membership goes through `cows`, as in `DairyData.from_delta`:
`animal_events` has no herd column, so a herd's events are those of its
cows. A cow that moved between two exported herds takes all its events
into both files.

What leaves out:

* The columns of `bovidaeta.privacy.EXCLUDE_COLUMNS` (the farm's address,
  coordinates and contact details). They are never read.
* Delta columns that `sqlite.sql` has no place for (most of `herds`).

Study rows come along only where they touch the herd: the studies its
events or animals are in, those studies' diet and device tables, and the
`study_animals` rows of its own animals. Farm data has none.

Needs Spark 4 / DBR 15.3+ (for VARIANT). A file is built on local disk and
then copied to its destination, since SQLite cannot write a database in
place on a Unity Catalog Volume.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..cow import Cow
from ..privacy import excluded
from ..schemas import SQLITE_SCHEMA, read_schema
from .base import STUDY_DETAIL_TABLES
from .delta import _DeltaBackend

if TYPE_CHECKING:  # pragma: no cover
    from pyspark.sql import SparkSession

    from ..validate import ValidationReport

__all__ = [
    "ExportResult",
    "HerdInventory",
    "export_herds",
    "list_herds",
    "write_sqlite",
]

# Delta table -> SQLite table.
SQLITE_TABLES: dict[str, str] = {
    "herds": "Herds",
    "cows": "Cows",
    "animal_events": "AnimalEvents",
    "studies": "Studies",
    "study_animals": "StudyAnimals",
    **{delta: sqlite for delta, (sqlite, _) in STUDY_DETAIL_TABLES.items()},
}

# Cow columns kept as columns in SQLite; the rest go into its JSON metadata.
_COW_KEYS = ("animal_id", "herd_id")
# Fields a Cow must have even when null (`exit_date` has no default).
_COW_REQUIRED = frozenset(
    name for name, f in Cow.model_fields.items() if f.is_required()
)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_BATCH = 50_000
_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")


# --- which herds have what ------------------------------------------------


@dataclass
class HerdInventory:
    """What one herd in a Delta schema holds, as counts of non-null values.

    Attributes:
        herd_id: The herd.
        n_cows: Its rows in `cows`.
        n_events: Events of those cows.
        events: Event type -> number of events.
        event_fields: Event type -> metadata key -> events where it is not null.
        cow_fields: Cow column -> cows where it is not null (identifying
            columns are not counted).
    """

    herd_id: str
    n_cows: int = 0
    n_events: int = 0
    events: dict[str, int] = field(default_factory=dict)
    event_fields: dict[str, dict[str, int]] = field(default_factory=dict)
    cow_fields: dict[str, int] = field(default_factory=dict)

    def missing(
        self,
        events: Mapping[str, Iterable[str]] | Iterable[str] = (),
        cow_fields: Iterable[str] = (),
        min_count: int = 1,
    ) -> dict[str, list[str]]:
        """What this herd lacks of a requirement; empty when it has it all.

        Args:
            events: Event types needed, or `{event_type: [metadata keys]}`
                to also need those keys set on at least `min_count` events.
            cow_fields: Cow columns needed (e.g. `"birth_date"`).
            min_count: Rows each must have.

        Returns:
            `{event_type: [missing keys]}`, with the type itself listed as a
            key when there are too few events of it, and `"cows"` for
            missing cow columns.
        """
        if not isinstance(events, Mapping):
            events = {e: () for e in events}
        out: dict[str, list[str]] = {}
        for event_type, keys in events.items():
            event_type = getattr(event_type, "value", event_type)
            lacking = []
            if self.events.get(event_type, 0) < min_count:
                lacking.append(event_type)
            fields = self.event_fields.get(event_type, {})
            lacking += [k for k in keys if fields.get(k, 0) < min_count]
            if lacking:
                out[event_type] = lacking
        lacking = [c for c in cow_fields if self.cow_fields.get(c, 0) < min_count]
        if lacking:
            out["cows"] = lacking
        return out

    def has(
        self,
        events: Mapping[str, Iterable[str]] | Iterable[str] = (),
        cow_fields: Iterable[str] = (),
        min_count: int = 1,
    ) -> bool:
        """Whether this herd meets a requirement; see `missing`."""
        return not self.missing(events, cow_fields, min_count)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def list_herds(
    catalog_schema: str,
    herd_ids: Iterable[str] | None = None,
    *,
    spark: SparkSession | None = None,
) -> list[HerdInventory]:
    """List the herds of a Delta schema with the events and fields each has.

    Every herd in `herds` is listed, including one without cows. Counts
    come from three aggregate queries over the whole schema (or the herds
    given), so this is cheap next to exporting.

    Args:
        catalog_schema: `catalog.schema` of a bovidaeta Delta dataset.
        herd_ids: Only these herds. Default: all.
        spark: Session to use; default the active one.
    """
    backend = _DeltaBackend(catalog_schema, spark)
    herd_ids = _ids(herd_ids)
    args: dict[str, Any] = {}
    where = f"WHERE {_in(herd_ids, args)}" if herd_ids else ""
    t = backend._table

    out = {
        row.herd_id: HerdInventory(row.herd_id)
        for row in backend.spark.sql(
            f"SELECT herd_id FROM {t('herds')} {where} ORDER BY herd_id", args=args
        ).collect()
    }

    cow_cols = [
        c
        for c in backend.spark.table(t("cows")).columns
        if c in Cow.model_fields and c not in _COW_KEYS and c not in excluded("cows")
    ]
    counts = ", ".join(f"count({c}) AS {c}" for c in cow_cols)
    for row in backend.spark.sql(
        f"SELECT herd_id, count(*) AS n_cows{', ' + counts if counts else ''}"
        f" FROM {t('cows')} {where} GROUP BY herd_id",
        args=args,
    ).collect():
        inv = out.setdefault(row.herd_id, HerdInventory(row.herd_id))
        inv.n_cows = row.n_cows
        inv.cow_fields = {c: row[c] for c in cow_cols}

    herd_cows = f"(SELECT animal_id, herd_id FROM {t('cows')} {where})"
    for row in backend.spark.sql(
        f"SELECT c.herd_id, e.event_type, count(*) AS n"
        f" FROM {t('animal_events')} e JOIN {herd_cows} c ON e.animal_id = c.animal_id"
        " GROUP BY c.herd_id, e.event_type",
        args=args,
    ).collect():
        inv = out[row.herd_id]
        inv.events[row.event_type] = row.n
        inv.n_events += row.n

    for row in backend.spark.sql(
        f"SELECT c.herd_id, e.event_type, f.key, count(*) AS n"
        f" FROM {t('animal_events')} e JOIN {herd_cows} c ON e.animal_id = c.animal_id,"
        " LATERAL variant_explode(e.metadata) f"
        " WHERE NOT is_variant_null(f.value)"
        " GROUP BY c.herd_id, e.event_type, f.key",
        args=args,
    ).collect():
        out[row.herd_id].event_fields.setdefault(row.event_type, {})[row.key] = row.n

    for inv in out.values():
        inv.events = dict(sorted(inv.events.items()))
        inv.event_fields = {
            k: dict(sorted(v.items())) for k, v in sorted(inv.event_fields.items())
        }
    return [out[h] for h in sorted(out)]


# --- writing files --------------------------------------------------------


@dataclass
class ExportResult:
    """One SQLite file written by `write_sqlite` / `export_herds`.

    Attributes:
        path: Where it was written.
        herd_ids: The herds in it.
        rows: Rows written per SQLite table.
        report: The `validate_sqlite` report, when validated.
    """

    path: Path
    herd_ids: list[str]
    rows: dict[str, int]
    report: ValidationReport | None = None


def write_sqlite(
    catalog_schema: str,
    path: str | Path,
    herd_ids: Iterable[str],
    *,
    spark: SparkSession | None = None,
    overwrite: bool = False,
    validate: bool = True,
) -> ExportResult:
    """Write the given herds of a Delta schema to one bovidaeta SQLite file.

    Args:
        catalog_schema: `catalog.schema` of a bovidaeta Delta dataset.
        path: The `.db` file to write, e.g. on a Volume.
        herd_ids: The herds to put in it, at least one.
        spark: Session to use; default the active one.
        overwrite: Replace an existing file. Otherwise one is an error.
        validate: Run `validate_sqlite` on the file before it is copied to
            `path`, and raise if it fails. Checks every row with the
            package's models, so it costs roughly as long as the export.

    Raises:
        ValueError: a herd is not in `herds`, has no `source_id` (SQLite
            requires one), or the file fails validation.
        FileExistsError: `path` exists and `overwrite` is false.
    """
    herd_ids = _ids(herd_ids)
    if not herd_ids:
        raise ValueError("herd_ids is empty: name at least one herd to export")
    path = Path(path)
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} exists; pass overwrite=True to replace it")
    backend = _DeltaBackend(catalog_schema, spark)

    with tempfile.TemporaryDirectory(prefix="bovidaeta-") as tmp:
        local = Path(tmp) / "export.db"
        conn = sqlite3.connect(local)
        try:
            conn.executescript(read_schema(SQLITE_SCHEMA))
            # A scratch file: nothing to recover if this process dies.
            conn.execute("PRAGMA journal_mode = OFF")
            conn.execute("PRAGMA synchronous = OFF")
            rows = _write(conn, backend, herd_ids)
            conn.commit()
        finally:
            conn.close()

        report = None
        if validate:
            from ..validate import validate_sqlite

            report = validate_sqlite(local)
            report.path = str(path)
            if not report.ok:
                raise ValueError(
                    f"export of herds {herd_ids} fails validation:\n{report.summary()}"
                )

        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(local, path)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    return ExportResult(path, herd_ids, rows, report)


def export_herds(
    catalog_schema: str,
    out_dir: str | Path,
    herd_ids: Iterable[str] | None = None,
    *,
    spark: SparkSession | None = None,
    overwrite: bool = False,
    validate: bool = True,
) -> list[ExportResult]:
    """Write each herd of a Delta schema to its own `dairy_farm_<herd_id>.db`.

    The file names are the ones `pipelines/sqlite_to_delta.py` picks up, so
    a folder written here can be loaded straight back.

    Args:
        catalog_schema: `catalog.schema` of a bovidaeta Delta dataset.
        out_dir: Folder for the files, e.g. on a Volume.
        herd_ids: The herds to export. Default: every herd in `herds`.
        spark, overwrite, validate: As for `write_sqlite`.
    """
    backend = _DeltaBackend(catalog_schema, spark)
    herd_ids = _ids(herd_ids)
    if herd_ids is None:
        herd_ids = [
            row.herd_id
            for row in backend.spark.sql(
                f"SELECT herd_id FROM {backend._table('herds')} ORDER BY herd_id"
            ).collect()
        ]
    for herd_id in herd_ids:
        if not _SAFE_NAME.fullmatch(herd_id):
            raise ValueError(f"herd_id {herd_id!r} can't be used in a file name")
    return [
        write_sqlite(
            catalog_schema,
            Path(out_dir) / f"dairy_farm_{herd_id}.db",
            [herd_id],
            spark=backend.spark,
            overwrite=overwrite,
            validate=validate,
        )
        for herd_id in herd_ids
    ]


# --- internals ------------------------------------------------------------


def _ids(values: Iterable[str] | None) -> list[str] | None:
    if values is None:
        return None
    if isinstance(values, str):
        values = [values]
    return list(dict.fromkeys(str(v) for v in values))


def _in(herd_ids: list[str], args: dict[str, Any], column: str = "herd_id") -> str:
    return _DeltaBackend._in_clause(column, herd_ids, "herd", args)


def _sqlite_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def _insert(
    conn: sqlite3.Connection, table: str, columns: list[str], rows: Iterable[tuple]
) -> int:
    query = (
        f'INSERT INTO "{table}" ({", ".join(columns)})'
        f" VALUES ({', '.join('?' * len(columns))})"
    )
    n = 0
    batch: list[tuple] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= _BATCH:
            conn.executemany(query, batch)
            n += len(batch)
            batch.clear()
    conn.executemany(query, batch)
    return n + len(batch)


def _sqlite_value(value: Any) -> Any:
    """A Spark value as SQLite stores it: dates as ISO text, booleans 0/1."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _json_value(value: Any) -> Any:
    """A Spark value as the JSON of a SQLite metadata column."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, list):
        return [_json_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _json_value(v) for k, v in value.items()}
    return value


def _write(
    conn: sqlite3.Connection, backend: _DeltaBackend, herd_ids: list[str]
) -> dict[str, int]:
    import json

    spark, t = backend.spark, backend._table
    rows: dict[str, int] = {}

    # Herds: only the columns both stores have, minus the identifying ones,
    # which are not even selected.
    columns = [
        c
        for c in _sqlite_columns(conn, "Herds")
        if c in spark.table(t("herds")).columns and c not in excluded("herds")
    ]
    args: dict[str, Any] = {}
    herds = spark.sql(
        f"SELECT {', '.join(columns)} FROM {t('herds')} WHERE {_in(herd_ids, args)}",
        args=args,
    ).collect()
    found = {r.herd_id for r in herds}
    if unknown := [h for h in herd_ids if h not in found]:
        raise ValueError(f"herds not in {t('herds')}: {', '.join(unknown)}")
    if no_source := [r.herd_id for r in herds if r.source_id is None]:
        raise ValueError(
            f"herds without a source_id, which a SQLite file requires: {', '.join(no_source)}"
        )
    rows["Herds"] = _insert(
        conn,
        "Herds",
        columns,
        (tuple(_sqlite_value(r[c]) for c in columns) for r in herds),
    )

    # Cows: typed columns in Delta, a JSON blob in SQLite. One row per animal,
    # so a cow in two of the herds keeps the row of the first one listed.
    # Only fields of `Cow`: a pipeline may add its own columns (lineage such as
    # `_source`), which the SQLite format has no place for.
    cow_cols = [
        c
        for c in spark.table(t("cows")).columns
        if c in Cow.model_fields and c not in excluded("cows")
    ]
    args = {}
    cow_rows = spark.sql(
        f"SELECT {', '.join(cow_cols)} FROM {t('cows')} WHERE {_in(herd_ids, args)}",
        args=args,
    ).collect()
    order = {h: i for i, h in enumerate(herd_ids)}
    cow_rows.sort(key=lambda r: order[r.herd_id])
    seen: set[str] = set()

    def cows() -> Iterator[tuple]:
        for r in cow_rows:
            if r.animal_id in seen:
                continue
            seen.add(r.animal_id)
            d = r.asDict(recursive=True)
            meta = {
                k: _json_value(v)
                for k, v in d.items()
                if k not in _COW_KEYS and (v is not None or k in _COW_REQUIRED)
            }
            yield r.animal_id, r.herd_id, json.dumps(meta)

    rows["Cows"] = _insert(conn, "Cows", ["animal_id", "herd_id", "metadata"], cows())

    # Events of those cows. VARIANT metadata comes out as JSON text, and the
    # timestamp as microseconds, so the text written doesn't depend on the
    # session or driver time zone.
    args = {}
    herd_animals = f"SELECT animal_id FROM {t('cows')} WHERE {_in(herd_ids, args)}"
    events = spark.sql(
        "SELECT event_id, unix_micros(datetime) AS us, event_type, animal_id,"
        " coalesce(to_json(metadata), '{}') AS metadata, study_id"
        f" FROM {t('animal_events')} WHERE animal_id IN ({herd_animals})",
        args=args,
    )
    rows["AnimalEvents"] = _insert(
        conn,
        "AnimalEvents",
        ["event_id", "datetime", "event_type", "animal_id", "metadata", "study_id"],
        (
            (
                r.event_id,
                (_EPOCH + timedelta(microseconds=r.us)).isoformat(),
                r.event_type,
                r.animal_id,
                r.metadata,
                r.study_id,
            )
            for r in events.toLocalIterator()
        ),
    )

    rows |= _write_studies(conn, backend, herd_animals, args)
    return {table: rows.get(table, 0) for table in SQLITE_TABLES.values()}


def _write_studies(
    conn: sqlite3.Connection,
    backend: _DeltaBackend,
    herd_animals: str,
    args: dict[str, Any],
) -> dict[str, int]:
    """The study rows that touch these animals; nothing for farm data."""
    spark, t = backend.spark, backend._table
    study_ids = sorted(
        r.study_id
        for r in spark.sql(
            f"SELECT study_id FROM {t('animal_events')}"
            f" WHERE study_id IS NOT NULL AND animal_id IN ({herd_animals})"
            f" UNION SELECT study_id FROM {t('study_animals')}"
            f" WHERE animal_id IN ({herd_animals})",
            args=args,
        ).collect()
    )
    if not study_ids:
        return {}

    def copy(delta: str, where: str, where_args: dict[str, Any]) -> int:
        table = SQLITE_TABLES[delta]
        delta_cols = set(spark.table(t(delta)).columns)
        columns = [
            c
            for c in _sqlite_columns(conn, table)
            if c in delta_cols and c not in excluded(delta)
        ]
        select = ", ".join(
            f"to_json({c}) AS {c}" if c == "settings" else c for c in columns
        )
        result = spark.sql(
            f"SELECT {select} FROM {t(delta)} WHERE {where}", args=where_args
        )
        # A study's open_data is NOT NULL in SQLite; unknown means not open.
        defaults = {"open_data": 0} if delta == "studies" else {}
        return _insert(
            conn,
            table,
            columns,
            (
                tuple(
                    _sqlite_value(r[c] if r[c] is not None else defaults.get(c))
                    for c in columns
                )
                for r in result.toLocalIterator()
            ),
        )

    study_args: dict[str, Any] = {}
    by_study = _DeltaBackend._in_clause("study_id", study_ids, "study", study_args)
    out = {"Studies": copy("studies", by_study, study_args)}
    out["StudyAnimals"] = copy("study_animals", f"animal_id IN ({herd_animals})", args)
    for delta in STUDY_DETAIL_TABLES:
        out[SQLITE_TABLES[delta]] = copy(delta, by_study, study_args)
    return out
