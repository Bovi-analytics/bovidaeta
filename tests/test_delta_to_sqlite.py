"""Delta -> per-herd SQLite (`bovidaeta.io.delta_to_sqlite`).

The round trip simulates two farms, loads them into Delta-shaped tables on
a local Spark session (parquet, as in `test_studies.py`; no Delta jars or
Unity Catalog needed), writes them back out per herd and checks the files
against the originals. Those tests need pyspark 4 (for VARIANT) and are
skipped without it.
"""

import json
import random
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest

from bovidaeta import DairyData
from bovidaeta.io.delta_to_sqlite import (
    HerdInventory,
    export_herds,
    list_herds,
    write_sqlite,
)
from bovidaeta.privacy import EXCLUDE_COLUMNS, excluded
from bovidaeta.schemas import DELTA_SCHEMA, read_schema
from bovidaeta.simulation import Farm, SimConfig
from bovidaeta.validate import validate_sqlite

IDENTIFYING = {
    "email": "farmer@example.com",
    "mobile_phone_number": "+1 555 0100",
    "telephone_number": "+1 555 0101",
    "street": "Farm Road",
    "number": "12",
    "zip": "14850",
    "registration_number": "UBN-123",
    "latitude": 42.44,
    "longitude": -76.5,
}
STUDY = "33333333-3333-3333-3333-333333333333"


# --- no Spark needed ------------------------------------------------------


def test_exclude_columns_cover_herd_contact_and_location():
    assert EXCLUDE_COLUMNS["herds"] == set(IDENTIFYING)
    assert excluded("cows") == frozenset()


def test_inventory_missing():
    inv = HerdInventory(
        "h",
        n_cows=3,
        n_events=5,
        events={"MilkRecording": 4, "Calving": 1},
        event_fields={"MilkRecording": {"milking_yield": 4, "scc": 0}},
        cow_fields={"birth_date": 3, "breed": 0},
    )
    assert inv.has(["MilkRecording", "Calving"])
    assert inv.has({"MilkRecording": ["milking_yield"]}, cow_fields=["birth_date"])
    assert inv.missing({"MilkRecording": ["milking_yield", "scc"]}) == {
        "MilkRecording": ["scc"]
    }
    assert inv.missing(["Diagnosis"], cow_fields=["breed"]) == {
        "Diagnosis": ["Diagnosis"],
        "cows": ["breed"],
    }
    assert inv.missing(["Calving"], min_count=2) == {"Calving": ["Calving"]}


# --- Spark ----------------------------------------------------------------


def _spark_statements(sql: str) -> list[str]:
    """Databricks DDL rewritten for plain local Spark (see test_studies.py)."""
    text = "\n".join(line.split("--")[0] for line in sql.splitlines())
    out = []
    for stmt in text.split(";"):
        stmt = stmt.strip()
        if not stmt or re.match(r"(USE|CREATE SCHEMA|CREATE OR REPLACE VIEW)\b", stmt):
            continue
        stmt = re.sub(r",\s*CONSTRAINT [^\n]*", "", stmt)
        stmt = re.sub(r"GENERATED ALWAYS AS \(YEAR\(datetime\)\)", "", stmt)
        stmt = stmt.replace("USING DELTA", "USING PARQUET")
        out.append(stmt)
    return out


@pytest.fixture(scope="module")
def spark(tmp_path_factory):
    pyspark = pytest.importorskip("pyspark")
    if int(pyspark.__version__.split(".")[0]) < 4:
        pytest.skip("needs pyspark 4 for VARIANT")
    from pyspark.sql import SparkSession

    session = (
        SparkSession.builder.master("local[1]")
        .appName("bovidaeta-delta-to-sqlite")
        .config("spark.sql.warehouse.dir", str(tmp_path_factory.mktemp("warehouse")))
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.ui.enabled", "false")
        .getOrCreate()
    )
    yield session
    session.stop()


