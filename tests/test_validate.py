"""`bovidaeta.validate`: a valid file passes, and each kind of broken file is explained."""

import json
import random
import re
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from bovidaeta import ALL_METADATA, EventType
from bovidaeta.event_metadata import (
    METADATA_BY_EVENT_TYPE,
    DiagnosisSampleMetadata,
    DiseaseMetadata,
    EventMetadataModel,
)
from bovidaeta.schemas import SQLITE_SCHEMA, read_schema
from bovidaeta.schemas import __file__ as schemas_init
from bovidaeta.simulation.main import Farm, SimConfig
from bovidaeta.validate import (
    FORMAT_VERSION,
    MIGRATIONS,
    main,
    migrate_sqlite,
    validate_sqlite,
)

HERD = "44444444-4444-4444-4444-444444444444"
COW = "33333333-3333-3333-3333-333333333333"
STUDY = "11111111-1111-1111-1111-111111111111"
EV1 = "aaaaaaaa-0000-0000-0000-000000000001"
EV2 = "aaaaaaaa-0000-0000-0000-000000000002"
EV3 = "aaaaaaaa-0000-0000-0000-000000000003"

COW_META = {
    "gender": "female",
    "birth_date": "2020-03-14",
    "exit_date": None,
    "animal_farm_number": 12,
    "breed": [{"breed_code": "HOL", "proportion": 1.0}],
}


def make_db(tmp_path, name="farm.db"):
    """A small file that follows the format: one herd, cow and study, three events."""
    path = tmp_path / name
    conn = sqlite3.connect(path)
    conn.executescript(read_schema(SQLITE_SCHEMA))
    conn.execute(
        "INSERT INTO Herds (herd_id, source_id, country_code) VALUES (?, 1, 'NL')",
        (HERD,),
    )
    conn.execute("INSERT INTO Cows VALUES (?, ?, ?)", (COW, HERD, json.dumps(COW_META)))
    milk = json.dumps({"milking_yield": 31.5, "fat_percentage": 4.1})
    conn.executemany(
        "INSERT INTO AnimalEvents (event_id, datetime, event_type, animal_id, metadata, study_id)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [
            (EV1, "2024-05-01T06:00:00+00:00", "MilkRecording", COW, milk, None),
            (EV2, "2024-05-02T06:00:00+00:00", "MilkRecording", COW, milk, None),
            (EV3, "2024-05-03T10:00:00+00:00", "Heat", COW, "{}", STUDY),
        ],
    )
    conn.execute(
        "INSERT INTO Studies (study_id, name, start_date, open_data) VALUES (?, 'Trial', '2024-01-01', 1)",
        (STUDY,),
    )
    conn.execute(
        "INSERT INTO StudyAnimals VALUES (?, ?, 'control', NULL)", (STUDY, COW)
    )
    conn.execute("INSERT INTO GroupDiets VALUES (?, 'control', 60, 40)", (STUDY,))
    conn.execute(
        "INSERT INTO StudyDevices VALUES (?, 'GF-1', 'greenfeed', ?)",
        (STUDY, json.dumps({"bait": "pellets"})),
    )
    conn.commit()
    conn.close()
    return path


def run(path, sql, *params):
    conn = sqlite3.connect(path)
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def messages(report):
    return [f"{p.table}: {p.message}" for p in report.errors]


# --- files that pass ----------------------------------------------------------


def test_valid_file_passes(tmp_path):
    report = validate_sqlite(make_db(tmp_path))
    assert report.ok, report.summary()
    assert report.problems == []
    assert report.rows["Cows"] == 1
    assert report.rows["AnimalEvents"] == 3
    assert "1 herd, 1 cow, 3 events" in report.summary()


def test_simulated_farm_passes(tmp_path):
    random.seed(7)
    conf = SimConfig(target_herd_size=30, sim_years=0.3, sim_end_date=date(2025, 6, 30))
    Farm(conf, db_path=tmp_path / "sim.db", overwrite=True).run_simulation()
    report = validate_sqlite(tmp_path / "sim.db")
    assert report.ok, report.summary()
    assert report.rows["AnimalEvents"] > 1000


def test_validating_never_changes_the_file(tmp_path):
    path = make_db(tmp_path)
    before = path.read_bytes()
    validate_sqlite(path)
    assert path.read_bytes() == before


def test_unknown_tables_and_columns_are_warnings(tmp_path):
    path = make_db(tmp_path)
    run(path, "CREATE TABLE Notes (text TEXT)")
    run(path, "ALTER TABLE Herds ADD COLUMN pen TEXT")
    report = validate_sqlite(path)
    assert report.ok
    assert {p.message for p in report.problems} == {
        "unknown table is ignored",
        'unknown column "pen" is ignored',
    }


# --- the file itself ----------------------------------------------------------


def test_missing_file(tmp_path):
    report = validate_sqlite(tmp_path / "nope.db")
    assert messages(report) == ["file: file not found"]


def test_not_sqlite(tmp_path):
    path = tmp_path / "farm.csv"
    path.write_text("animal_id,milk\n1,30\n")
    assert messages(validate_sqlite(path)) == ["file: not a SQLite database"]


