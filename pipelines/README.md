# Pipelines

Jobs that move data between the two storage backends, rather than read
from them. Notebook-format scripts, run in Databricks.

- **`sqlite_to_delta.py`** — reads a volume folder of per-farm
  `dairy_farm_*.db` files and appends their `Herds` / `Cows` / `AnimalEvents`
  / `Studies` / `StudyAnimals` rows into the Delta tables (the study tables
  and `study_id` are empty for farm data). Files created before studies were
  added need migrating first; see
  [`schemas/README.md`](../src/bovidaeta/schemas/README.md#migrating-existing-databases). Parameterised by `farms_dir` and
  `catalog_schema` widgets; nothing in it is specific to one dataset.

  Create the tables first by running
  [`bovidaeta/schemas/delta.sql`](../src/bovidaeta/schemas/delta.sql) in a
  SQL editor. The load is a plain append, intended for a first load — an
  incremental one should switch to a `MERGE` on the primary keys.

Once loaded, read the result with `DairyData.from_delta`; see
[`examples/delta_quickstart.py`](../examples/delta_quickstart.py).

- **`delta_to_sqlite.py`** — the reverse: writes herds from a Delta schema
  back to bovidaeta SQLite files, one `dairy_farm_<herd_id>.db` per herd (or
  one file for a list of herds). A file opens with `DairyData.from_sqlite`
  like a farm's own database and is checked with
  `bovidaeta.validate.validate_sqlite` before it is written. This is how
  code meant for an edge device (a federated-learning client, say) gets one
  herd's data in the cloud.

  The work is done by `bovidaeta.io.delta_to_sqlite`, which ships in the
  package, so a notebook or job that has run `%pip install bovidaeta`
  imports it from there; the script adds a command line for a Python-script
  task:

  ```python
  from bovidaeta.io.delta_to_sqlite import export_herds, list_herds, write_sqlite

  # Which herds have the data a model needs (non-null counts per field).
  herds = list_herds("bovidaeta.farms")
  wanted = [
      h.herd_id
      for h in herds
      if h.has({"MilkRecording": ["milking_yield"]}, cow_fields=["birth_date"])
  ]

  export_herds("bovidaeta.farms", "/Volumes/bovidaeta/fl/files/run-1", wanted)
  write_sqlite("bovidaeta.farms", "/Volumes/.../pooled.db", wanted)  # one file
  ```

  ```
  python delta_to_sqlite.py bovidaeta.farms /Volumes/.../run-1 [--herd H ...]
  python delta_to_sqlite.py bovidaeta.farms --list
  ```

  A herd's events are those of its cows (`animal_events` has no herd
  column), so a cow that moved between two exported herds takes all its
  events into both files; in a single file holding both, it appears once.
  Study rows come along only where the herd's animals are in a study.

  The columns in `bovidaeta.privacy.EXCLUDE_COLUMNS` (a farm's address,
  coordinates and contact details) are never read, so `Herds.latitude` /
  `longitude` are empty in the output. Import that constant wherever else
  farm data is exported, rather than copying it.

  Needs DBR 15.3+ / Spark 4 (VARIANT). Each file is built on the driver's
  local disk and then copied to its destination, since SQLite can't write
  a database in place on a Volume.