@pytest.fixture(scope="module")
def farms(tmp_path_factory) -> list[Path]:
    """Two simulated farms, one herd each."""
    random.seed(7)
    out = []
    for i in range(2):
        db = tmp_path_factory.mktemp("farms") / f"dairy_farm_{i}.db"
        conf = SimConfig(
            target_herd_size=10, sim_years=0.2, sim_end_date=date(2024, 6, 30)
        )
        Farm(conf, db_path=db, overwrite=True).run_simulation()
        out.append(db)
    return out


def _herd_id(db: Path) -> str:
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT herd_id FROM Herds").fetchone()[0]


def _load(spark, schema: str, db: Path) -> None:
    """What pipelines/sqlite_to_delta.py does, for one file."""
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    herd = dict(conn.execute("SELECT * FROM Herds").fetchone())
    herd |= IDENTIFYING  # what a real farm row carries, to check it stays behind
    herd_schema = spark.table(f"{schema}.herds").schema
    spark.createDataFrame(
        [{f.name: herd.get(f.name) for f in herd_schema}], schema=herd_schema
    ).write.insertInto(f"{schema}.herds")

    cow_schema = spark.table(f"{schema}.cows").schema
    cows = []
    for row in conn.execute("SELECT * FROM Cows"):
        meta = json.loads(row["metadata"])
        cow = {f.name: meta.get(f.name) for f in cow_schema}
        cow |= {"animal_id": row["animal_id"], "herd_id": row["herd_id"]}
        for key in ("birth_date", "exit_date"):
            cow[key] = cow[key] and date.fromisoformat(cow[key])
        cows.append(cow)
    spark.createDataFrame(cows, schema=cow_schema).write.insertInto(f"{schema}.cows")

    events = [
        dict(r)
        for r in conn.execute(
            "SELECT event_id, animal_id, event_type, datetime, metadata, study_id"
            " FROM AnimalEvents"
        )
    ]
    spark.createDataFrame(
        events,
        "event_id STRING, animal_id STRING, event_type STRING, datetime STRING,"
        " metadata STRING, study_id STRING",
    ).createOrReplaceTempView("new_events")
    spark.sql(
        f"INSERT INTO {schema}.animal_events"
        " (event_id, animal_id, event_type, datetime, event_year, metadata, study_id)"
        " SELECT event_id, animal_id, event_type, to_timestamp(datetime),"
        " year(to_timestamp(datetime)), parse_json(metadata), study_id FROM new_events"
    )
    conn.close()


@pytest.fixture(scope="module")
def delta(spark, farms) -> str:
    spark.sql("DROP DATABASE IF EXISTS sim CASCADE")
    spark.sql("CREATE DATABASE sim")
    spark.catalog.setCurrentDatabase("sim")
    for stmt in _spark_statements(read_schema(DELTA_SCHEMA)):
        spark.sql(stmt)
    for db in farms:
        _load(spark, "spark_catalog.sim", db)
    return "spark_catalog.sim"


def _counts(db: Path) -> dict[str, int]:
    with sqlite3.connect(db) as conn:
        return {
            t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("Herds", "Cows", "AnimalEvents")
        }


def _events(db: Path) -> dict[str, tuple]:
    with sqlite3.connect(db) as conn:
        return {
            r[0]: (datetime.fromisoformat(r[1]), r[2], r[3], json.loads(r[4]), r[5])
            for r in conn.execute(
                "SELECT event_id, datetime, event_type, animal_id, metadata, study_id"
                " FROM AnimalEvents"
            )
        }