def test_views_and_triggers_are_refused(tmp_path):
    path = make_db(tmp_path)
    run(path, "CREATE VIEW v AS SELECT * FROM Cows")
    run(path, "CREATE TRIGGER t AFTER INSERT ON Cows BEGIN SELECT 1; END")
    report = validate_sqlite(path)
    assert not report.ok
    assert any('view ("v")' in m for m in messages(report))
    assert any('trigger ("t")' in m for m in messages(report))
    assert report.rows == {}  # no row was read


# --- tables -------------------------------------------------------------------


def test_missing_table(tmp_path):
    path = make_db(tmp_path)
    run(path, "DROP TABLE StudyDevices")
    assert messages(validate_sqlite(path)) == ["StudyDevices: table is missing"]


def test_not_a_bovidaeta_file(tmp_path):
    path = tmp_path / "other.db"
    run(path, "CREATE TABLE things (x)")
    report = validate_sqlite(path)
    assert "Cows: table is missing" in messages(report)
    assert not any("older version" in m for m in messages(report))


def test_older_file_names_its_migrations_and_migrates(tmp_path):
    path = make_db(tmp_path)
    # Undo 0003 and 0001 the simple way: a file from before studies existed.
    conn = sqlite3.connect(path)
    for table in (
        "Studies",
        "StudyAnimals",
        "GroupDiets",
        "GroupDietIngredients",
        "GroupDietNutrients",
        "StudyDevices",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.executescript(
        """
        CREATE TABLE old AS
          SELECT event_id, datetime, event_type, animal_id, metadata FROM AnimalEvents;
        DROP TABLE AnimalEvents;
        ALTER TABLE old RENAME TO AnimalEvents;
        CREATE TABLE old_herds AS SELECT herd_id, source_id, country_code FROM Herds;
        DROP TABLE Herds;
        ALTER TABLE old_herds RENAME TO Herds;
        """
    )
    conn.close()

    report = validate_sqlite(path)
    [problem] = report.errors
    assert "0001_studies" in problem.message
    assert "0003_study_details" in problem.message
    assert "0002" not in problem.message  # no sire_ear_tag column to drop
    assert "--migrate" in problem.message

    assert migrate_sqlite(path) == [
        "migrations/0001_studies.sqlite.sql",
        "migrations/0003_study_details.sqlite.sql",
    ]
    assert validate_sqlite(path).ok
    assert user_version(path) == FORMAT_VERSION
    assert migrate_sqlite(path) == []  # already up to date


def user_version(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def test_new_files_record_the_format_version(tmp_path):
    path = make_db(tmp_path)
    assert user_version(path) == FORMAT_VERSION
    assert validate_sqlite(path).format_version == FORMAT_VERSION


def test_current_file_from_before_versions_passes_and_gets_one(tmp_path):
    path = make_db(tmp_path)
    run(path, "PRAGMA user_version = 0")
    report = validate_sqlite(path)
    assert report.ok
    assert report.format_version == 0
    assert migrate_sqlite(path) == []
    assert user_version(path) == FORMAT_VERSION


def test_newer_file_is_refused_and_left_alone(tmp_path):
    path = make_db(tmp_path)
    newer = FORMAT_VERSION + 1
    run(path, f"PRAGMA user_version = {newer}")
    report = validate_sqlite(path)
    [problem] = report.errors
    assert "newer version of bovidaeta" in problem.message
    assert f"format version {newer}" in problem.message
    assert report.rows == {}  # its rows aren't judged by older rules
    assert migrate_sqlite(path) == []
    assert user_version(path) == newer


def test_every_migration_is_detected_and_records_its_version():
    """Guards future migrations: each needs a check in MIGRATIONS and a version."""
    folder = Path(schemas_init).parent / "migrations"
    files = sorted(f"migrations/{f.name}" for f in folder.glob("*.sqlite.sql"))
    assert [name for name, _ in MIGRATIONS] == files
    for name in files:
        number = int(Path(name).name[:4])
        assert f"PRAGMA user_version = {number};" in read_schema(name), name
    assert int(Path(files[-1]).name[:4]) == FORMAT_VERSION
    assert re.search(
        rf"PRAGMA user_version = {FORMAT_VERSION};", read_schema(SQLITE_SCHEMA)
    )


# --- rows ---------------------------------------------------------------------


def test_bad_metadata_is_grouped_with_examples(tmp_path):
    path = make_db(tmp_path)
    run(
        path,
        "UPDATE AnimalEvents SET metadata = ? WHERE event_type = 'MilkRecording'",
        json.dumps({"fat_percentage": "high"}),
    )
    report = validate_sqlite(path)
    [problem] = report.errors
    assert problem.table == "AnimalEvents (MilkRecording)"
    assert problem.message.startswith("metadata.fat_percentage:")
    assert problem.count == 2
    assert problem.examples == [EV1, EV2]
    assert "high" not in problem.message  # values from the file are not echoed


def test_unknown_metadata_key(tmp_path):
    path = make_db(tmp_path)
    run(
        path,
        "UPDATE AnimalEvents SET metadata = '{\"yield\": 30}' WHERE event_id = ?",
        EV1,
    )
    assert messages(validate_sqlite(path)) == [
        "AnimalEvents (MilkRecording): metadata.yield: Extra inputs are not permitted"
    ]


def test_event_type_naive_datetime_and_bad_json(tmp_path):
    path = make_db(tmp_path)
    run(path, "UPDATE AnimalEvents SET event_type = 'Milking' WHERE event_id = ?", EV1)
    run(
        path,
        "UPDATE AnimalEvents SET datetime = '2024-05-02T06:00:00' WHERE event_id = ?",
        EV2,
    )
    run(path, "UPDATE AnimalEvents SET metadata = 'not json' WHERE event_id = ?", EV3)
    found = messages(validate_sqlite(path))
    assert any(m.startswith("AnimalEvents (Milking): event_type:") for m in found)
    assert any(
        m.startswith("AnimalEvents (MilkRecording): datetime:") and "timezone" in m
        for m in found
    )
    assert "AnimalEvents (Heat): metadata: not a JSON object" in found


def test_bad_cow_and_herd(tmp_path):
    path = make_db(tmp_path)
    run(path, "UPDATE Cows SET metadata = ?", json.dumps({**COW_META, "gender": "cow"}))
    run(path, "UPDATE Herds SET country_code = 'NLD'")
    found = messages(validate_sqlite(path))
    assert any(m.startswith("Cows: gender:") for m in found)
    assert any(m.startswith("Herds: country_code:") for m in found)


def test_bad_study_rows(tmp_path):
    path = make_db(tmp_path)
    run(path, "UPDATE StudyDevices SET method = 'Guess', settings = '[1]'")
    run(path, "UPDATE Studies SET start_date = 'spring'")
    found = messages(validate_sqlite(path))
    assert "StudyDevices: settings: not a JSON object" in found
    assert any(m.startswith("Studies: start_date:") for m in found)


# --- references ---------------------------------------------------------------


def test_references(tmp_path):
    path = make_db(tmp_path)
    other = "99999999-9999-9999-9999-999999999999"
    run(path, "UPDATE Cows SET herd_id = ?", other)
    run(path, "UPDATE AnimalEvents SET animal_id = ? WHERE event_id = ?", other, EV1)
    run(path, "DELETE FROM Studies")
    found = messages(validate_sqlite(path))
    assert "Cows: herd_id is not in Herds" in found
    assert "AnimalEvents: animal_id is not in Cows" in found
    assert "AnimalEvents: study_id is not in Studies" in found
    assert "StudyDevices: study_id is not in Studies" in found


def test_duplicate_ids(tmp_path):
    path = make_db(tmp_path)
    # A hand-made file may lack the primary keys that would prevent this.
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE e2 AS SELECT * FROM AnimalEvents;
        DROP TABLE AnimalEvents;
        ALTER TABLE e2 RENAME TO AnimalEvents;
        INSERT INTO AnimalEvents SELECT * FROM AnimalEvents WHERE event_type = 'Heat';
        """
    )
    conn.close()
    report = validate_sqlite(path)
    [problem] = report.errors
    assert (problem.table, problem.message, problem.examples) == (
        "AnimalEvents",
        "event_id is not unique",
        [EV3],
    )


def test_empty_file_warns(tmp_path):
    path = tmp_path / "empty.db"
    conn = sqlite3.connect(path)
    conn.executescript(read_schema(SQLITE_SCHEMA))
    conn.close()
    report = validate_sqlite(path)
    assert report.ok
    assert {p.message for p in report.problems} == {"table is empty"}


# --- command line -------------------------------------------------------------


def test_cli(tmp_path, capsys):
    path = make_db(tmp_path)
    assert main([str(path)]) == 0
    assert "follows the bovidaeta format" in capsys.readouterr().out

    run(path, "UPDATE Herds SET country_code = 'NLD'")
    assert main([str(path), "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["problems"][0]["table"] == "Herds"


def test_cli_migrate_ignores_files_that_are_not_sqlite(tmp_path, capsys):
    path = tmp_path / "x.db"
    path.write_text("hello")
    assert main([str(path), "--migrate"]) == 1
    assert "not a SQLite database" in capsys.readouterr().out


# --- event types and their metadata -------------------------------------------


@pytest.mark.parametrize("event_type", list(EventType))
def test_every_event_type_is_mapped_or_has_no_metadata(event_type):
    no_metadata = {
        EventType.DRY_OFF,
        EventType.ABORTION,
        EventType.HEAT,
        EventType.DNB_DECISION,
        EventType.PREGNANCY_CHECK,
    }
    assert (event_type in METADATA_BY_EVENT_TYPE) != (event_type in no_metadata)


def test_every_metadata_model_belongs_to_an_event_type():
    nested = {EventMetadataModel, DiagnosisSampleMetadata, DiseaseMetadata}
    assert set(ALL_METADATA) - nested == set(METADATA_BY_EVENT_TYPE.values())
