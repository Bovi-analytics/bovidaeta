"""Top-level public API for bovidaeta."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _version

from .cow import BreedPart, Cow
from .enums import (
    AggregationPeriod,
    AnimalGender,
    Breed,
    BreedingType,
    CalfRemovalTiming,
    CalvingEaseType,
    ConfirmationStatus,
    DepartureReason,
    DepartureType,
    DiagnosisMethod,
    DiagnosisSampleType,
    DiagnosisSeverity,
    DiagnosisStage,
    DiagnosticSource,
    DietFeedSource,
    DiseaseCode,
    EventType,
    GasMeasurementMethod,
    GenderSorting,
    GenomicSampleSource,
    HerdEntryType,
    LamenessAffectedLeg,
    LamenessObservationContext,
    Nutrient,
    ParturitionBirthStatusType,
    ProductionPurpose,
    RouteOfAdministration,
    SensorMeasurementStatistic,
    SensorMeasurementType,
    TreatmentResponseStatus,
)
from .event import Event
from .event_metadata import (
    ALL_METADATA,
    AggregatedFeedIntakeMetadata,
    AggregatedMilkMeterYieldsMetadata,
    BirthMetadata,
    BodyConditionScoreMetadata,
    BodyWeightKgMetadata,
    BreedingMetadata,
    CalvingMetadata,
    DiagnosisMetadata,
    DiagnosisSampleMetadata,
    DigestibilityMetadata,
    DiseaseMetadata,
    EventMetadataModel,
    ExitMetadata,
    FeedIntakeMetadata,
    GasMeasurementMetadata,
    GenomeTestMetadata,
    HerdEntryMetadata,
    HerdMoveMetadata,
    LabMeasurementMetadata,
    LamenessScoreMetadata,
    MilkMeterYieldsMetadata,
    MilkRecordingMetadata,
    SensorMeasurementMetadata,
    StudyGroupAssignmentMetadata,
    TreatmentMetadata,
)
from .herd import Herd
from .io import DairyData
from .lactation import (
    load_daily_milk_yields,
    load_lactation_records,
    load_lactations,
    select_lactations,
)
from .study import (
    GroupDiet,
    GroupDietIngredient,
    GroupDietNutrient,
    Study,
    StudyAnimal,
    StudyDevice,
)

try:
    __version__ = _version("bovidaeta")
except (
    PackageNotFoundError
):  # pragma: no cover - running from a source tree without installing
    __version__ = "0.0.0"

__all__ = [
    "ALL_METADATA",
    "AggregatedFeedIntakeMetadata",
    "AggregatedMilkMeterYieldsMetadata",
    "AggregationPeriod",
    "AnimalGender",
    "BirthMetadata",
    "BodyConditionScoreMetadata",
    "BodyWeightKgMetadata",
    "Breed",
    "BreedPart",
    "BreedingMetadata",
    "BreedingType",
    "CalfRemovalTiming",
    "CalvingEaseType",
    "CalvingMetadata",
    "ConfirmationStatus",
    "Cow",
    "DairyData",
    "DepartureReason",
    "DepartureType",
    "DiagnosisMetadata",
    "DiagnosisMethod",
    "DiagnosisSampleMetadata",
    "DiagnosisSampleType",
    "DiagnosisSeverity",
    "DiagnosisStage",
    "DiagnosticSource",
    "DietFeedSource",
    "DigestibilityMetadata",
    "DiseaseCode",
    "DiseaseMetadata",
    "Event",
    "EventMetadataModel",
    "EventType",
    "ExitMetadata",
    "FeedIntakeMetadata",
    "GasMeasurementMetadata",
    "GasMeasurementMethod",
    "GenderSorting",
    "GenomeTestMetadata",
    "GenomicSampleSource",
    "GroupDiet",
    "GroupDietIngredient",
    "GroupDietNutrient",
    "Herd",
    "HerdEntryMetadata",
    "HerdEntryType",
    "HerdMoveMetadata",
    "LabMeasurementMetadata",
    "LamenessAffectedLeg",
    "LamenessObservationContext",
    "LamenessScoreMetadata",
    "MilkMeterYieldsMetadata",
    "MilkRecordingMetadata",
    "Nutrient",
    "ParturitionBirthStatusType",
    "ProductionPurpose",
    "RouteOfAdministration",
    "SensorMeasurementMetadata",
    "SensorMeasurementStatistic",
    "SensorMeasurementType",
    "Study",
    "StudyAnimal",
    "StudyDevice",
    "StudyGroupAssignmentMetadata",
    "TreatmentMetadata",
    "TreatmentResponseStatus",
    "load_daily_milk_yields",
    "load_lactation_records",
    "load_lactations",
    "select_lactations",
    "to_polars",
]


def __getattr__(name: str):
    """Expose `to_polars` lazily; it needs pyspark, the rest of the package does not."""
    if name == "to_polars":
        from .io import to_polars

        return to_polars
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
