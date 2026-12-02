"""Study details: the new event types, the group-diet and device tables, and site location.

Covers what research studies (for example the GEMS GreenFeed studies) add on
top of `test_studies.py`: gas measurements, aggregated feed intake,
digestibility and study-group assignments as events; what each group was fed;
the measuring devices; and the design fields on `Study`. SQLite only; the
Delta tables are checked against their migration in `test_studies.py`.
"""

import json
import sqlite3
from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from bovidaeta import (
    ALL_METADATA,
    AggregatedFeedIntakeMetadata,
    Cow,
    DairyData,
    DietFeedSource,
    DigestibilityMetadata,
    Event,
    EventType,
    FeedIntakeMetadata,
    GasMeasurementMetadata,
    GasMeasurementMethod,
    GroupDiet,
    GroupDietIngredient,
    GroupDietNutrient,
    Nutrient,
    ProductionPurpose,
    Study,
    StudyAnimal,
    StudyDevice,
    StudyGroupAssignmentMetadata,
)
from bovidaeta.io.base import STUDY_COLUMNS, STUDY_DETAIL_TABLES
from bovidaeta.schemas import SQLITE_SCHEMA, read_schema

S1 = "11111111-1111-1111-1111-111111111111"
COW = "33333333-3333-3333-3333-333333333333"
HERD = "44444444-4444-4444-4444-444444444444"
UTC = timezone.utc


# --- event metadata ---------------------------------------------------------


def test_new_event_types_have_metadata_models():
    for name in (
        "GasMeasurement",
        "AggregatedFeedIntake",
        "Digestibility",
        "StudyGroupAssignment",
    ):
        assert EventType(name).value == name
    for model in (
        GasMeasurementMetadata,
        AggregatedFeedIntakeMetadata,
        DigestibilityMetadata,
        StudyGroupAssignmentMetadata,
    ):
        assert model in ALL_METADATA


def test_gas_measurement():
    visit = GasMeasurementMetadata(
        method="greenfeed",
        device_id="101",
        start_time=datetime(2024, 3, 1, 10, 1, tzinfo=UTC),
        end_time=datetime(2024, 3, 1, 10, 4, tzinfo=UTC),
        good_data_duration_s=185,
        ch4_g_per_day=412.5,
        co2_g_per_day=12950.0,
        o2_g_per_day=9100.0,
        airflow_l_per_s=31.2,
        interrupted=False,
    )
    assert visit.method == GasMeasurementMethod.GREENFEED.value
    assert visit.h2_g_per_day is None
    assert visit.start_time < visit.end_time

    with pytest.raises(ValidationError, match="at least one of"):
        GasMeasurementMetadata(method="greenfeed", device_id="101")
    with pytest.raises(ValidationError):
        GasMeasurementMetadata(method="greenfeed", ch4_g_per_day=-1)
    with pytest.raises(ValidationError):
        GasMeasurementMetadata(method="laser", ch4_g_per_day=400)


def test_feed_intake_keeps_farm_fields_and_adds_dry_matter():
    farm = FeedIntakeMetadata(product_name="VS 2 RB eiwit", intake_consumed_kg=0.56)
    assert farm.dry_matter_intake_kg is None

    session = FeedIntakeMetadata(
        start_time=datetime(2024, 3, 1, 6, 0),
        end_time=datetime(2024, 3, 1, 6, 12),
        dry_matter_intake_kg=2.4,
        forage_intake_kg=1.5,
        concentrate_intake_kg=0.9,
        method="electronic feed bin",
    )
    assert session.dry_matter_intake_kg == 2.4


def test_aggregated_feed_intake():
    day = AggregatedFeedIntakeMetadata(
        aggregation_period="day",
        dry_matter_intake_kg=24.3,
        forage_intake_kg=13.1,
        concentrate_intake_kg=11.2,
        water_intake_l=95.0,
    )
    assert day.aggregation_length == 1
    with pytest.raises(ValidationError):
        AggregatedFeedIntakeMetadata(dry_matter_intake_kg=24.3)  # period is required


def test_digestibility():
    period = DigestibilityMetadata(
        aggregation_period="day",
        aggregation_length=5,
        dry_matter_digestibility_percentage=68.2,
        neutral_detergent_fiber_digestibility_percentage=45.0,
        # apparent digestibility can be negative
        ether_extract_digestibility_percentage=-3.5,
        fecal_nitrogen_g_per_day=180.0,
        method="total collection",
    )
    assert period.ether_extract_digestibility_percentage == -3.5
    with pytest.raises(ValidationError):
        DigestibilityMetadata(dry_matter_digestibility_percentage=101)


