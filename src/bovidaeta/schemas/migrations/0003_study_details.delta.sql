-- Migration 0003: study details (Delta / Unity Catalog).
--
-- Brings tables migrated to 0002 up to the current `delta.sql`: adds the
-- design, housing, feed_regimen and feeding_method columns to studies,
-- production_purpose to cows, animal_status to study_animals, and the
-- group_diets, group_diet_ingredients, group_diet_nutrients and
-- study_devices tables. Adding columns is a metadata-only change: no data
-- files are rewritten.
--
-- Set the catalog and schema below to the ones you created with `delta.sql`,
-- then run once in a Databricks SQL editor. A second run fails on the
-- first ALTER TABLE (the columns already exist) and changes nothing.

USE CATALOG bovidaeta;
USE SCHEMA farms;

ALTER TABLE studies ADD COLUMNS (
  design          STRING,
  housing         STRING,
  feed_regimen    STRING,
  feeding_method  STRING
);

ALTER TABLE cows ADD COLUMNS (production_purpose STRING);

ALTER TABLE study_animals ADD COLUMNS (animal_status STRING);

-- What each study group was fed (see `bovidaeta.GroupDiet`). The group is the
-- `study_group` of study_animals and of StudyGroupAssignment events. In the
-- two detail tables a NULL study_group means every animal of the study (e.g.
-- GreenFeed bait pellets) and, for nutrients, a NULL ingredient the whole diet.
CREATE TABLE IF NOT EXISTS group_diets (
  study_id                STRING NOT NULL,
  study_group             STRING NOT NULL,
  forage_percentage       DOUBLE,
  concentrate_percentage  DOUBLE,
  CONSTRAINT group_diets_pk PRIMARY KEY (study_id, study_group)
) USING DELTA;

CREATE TABLE IF NOT EXISTS group_diet_ingredients (
  study_id               STRING NOT NULL,
  study_group            STRING,
  ingredient             STRING NOT NULL,
  proportion_percentage  DOUBLE,
  feed_source            STRING NOT NULL
) USING DELTA;

-- One row per nutrient, like the analyte/value/unit of LabMeasurement.
CREATE TABLE IF NOT EXISTS group_diet_nutrients (
  study_id     STRING NOT NULL,
  study_group  STRING,
  ingredient   STRING,
  sample_date  DATE,
  nutrient     STRING NOT NULL,
  value        DOUBLE NOT NULL,
  unit         STRING
) USING DELTA;

-- Measuring devices of a study (e.g. GreenFeed units). Settings differ by
-- device type, so they are VARIANT, like animal_events.metadata.
CREATE TABLE IF NOT EXISTS study_devices (
  study_id   STRING NOT NULL,
  device_id  STRING NOT NULL,
  method     STRING NOT NULL,
  settings   VARIANT,
  CONSTRAINT study_devices_pk PRIMARY KEY (study_id, device_id)
) USING DELTA;