def test_round_trip_per_herd(spark, delta, farms, tmp_path):
    results = export_herds(delta, tmp_path, spark=spark)
    assert sorted(r.herd_ids[0] for r in results) == sorted(map(_herd_id, farms))

    for original in farms:
        herd_id = _herd_id(original)
        path = tmp_path / f"dairy_farm_{herd_id}.db"
        result = next(r for r in results if r.path == path)
        assert result.report is not None and result.report.ok
        assert validate_sqlite(path).ok

        assert _counts(path) == _counts(original)
        assert {t: result.rows[t] for t in _counts(path)} == _counts(original)
        assert _events(path) == _events(original)

        data = DairyData.from_sqlite(path)
        assert data.load_events().height == _counts(original)["AnimalEvents"]
        assert data.load_cows().height == _counts(original)["Cows"]
        assert data.load_herds()["herd_id"].to_list() == [herd_id]

        with sqlite3.connect(path) as conn:
            conn.row_factory = sqlite3.Row
            herd = dict(conn.execute("SELECT * FROM Herds").fetchone())
            cow = json.loads(conn.execute("SELECT metadata FROM Cows").fetchone()[0])
        assert herd["latitude"] is None and herd["longitude"] is None
        assert herd["country_code"] == "NL"
        assert "exit_date" in cow  # required by Cow, even when null


def test_one_file_for_several_herds(spark, delta, farms, tmp_path):
    herd_ids = [_herd_id(db) for db in farms]
    path = tmp_path / "both.db"
    write_sqlite(delta, path, herd_ids, spark=spark)
    expected = [_counts(db) for db in farms]
    assert _counts(path) == {t: sum(c[t] for c in expected) for t in expected[0]}
    assert validate_sqlite(path).ok

    with pytest.raises(FileExistsError):
        write_sqlite(delta, path, herd_ids, spark=spark)
    write_sqlite(delta, path, herd_ids[:1], spark=spark, overwrite=True)
    assert _counts(path) == expected[0]


def test_unknown_herd(spark, delta, tmp_path):
    with pytest.raises(ValueError, match="no-such-herd"):
        write_sqlite(delta, tmp_path / "x.db", ["no-such-herd"], spark=spark)
    assert not (tmp_path / "x.db").exists()


def test_list_herds(spark, delta, farms):
    herds = list_herds(delta, spark=spark)
    assert [h.herd_id for h in herds] == sorted(map(_herd_id, farms))
    for inv in herds:
        original = next(db for db in farms if _herd_id(db) == inv.herd_id)
        with sqlite3.connect(original) as conn:
            by_type = dict(
                conn.execute(
                    "SELECT event_type, count(*) FROM AnimalEvents GROUP BY 1"
                ).fetchall()
            )
            yields = conn.execute(
                "SELECT count(json_extract(metadata, '$.milking_yield'))"
                " FROM AnimalEvents WHERE event_type = 'MilkRecording'"
            ).fetchone()[0]
            calvings_with_ease = conn.execute(
                "SELECT count(json_extract(metadata, '$.calving_ease_type'))"
                " FROM AnimalEvents WHERE event_type = 'Calving'"
            ).fetchone()[0]
        assert inv.events == by_type
        assert inv.n_events == sum(by_type.values())
        assert inv.n_cows == _counts(original)["Cows"]
        assert inv.cow_fields["birth_date"] == inv.n_cows
        assert inv.event_fields["MilkRecording"]["milking_yield"] == yields
        # Null in every row: not counted.
        assert (
            inv.event_fields["Calving"].get("calving_ease_type", 0)
            == calvings_with_ease
        )
        assert inv.has({"MilkRecording": ["milking_yield"]}, cow_fields=["birth_date"])

    one = list_herds(delta, [herds[0].herd_id], spark=spark)
    assert one == [herds[0]]


