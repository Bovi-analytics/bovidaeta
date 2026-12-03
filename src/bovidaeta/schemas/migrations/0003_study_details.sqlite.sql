-- Migration 0003: study details and research-site location (SQLite).
--
-- Brings a database migrated to 0002 up to the current `sqlite.sql`: adds
-- the design, housing, feed_regimen and feeding_method columns to Studies,
-- the name, country, latitude and longitude columns to Herds (Delta has
-- them already), the animal_status column to StudyAnimals, and the
-- GroupDiets, GroupDietIngredients, GroupDietNutrients and StudyDevices
-- tables. Existing rows get NULL in the new columns, and farm data leaves
-- the new tables empty, so a migrated database loads as before.
-- (Cow.production_purpose needs nothing here: Cows keeps cow data as JSON.)
--
-- Run once per database, after 0001 and 0002, for example:
--     sqlite3 dairy_farm.db < 0003_study_details.sqlite.sql
-- A second run fails on the first ALTER TABLE ("duplicate column name:
-- design") and changes nothing.

BEGIN;

ALTER TABLE Studies ADD COLUMN design TEXT;
ALTER TABLE Studies ADD COLUMN housing TEXT;
ALTER TABLE Studies ADD COLUMN feed_regimen TEXT;
ALTER TABLE Studies ADD COLUMN feeding_method TEXT;
ALTER TABLE Herds ADD COLUMN name TEXT;
ALTER TABLE Herds ADD COLUMN country TEXT;
ALTER TABLE Herds ADD COLUMN latitude REAL;
ALTER TABLE Herds ADD COLUMN longitude REAL;
ALTER TABLE StudyAnimals ADD COLUMN animal_status TEXT;

-- What each study group was fed (see `bovidaeta.GroupDiet`). The group is the
-- `study_group` of StudyAnimals and of StudyGroupAssignment events. In the two
-- detail tables a NULL study_group means every animal of the study (e.g.
-- GreenFeed bait pellets) and, for nutrients, a NULL ingredient the whole diet.
CREATE TABLE IF NOT EXISTS GroupDiets (
    study_id               TEXT NOT NULL,
    study_group            TEXT NOT NULL,
    forage_percentage      REAL,
    concentrate_percentage REAL,
    PRIMARY KEY (study_id, study_group)
);

CREATE TABLE IF NOT EXISTS GroupDietIngredients (
    study_id              TEXT NOT NULL,
    study_group           TEXT,
    ingredient            TEXT NOT NULL,
    proportion_percentage REAL,
    feed_source           TEXT NOT NULL DEFAULT 'ration'
);

-- One row per nutrient, like the analyte/value/unit of LabMeasurement.
CREATE TABLE IF NOT EXISTS GroupDietNutrients (
    study_id    TEXT NOT NULL,
    study_group TEXT,
    ingredient  TEXT,
    sample_date TEXT,
    nutrient    TEXT NOT NULL,
    value       REAL NOT NULL,
    unit        TEXT
);

-- Measuring devices of a study (e.g. GreenFeed units), settings as JSON.
CREATE TABLE IF NOT EXISTS StudyDevices (
    study_id  TEXT NOT NULL,
    device_id TEXT NOT NULL,
    method    TEXT NOT NULL,
    settings  TEXT NOT NULL,
    PRIMARY KEY (study_id, device_id)
);

-- Record that the database now has format version 3 (see sqlite.sql).
PRAGMA user_version = 3;

COMMIT;
