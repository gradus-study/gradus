"""Academic metadata is the learning-owned subject vocabulary and mastery display policy."""
# MIT-licensed project file (not derived from DeepTutor sources).

from typing import ClassVar

from pydantic import BaseModel, Field


class SubjectVocabulary:
    DISCIPLINES: ClassVar[tuple[str, ...]] = (
        "math",
        "cs",
        "engineering",
        "physics",
        "chemistry",
        "medical",
        "other",
    )
    MEDICAL_SUBTYPES: ClassVar[tuple[str, ...]] = (
        "physiology",
        "molecular",
        "clinical",
        "anatomy",
        "evidence",
    )
    DISCIPLINE_LABELS: ClassVar[dict[str, str]] = {
        "math": "数学",
        "cs": "计算机科学",
        "engineering": "工程",
        "physics": "物理",
        "chemistry": "化学",
        "medical": "医学",
        "other": "其他学科",
    }
    DISPLAY_LABELS: ClassVar[dict[str, str]] = {
        "math": "Mathematics",
        "cs": "Computer science",
        "engineering": "Engineering",
        "physics": "Physics",
        "chemistry": "Chemistry",
        "medical": "Medicine",
        "other": "Other subject",
    }
    MEDICAL_DISPLAY_LABELS: ClassVar[dict[str, str]] = {
        "physiology": "Physiology",
        "molecular": "Molecular biology",
        "clinical": "Clinical medicine",
        "anatomy": "Anatomy",
        "evidence": "Evidence-based medicine",
    }
    CREATE_DISCIPLINES: ClassVar[tuple[str, ...]] = (
        "math",
        "physics",
        "cs",
        "engineering",
        "medical",
    )


class SubjectLabel(BaseModel):
    value: str
    label: str = Field(description="English i18next source label.")


class AcademicSubject(SubjectLabel):
    sub_disciplines: list[SubjectLabel] = Field(default_factory=list)


class MasteryDisplayThresholds(BaseModel):
    """Display bands do not change the Elo mastery gate or counted evidence."""

    started_above: float
    knowledge_point_familiar_min: float = Field(ge=0, le=1)
    module_familiar_ratio: float = Field(ge=0, le=1)
    module_mastered_ratio: float = Field(ge=0, le=1)


class AcademicMetadata(BaseModel):
    mastery_thresholds: MasteryDisplayThresholds
    subjects: list[AcademicSubject]
    create_subjects: list[str] = Field(description="Subject codes in course-creation order.")

    @classmethod
    def current(cls) -> "AcademicMetadata":
        return cls(
            mastery_thresholds=MasteryDisplayThresholds(
                started_above=0.0,
                knowledge_point_familiar_min=0.5,
                module_familiar_ratio=0.5,
                module_mastered_ratio=1.0,
            ),
            subjects=[
                AcademicSubject(
                    value=value,
                    label=SubjectVocabulary.DISPLAY_LABELS[value],
                    sub_disciplines=[
                        SubjectLabel(
                            value=subtype,
                            label=SubjectVocabulary.MEDICAL_DISPLAY_LABELS[subtype],
                        )
                        for subtype in SubjectVocabulary.MEDICAL_SUBTYPES
                    ]
                    if value == "medical"
                    else [],
                )
                for value in SubjectVocabulary.DISCIPLINES
            ],
            create_subjects=list(SubjectVocabulary.CREATE_DISCIPLINES),
        )
