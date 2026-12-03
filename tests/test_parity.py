"""Lactation numbers anchored on a calving's recorded parity."""

import json
import sqlite3
from datetime import date

import pytest
from pydantic import ValidationError

from bovidaeta import DairyData
from bovidaeta.event_metadata import CalvingMetadata
from bovidaeta.lactation import (
    LACTATION_SCHEMA,
    load_lactation_records,
    load_lactations,
)
from bovidaeta.schemas import read_schema

EVENTS = [
    # E: her 3rd calving was logged before the data starts; later ones carry no parity.
    ("E", "2023-02-01 06:00:00", "Calving", {"parity": 3}),
    ("E", "2024-01-15 06:00:00", "MilkRecording", {"milking_yield": 30.0}),
    ("E", "2024-03-01 06:00:00", "Calving", {}),
    ("E", "2024-03-11 06:00:00", "MilkRecording", {"milking_yield": 40.0}),
    ("E", "2025-03-01 06:00:00", "Calving", {}),
    # F: only her second calving on record has a parity; the first is counted back.
    ("F", "2023-05-01 06:00:00", "Calving", {}),
    ("F", "2024-05-01 06:00:00", "Calving", {"parity": 5}),
    # G: twins, only one row has the parity.
    ("G", "2024-04-01 06:00:00", "Calving", {}),
    ("G", "2024-04-01 06:30:00", "Calving", {"parity": 2}),
    ("G", "2025-04-01 06:00:00", "Calving", {}),
    # H: a missed calving: the recorded parity jumps, and wins from there.
    ("H", "2022-01-01 06:00:00", "Calving", {"parity": 2}),
    ("H", "2023-01-01 06:00:00", "Calving", {}),
    ("H", "2025-01-01 06:00:00", "Calving", {"parity": 5}),
    ("H", "2026-01-01 06:00:00", "Calving", {}),
    # I: a parity that calvings before it contradict: counting back runs below 1.
    ("I", "2022-01-01 06:00:00", "Calving", {}),
    ("I", "2023-01-01 06:00:00", "Calving", {"parity": 1}),
    # J: no parity at all, numbered from her first calving on record.
    ("J", "2024-01-01 06:00:00", "Calving", {}),
    ("J", "2025-01-01 06:00:00", "Calving", {}),
]


@pytest.fixture
def data(tmp_path):
    db = tmp_path / "farm.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(read_schema())
        conn.executemany(
            "INSERT INTO AnimalEvents (event_id, datetime, event_type, animal_id, metadata) VALUES (?, ?, ?, ?, ?)",
            [
                (str(i), dts, kind, cow, json.dumps(m))
                for i, (cow, dts, kind, m) in enumerate(EVENTS)
            ],
        )
    return DairyData.from_sqlite(db)


def numbers(data, cow):
    lactations = load_lactations(data, subset_cows=[cow])
    return lactations.select("lactation_number", "parity_known").rows()


def test_columns(data):
    assert load_lactations(data).columns == list(LACTATION_SCHEMA)


def test_counts_on_from_parity(data):
    assert numbers(data, "E") == [(3, True), (4, True), (5, True)]


def test_counts_back_from_parity(data):
    assert numbers(data, "F") == [(4, True), (5, True)]


def test_twins_share_a_parity(data):
    assert numbers(data, "G") == [(2, True), (3, True)]


def test_recorded_parity_wins(data):
    assert numbers(data, "H") == [(2, True), (3, True), (5, True), (6, True)]


def test_number_below_one_is_unknown(data):
    assert numbers(data, "I") == [(None, True), (1, True)]


def test_without_parity(data):
    assert numbers(data, "J") == [(1, False), (2, False)]


def test_records_carry_the_number(data):
    records = load_lactation_records(data, subset_cows=["E"])
    assert records.select("lactation_number", "calving_date", "dim").rows() == [
        (3, date(2023, 2, 1), 348),
        (4, date(2024, 3, 1), 10),
    ]


def test_parity_must_be_positive():
    assert CalvingMetadata(parity=1).parity == 1
    with pytest.raises(ValidationError):
        CalvingMetadata(parity=0)
