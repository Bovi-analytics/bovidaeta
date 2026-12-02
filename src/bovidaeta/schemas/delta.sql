-- Delta table definitions for bovidaeta data in Databricks Unity Catalog.
--
-- herds/cows mirror the bovidaeta Herd/Cow models directly (stable, low
-- rate of change). Events use a single generic table with a VARIANT
-- metadata column instead of one physical table per event type: new event
-- types and new metadata fields need zero DDL changes this way, since
-- VARIANT absorbs whatever JSON shape a row has. Partitioning by
-- (event_type, event_year) still gives per-event-type query pruning
-- without needing separate tables.
--
-- Run once in a Databricks SQL editor (or `databricks sql query --file ...`).
-- Requires DBR 15.3+ (or a current serverless SQL warehouse) for VARIANT.
--
-- Set the target catalog and schema below first. The tables and views are
-- created there, and the views keep pointing at that schema's `animal_events`
-- table. Pass the same `catalog.schema` to `DairyData.from_delta(...)`.
--
-- `studies` / `study_animals`, the `group_diet*` tables and `study_devices`
-- hold research-study data (see `bovidaeta.Study`) and are empty for farm
-- data, as is `animal_events.study_id`.
--
-- Changing this file? Existing tables are not recreated, so ship a
-- migration in `migrations/` as well (see the README next to this file).

USE CATALOG bovidaeta;
CREATE SCHEMA IF NOT EXISTS farms;
USE SCHEMA farms;

CREATE TABLE IF NOT EXISTS herds (
  herd_id              STRING NOT NULL,
  source_id            BIGINT,
  name                 STRING,
  data_provider_guid   STRING,
  street               STRING,
  number               STRING,
  registration_number  STRING,
  zip                  STRING,
  city                 STRING,
  state                STRING,
  country              STRING,
  country_code         STRING,
  latitude             DOUBLE,
  longitude            DOUBLE,
  email                STRING,
  mobile_phone_number  STRING,
  telephone_number     STRING,
  CONSTRAINT herds_pk PRIMARY KEY (herd_id)
) USING DELTA;

-- Bridge table: animal_id <-> herd_id. A cow keeps ONE animal_id for life
-- even if it moves between herds/farms, so this can hold more than one row per animal_id.
CREATE TABLE IF NOT EXISTS cows (
  animal_id            STRING NOT NULL,
  herd_id              STRING NOT NULL,
  animal_ear_tag       STRING,
  animal_farm_number   BIGINT,
  animal_legal_id      STRING,
  gender               STRING,
  birth_date           DATE,
  exit_date            DATE,
  born_on_farm         BOOLEAN,
  breed                ARRAY<STRUCT<breed_code: STRING, proportion: DOUBLE>>,
  production_purpose   STRING,
  CONSTRAINT cows_pk PRIMARY KEY (animal_id, herd_id)
) USING DELTA;

CREATE TABLE IF NOT EXISTS animal_events (
  event_id    STRING NOT NULL,
  animal_id   STRING NOT NULL,
  event_type  STRING NOT NULL,
  datetime    TIMESTAMP NOT NULL,
  event_year  INT GENERATED ALWAYS AS (YEAR(datetime)),
  metadata    VARIANT,
  -- The study that recorded the event; NULL for farm data. A top-level column
  -- (not inside metadata) so Delta's file statistics can skip on it. Last, so
  -- a new table has the same column order as a migrated one.
  study_id    STRING,
  CONSTRAINT animal_events_pk PRIMARY KEY (event_id)
) USING DELTA
PARTITIONED BY (event_type, event_year);

-- Research studies, for example the studies of the GEMS project. Empty for
-- farm data.
CREATE TABLE IF NOT EXISTS studies (
  study_id             STRING NOT NULL,
  project              STRING,
  name                 STRING,
  description          STRING,
  start_date           DATE,
  end_date             DATE,
  doi_or_protocol_url  STRING,
  open_data            BOOLEAN,
  license              STRING,
  credit_required      BOOLEAN,
  contributors         STRING,
  design               STRING,
  housing              STRING,
  feed_regimen         STRING,
  feeding_method       STRING,
  CONSTRAINT studies_pk PRIMARY KEY (study_id)
) USING DELTA;

-- Which animals took part in which study. One animal_id per real animal, so
-- an animal in several studies has a row per study.
CREATE TABLE IF NOT EXISTS study_animals (
  study_id       STRING NOT NULL,
  animal_id      STRING NOT NULL,
  study_group    STRING,
  animal_status  STRING,
  CONSTRAINT study_animals_pk PRIMARY KEY (study_id, animal_id)
) USING DELTA;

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

-- Example typed convenience views - free to add/drop as event types come
-- and go, since they cost no storage and need no data migration.
CREATE OR REPLACE VIEW milk_recording_v AS
SELECT
  event_id, animal_id, datetime,
  metadata:lactose_percentage::DOUBLE  AS lactose_percentage,
  metadata:fat_percentage::DOUBLE      AS fat_percentage,
  metadata:protein_percentage::DOUBLE  AS protein_percentage,
  metadata:scc::BIGINT                 AS scc,
  metadata:milking_yield::DOUBLE       AS milking_yield
FROM animal_events
WHERE event_type = 'MilkRecording';

CREATE OR REPLACE VIEW diagnosis_v AS
SELECT
  event_id, animal_id, datetime,
  metadata:disease.disease_code::STRING         AS disease_code,
  metadata:disease.disease_description::STRING  AS disease_description,
  metadata:disease.stage::STRING                AS disease_stage,
  metadata:severity::STRING                     AS severity,
  metadata:diagnosis_method::STRING             AS diagnosis_method,
  metadata:confirmation_status::STRING          AS confirmation_status,
  metadata:diagnostic_source::STRING            AS diagnostic_source,
  metadata:notes::STRING                        AS notes
FROM animal_events
WHERE event_type = 'Diagnosis';
