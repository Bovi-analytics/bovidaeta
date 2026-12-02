from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .enums import DietFeedSource, GasMeasurementMethod, Nutrient


class Study(BaseModel):
    """
    A research study whose data is stored next to (or instead of) farm data.

    Studies can be grouped in a `project` (for example all studies of GEMS).
    Events recorded by a study carry its `study_id`; which animals took part
    is recorded with `StudyAnimal`. Farm data has no studies.
    """

    model_config = ConfigDict(extra="forbid")

    study_id: UUID = Field(
        description="UUID identifier of the study.",
    )
    project: str | None = Field(
        default=None,
        description='Project the study belongs to, for example "GEMS".',
    )
    name: str | None = Field(
        default=None,
        description="Short name of the study.",
    )
    description: str | None = Field(
        default=None,
        description="What the study investigated.",
    )
    start_date: date | None = Field(
        default=None,
        description="First day of the study.",
    )
    end_date: date | None = Field(
        default=None,
        description="Last day of the study.",
    )
    doi_or_protocol_url: str | None = Field(
        default=None,
        description="DOI of the publication, or a URL of the study protocol.",
    )
    open_data: bool = Field(
        default=False,
        description="Whether the study's data may be included in open-source exports.",
    )
    license: str | None = Field(
        default=None,
        description='License the data is shared under, for example "CC-BY-4.0".',
    )
    credit_required: bool | None = Field(
        default=None,
        description="Whether the study's contributors ask for authorship credit.",
    )
    contributors: str | None = Field(
        default=None,
        description="Names and/or ORCIDs of the contributors, or a citation string.",
    )
    design: str | None = Field(
        default=None,
        description='Experimental design, for example "Latin square", "crossover" or "continuous".',
    )
    housing: str | None = Field(
        default=None,
        description='How the animals were housed, for example "tie stall" or "free stall".',
    )
    feed_regimen: str | None = Field(
        default=None,
        description='Feeding regimen, for example "ad libitum" or "restricted".',
    )
    feeding_method: str | None = Field(
        default=None,
        description='How feed was offered, for example "total mixed ration" or "pasture".',
    )

    @model_validator(mode="after")
    def _end_after_start(self) -> Study:
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError(
                f"end_date ({self.end_date}) is before start_date ({self.start_date})"
            )
        return self


class StudyAnimal(BaseModel):
    """
    An animal that took part in a study.

    An animal keeps one `animal_id` across studies, so it can take part in
    more than one: one `StudyAnimal` per (study, animal) pair.
    """

    model_config = ConfigDict(extra="forbid")

    study_id: UUID = Field(
        description="UUID identifier of the study.",
    )
    animal_id: UUID = Field(
        description="UUID identifier of the animal.",
    )
    study_group: str | None = Field(
        default=None,
        description="Group the animal was in within the study, for example a treatment arm.",
    )
    animal_status: str | None = Field(
        default=None,
        description=(
            'Physiological state of the animal during the study, for example "lactating", '
            '"dry" or "growing".'
        ),
    )


class GroupDiet(BaseModel):
    """
    What one group of a study was fed: the ration's forage and concentrate split.

    A diet belongs to a study group (the `study_group` of `StudyAnimal` and of
    `StudyGroupAssignment` events), so which animal ate it on which day
    follows from those. Its ingredients are `GroupDietIngredient`s and its
    analysed composition `GroupDietNutrient`s.
    """

    model_config = ConfigDict(extra="forbid")

    study_id: UUID = Field(
        description="UUID identifier of the study.",
    )
    study_group: str = Field(
        description='Group the diet was fed to, for example "High fat".',
    )
    forage_percentage: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Forage share of the diet, % of dry matter.",
    )
    concentrate_percentage: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Concentrate share of the diet, % of dry matter.",
    )


class GroupDietIngredient(BaseModel):
    """
    One ingredient of a study group's diet.

    `study_group` None means every animal of the study got it, for example
    the bait pellets of a GreenFeed unit.
    """

    model_config = ConfigDict(extra="forbid", use_enum_values=True)

    study_id: UUID = Field(
        description="UUID identifier of the study.",
    )
    study_group: str | None = Field(
        default=None,
        description="Group fed the ingredient; None for all animals of the study.",
    )
    ingredient: str = Field(
        description='Name of the feed, for example "corn silage".',
    )
    proportion_percentage: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Share of the diet (or of the bait pellet), % of dry matter.",
    )
    feed_source: DietFeedSource = Field(
        default=DietFeedSource.RATION,
        description="How the ingredient reached the animals.",
    )


class GroupDietNutrient(BaseModel):
    """
    One analysed nutrient of a study group's diet, or of one of its ingredients.

    One row per nutrient (like `LabMeasurement`'s analyte/value/unit), so a
    new nutrient needs no schema change, only a new `Nutrient` value.
    `ingredient` None means the whole diet; `sample_date` tells repeated
    analyses apart.
    """

    model_config = ConfigDict(extra="forbid", use_enum_values=True)

    study_id: UUID = Field(
        description="UUID identifier of the study.",
    )
    study_group: str | None = Field(
        default=None,
        description="Group whose diet was analysed; None for all animals of the study.",
    )
    ingredient: str | None = Field(
        default=None,
        description="Ingredient analysed; None for the whole diet.",
    )
    sample_date: date | None = Field(
        default=None,
        description="Date of the sample, when the diet was analysed more than once.",
    )
    nutrient: Nutrient = Field(
        description="Nutrient analysed, with the same names as the digestibility fields.",
    )
    value: float = Field(
        description="Analysed value, in `unit`.",
    )
    unit: str | None = Field(
        default=None,
        description='Unit of `value`, for example "g/kg DM" or "MJ/kg DM".',
    )


class StudyDevice(BaseModel):
    """
    A measuring device used in a study, with its settings.

    For example one GreenFeed unit. `device_id` matches the `device_id` of the
    study's `GasMeasurement` events. Settings differ by device type, so they
    are kept as JSON, like event metadata.
    """

    model_config = ConfigDict(extra="forbid", use_enum_values=True)

    study_id: UUID = Field(
        description="UUID identifier of the study.",
    )
    device_id: str = Field(
        description="Identifier of the device, for example the GreenFeed unit number.",
    )
    method: GasMeasurementMethod = Field(
        description="What kind of device it is.",
    )
    settings: dict[str, Any] | None = Field(
        default_factory=dict,
        description=(
            "Device settings, for example a GreenFeed unit's drops per visit, amount per "
            "drop, time between drops and visits, and daily access level."
        ),
    )
