"""The account's saved, learner-authored 关于我."""

from pydantic import BaseModel, ConfigDict, Field, StrictStr


class AboutMe(BaseModel):
    """Replace both fields together; empty strings mean nothing is filled in."""

    model_config = ConfigDict(extra="forbid", strict=True)

    address: StrictStr = Field(
        max_length=40,
        pattern=r"^(?:[^\s](?:[^\n\r\x0b\x0c\x85\u2028\u2029]*[^\s])?)?$",
    )
    free_text: StrictStr = Field(max_length=2000)


def saved_about_me(value: object) -> dict[str, str]:
    """Read saved data without trimming, summarizing or filling it from other account fields."""
    return AboutMe.model_validate(
        value if value is not None else {"address": "", "free_text": ""}
    ).model_dump()
