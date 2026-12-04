"""Columns that identify a farm, and so never leave the place they are stored.

The multi-farm Delta tables (`schemas/delta.sql`) keep a herd's address and
the farmer's contact details. Anything derived from them for someone else to
use, such as a per-herd SQLite file handed to a researcher's training code
(`pipelines/delta_to_sqlite.py`) or a dataset export, leaves these out.

Keyed by Delta table name. Import it rather than copying it, so that adding
a column here covers every export at once.
"""

from __future__ import annotations

__all__ = ["EXCLUDE_COLUMNS", "excluded"]

EXCLUDE_COLUMNS: dict[str, frozenset[str]] = {
    "herds": frozenset(
        {
            "email",
            "mobile_phone_number",
            "telephone_number",
            "street",
            "number",
            "latitude",
            "longitude",
            "zip",
            "registration_number",
        }
    ),
}


def excluded(table: str) -> frozenset[str]:
    """The identifying columns of one Delta table (empty if it has none)."""
    return EXCLUDE_COLUMNS.get(table, frozenset())