@pytest.fixture
def moved(spark, delta, farms) -> str:
    """A copy of the schema where one cow of herd 0 also appears in herd 1,
    and some of its events were recorded by a study."""
    a, b = (_herd_id(db) for db in farms)
    spark.sql("DROP DATABASE IF EXISTS moved CASCADE")
    spark.sql("CREATE DATABASE moved")
    spark.catalog.setCurrentDatabase("moved")
    for stmt in _spark_statements(read_schema(DELTA_SCHEMA)):
        spark.sql(stmt)
    for table in ("herds", "cows"):
        spark.sql(f"INSERT INTO moved.{table} SELECT * FROM {delta}.{table}")
    cow = spark.sql(
        f"SELECT animal_id FROM {delta}.cows WHERE herd_id = '{a}' ORDER BY animal_id"
    ).first()[0]
    spark.sql(
        "INSERT INTO moved.cows (animal_id, herd_id, gender, exit_date)"
        f" SELECT animal_id, '{b}', gender, exit_date FROM {delta}.cows"
        f" WHERE animal_id = '{cow}'"
    )
    spark.sql(
        "INSERT INTO moved.animal_events"
        " (event_id, animal_id, event_type, datetime, event_year, metadata, study_id)"
        " SELECT event_id, animal_id, event_type,"
        f" datetime, event_year, metadata, CASE WHEN animal_id = '{cow}'"
        f" AND event_type = 'MilkRecording' THEN '{STUDY}' END FROM {delta}.animal_events"
    )
    spark.sql(
        "INSERT INTO moved.studies (study_id, project, name, open_data)"
        f" VALUES ('{STUDY}', 'TEST', 'Moved cow', true)"
    )
    spark.sql(
        "INSERT INTO moved.study_animals (study_id, animal_id, study_group)"
        f" VALUES ('{STUDY}', '{cow}', 'control')"
    )
    return cow


def test_moved_cow_and_study(spark, moved, farms, tmp_path):
    a, b = (_herd_id(db) for db in farms)
    cow = moved
    a_events = sum(1 for e in _events(farms[0]).values() if e[2] == cow)

    path = write_sqlite("spark_catalog.moved", tmp_path / "b.db", [b], spark=spark)
    report = validate_sqlite(path.path)
    assert report.ok, report.summary()
    rows = path.rows
    assert rows["Cows"] == _counts(farms[1])["Cows"] + 1
    assert rows["AnimalEvents"] == _counts(farms[1])["AnimalEvents"] + a_events
    assert rows["Studies"] == 1 and rows["StudyAnimals"] == 1

    # Both herds in one file: the cow once, its events once.
    both = write_sqlite("spark_catalog.moved", tmp_path / "ab.db", [a, b], spark=spark)
    assert both.rows["Cows"] == sum(_counts(db)["Cows"] for db in farms)
    assert both.rows["AnimalEvents"] == sum(_counts(db)["AnimalEvents"] for db in farms)
    with sqlite3.connect(both.path) as conn:
        assert conn.execute(
            "SELECT herd_id FROM Cows WHERE animal_id = ?", (cow,)
        ).fetchone() == (a,)
    assert validate_sqlite(both.path).ok


def test_columns_outside_the_format_stay_behind(spark, delta, farms, tmp_path):
    """Lineage columns a conversion pipeline adds to `cows` don't end up in the file."""
    spark.sql("DROP DATABASE IF EXISTS lineage CASCADE")
    spark.sql("CREATE DATABASE lineage")
    for table in ("herds", "animal_events", "studies", "study_animals"):
        spark.sql(f"CREATE TABLE lineage.{table} AS SELECT * FROM {delta}.{table}")
    spark.sql(
        "CREATE TABLE lineage.cows AS SELECT *, 'mapper.py' AS _source,"
        f" current_timestamp() AS _converted_at FROM {delta}.cows"
    )

    herd = _herd_id(farms[0])
    (inv,) = list_herds("spark_catalog.lineage", [herd], spark=spark)
    assert "_source" not in inv.cow_fields
    out = write_sqlite("spark_catalog.lineage", tmp_path / "l.db", [herd], spark=spark)
    assert validate_sqlite(out.path).ok
    with sqlite3.connect(out.path) as conn:
        meta = json.loads(
            conn.execute("SELECT metadata FROM Cows LIMIT 1").fetchone()[0]
        )
    assert not any(k.startswith("_") for k in meta)