def test_digestibility_uses_nutrient_names():
    # Diet composition and digestibility name nutrients the same way.
    suffix = "_digestibility_percentage"
    fields = [f for f in DigestibilityMetadata.model_fields if f.endswith(suffix)]
    assert fields
    assert {f.removesuffix(suffix) for f in fields} <= {n.value for n in Nutrient}


def test_study_group_assignment_event():
    meta = StudyGroupAssignmentMetadata(
        study_group="High fat",
        period="2",
        phase="measurement",
        additive="3-NOP",
        additive_dose=60,
        additive_dose_unit="mg/kg DM",
    )
    event = Event(
        event_type=EventType.STUDY_GROUP_ASSIGNMENT,
        animal_id=COW,
        animal_id_source="1234",
        datetime=datetime(2024, 3, 22, 12, tzinfo=UTC),
        study_id=S1,
        metadata=meta.model_dump(exclude_none=True),
    )
    assert event.event_type == "StudyGroupAssignment"
    assert event.metadata["study_group"] == "High fat"
    with pytest.raises(ValidationError):
        StudyGroupAssignmentMetadata(period="2")  # study_group is required


# --- study models -----------------------------------------------------------


def test_study_design_fields():
    study = Study(
        study_id=S1, project="GEMS", design="Latin square", housing="tie stall"
    )
    assert study.feed_regimen is None and study.design == "Latin square"


def test_group_diet_models():
    diet = GroupDiet(
        study_id=S1,
        study_group="High fat",
        forage_percentage=55,
        concentrate_percentage=45,
    )
    assert diet.study_group == "High fat"
    with pytest.raises(ValidationError):
        GroupDiet(study_id=S1, study_group="High fat", forage_percentage=120)

    pellet = GroupDietIngredient(
        study_id=S1,
        ingredient="alfalfa pellet",
        proportion_percentage=100,
        feed_source="greenfeed_bait",
    )
    assert pellet.study_group is None  # every animal of the study
    assert GroupDietIngredient(study_id=S1, ingredient="corn silage").feed_source == (
        DietFeedSource.RATION.value
    )

    nutrient = GroupDietNutrient(
        study_id=S1,
        study_group="High fat",
        sample_date=date(2024, 3, 5),
        nutrient="crude_protein",
        value=165,
        unit="g/kg DM",
    )
    assert nutrient.ingredient is None  # the whole diet
    assert nutrient.nutrient == Nutrient.CRUDE_PROTEIN.value
    with pytest.raises(ValidationError):  # only names from Nutrient
        GroupDietNutrient(study_id=S1, nutrient="CP", value=165)


def test_animal_fields():
    cow = Cow(
        animal_id=COW,
        herd_id=HERD,
        gender="female",
        exit_date=None,
        production_purpose="milk",
    )
    assert cow.production_purpose == ProductionPurpose.MILK
    with pytest.raises(ValidationError):
        Cow(
            animal_id=COW,
            herd_id=HERD,
            gender="female",
            exit_date=None,
            production_purpose="dairy",
        )  # ICAR says milk
    member = StudyAnimal(
        study_id=S1, animal_id=COW, study_group="Control", animal_status="lactating"
    )
    assert member.animal_status == "lactating"


def test_study_device():
    unit = StudyDevice(
        study_id=S1,
        device_id="101",
        method="greenfeed",
        settings={"max_drops_per_visit": 8, "amount_per_drop_g": 32},
    )
    assert unit.settings["max_drops_per_visit"] == 8
    with pytest.raises(ValidationError):
        StudyDevice(study_id=S1, device_id="101", method="scale")


# --- SQLite round trip ------------------------------------------------------


