"""Write herds from the Delta tables to per-herd bovidaeta SQLite files.

The reverse of `sqlite_to_delta.py`. The work is done by
`bovidaeta.io.delta_to_sqlite`, which ships in the package, so a Databricks
notebook or job that has run `%pip install bovidaeta` can import it from
there; this file re-exports it and adds a command line, for a Databricks
Python-script task or a shell with Spark:

    python delta_to_sqlite.py bovidaeta.farms /Volumes/bovidaeta/fl/files/run-1
    python delta_to_sqlite.py bovidaeta.farms /Volumes/.../run-1 --herd H1 --herd H2
    python delta_to_sqlite.py bovidaeta.farms /Volumes/.../run-1/all.db --herd H1 --herd H2 --one-file
    python delta_to_sqlite.py bovidaeta.farms --list    # herds and their fields, as JSON

From a notebook:

    from bovidaeta.io.delta_to_sqlite import export_herds, list_herds, write_sqlite

    export_herds("bovidaeta.farms", "/Volumes/bovidaeta/fl/files/run-1", ["H1", "H2"])

The columns of `bovidaeta.privacy.EXCLUDE_COLUMNS` (a farm's address,
coordinates and contact details) are never written.
"""

from __future__ import annotations

import argparse
import json
import sys

from bovidaeta.io.delta_to_sqlite import (
    ExportResult,
    HerdInventory,
    export_herds,
    list_herds,
    write_sqlite,
)

__all__ = [
    "ExportResult",
    "HerdInventory",
    "export_herds",
    "list_herds",
    "main",
    "write_sqlite",
]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="delta_to_sqlite.py", description=__doc__.splitlines()[0]
    )
    p.add_argument("catalog_schema", help="catalog.schema of a bovidaeta dataset")
    p.add_argument(
        "out",
        nargs="?",
        help="folder for one file per herd, or with --one-file the .db file",
    )
    p.add_argument(
        "--herd", action="append", dest="herds", help="a herd to export (repeatable)"
    )
    p.add_argument(
        "--one-file", action="store_true", help="write all the herds to one file"
    )
    p.add_argument("--overwrite", action="store_true", help="replace existing files")
    p.add_argument(
        "--no-validate", action="store_true", help="skip validate_sqlite on each file"
    )
    p.add_argument(
        "--list", action="store_true", help="print the herds and their fields as JSON"
    )
    a = p.parse_args(argv)

    if a.list:
        herds = list_herds(a.catalog_schema, a.herds)
        print(json.dumps([h.to_dict() for h in herds], indent=2))
        return 0
    if not a.out:
        p.error("out is required unless --list is given")

    options = {"overwrite": a.overwrite, "validate": not a.no_validate}
    if a.one_file:
        if not a.herds:
            p.error("--one-file needs at least one --herd")
        results = [write_sqlite(a.catalog_schema, a.out, a.herds, **options)]
    else:
        results = export_herds(a.catalog_schema, a.out, a.herds, **options)
    for r in results:
        counts = ", ".join(f"{n:,} {t}" for t, n in r.rows.items() if n)
        print(f"{r.path}: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