@pytest.fixture
def study_db(tmp_path):
    db = tmp_path / "gems_study.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(read_schema(SQLITE_SCHEMA))
        conn.execute(
            "INSERT INTO Herds (herd_id, source_id, country_code, name, country, latitude, longitude)"
            " VALUES (?, 1, 'US', 'Research barn', 'United States', 42.45, -76.47)",
            (HERD,),
        )
        conn.execute(
            "INSERT INTO Studies (study_id, project, name, open_data, design, housing,"
            " feed_regimen, feeding_method) VALUES (?, 'GEMS', 'Fat trial', 1,"
            " 'Latin square', 'tie stall', 'ad libitum', 'total mixed ration')",
            (S1,),
        )
        conn.executemany(
            "INSERT INTO GroupDiets VALUES (?, ?, ?, ?)",
            [(S1, "Control", 60.0, 40.0), (S1, "High fat", 55.0, 45.0)],
        )
        conn.executemany(
            "INSERT INTO GroupDietIngredients VALUES (?, ?, ?, ?, ?)",
            [
                (S1, "Control", "corn silage", 40.0, "ration"),
                (S1, "High fat", "fat supplement", 3.0, "ration"),
                (S1, None, "alfalfa pellet", 100.0, "greenfeed_bait"),
            ],
        )
        conn.executemany(
            "INSERT INTO GroupDietNutrients VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (S1, "High fat", None, "2024-03-05", "crude_protein", 165.0, "g/kg DM"),
                (
                    S1,
                    "High fat",
                    None,
                    "2024-03-05",
                    "neutral_detergent_fiber",
                    310.0,
                    "g/kg DM",
                ),
                (S1, None, "alfalfa pellet", None, "crude_protein", 180.0, "g/kg DM"),
            ],
        )
        conn.execute(
            "INSERT INTO StudyDevices VALUES (?, '101', 'greenfeed', ?)",
            (S1, json.dumps({"max_drops_per_visit": 8})),
        )
        visit = GasMeasurementMetadata(
            method="greenfeed", device_id="101", ch4_g_per_day=412.5
        )
        assignment = StudyGroupAssignmentMetadata(study_group="High fat", period="1")
        conn.executemany(
            "INSERT INTO AnimalEvents VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    "g1",
                    "2024-03-01 12:00:00",
                    "StudyGroupAssignment",
                    COW,
                    assignment.model_dump_json(exclude_none=True),
                    S1,
                ),
                (
                    "g2",
                    "2024-03-02 09:41:00",
                    "GasMeasurement",
                    COW,
                    visit.model_dump_json(exclude_none=True),
                    S1,
                ),
            ],
        )
    conn.close()
    return db


def test_load_study_details(study_db):
    data = DairyData.from_sqlite(study_db)

    study = data.load_studies().to_dicts()[0]
    assert tuple(data.load_studies().columns) == STUDY_COLUMNS
    assert (
        study["design"] == "Latin square"
        and study["feeding_method"] == "total mixed ration"
    )

    herd = data.load_herds().to_dicts()[0]
    assert herd["name"] == "Research barn" and herd["latitude"] == pytest.approx(42.45)

    diets = data.load_group_diets(subset_studies=[S1])
    assert tuple(diets.columns) == STUDY_DETAIL_TABLES["group_diets"][1]
    assert dict(zip(diets["study_group"], diets["forage_percentage"])) == {
        "Control": 60.0,
        "High fat": 55.0,
    }

    ingredients = data.load_group_diet_ingredients()
    bait = ingredients.filter(ingredients["feed_source"] == "greenfeed_bait").to_dicts()
    assert bait == [
        {
            "study_id": S1,
            "study_group": None,
            "ingredient": "alfalfa pellet",
            "proportion_percentage": 100.0,
            "feed_source": "greenfeed_bait",
        }
    ]

    nutrients = data.load_group_diet_nutrients()
    assert nutrients.height == 3 and nutrients["value"].sum() == pytest.approx(655.0)

    devices = data.load_study_devices().to_dicts()
    assert json.loads(devices[0]["settings"]) == {"max_drops_per_visit": 8}

    # A cow's group on a date, joined to that group's diet.
    events = data.load_events(
        subset_events=["StudyGroupAssignment"],
        subset_metadata={"study_group": "STRING"},
    )
    group = events["study_group"][0]
    assert diets.filter(diets["study_group"] == group)["forage_percentage"][0] == 55.0

    gas = data.load_events(
        subset_events=["GasMeasurement"],
        subset_metadata={"ch4_g_per_day": "DOUBLE", "device_id": "STRING"},
    )
    assert gas["ch4_g_per_day"][0] == 412.5 and gas["device_id"][0] == "101"


def test_farm_database_has_empty_study_details(tmp_path):
    db = tmp_path / "farm.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(read_schema(SQLITE_SCHEMA))
    conn.close()
    data = DairyData.from_sqlite(db)
    for frame in (
        data.load_group_diets(),
        data.load_group_diet_ingredients(),
        data.load_group_diet_nutrients(),
        data.load_study_devices(),
    ):
        assert frame.height == 0
