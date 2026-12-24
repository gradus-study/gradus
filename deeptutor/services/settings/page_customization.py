# Modified by the Gradus project, 2026.
"""Personal page presentation; never grants capabilities or changes installed modules."""

from copy import deepcopy
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class ComposerControls(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skills: bool = True
    mcp: bool = True
    preferences: bool = True
    voice: bool = True


class ChatPageCustomization(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hidden_modes: list[ShortText] = Field(default_factory=list, max_length=64)
    controls: ComposerControls = Field(default_factory=ComposerControls)


class LearningPageCustomization(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hidden_features: list[Literal["mastery", "practice"]] = Field(
        default_factory=list, max_length=4
    )


class PageCustomization(BaseModel):
    chat: ChatPageCustomization = Field(default_factory=ChatPageCustomization)
    learning: LearningPageCustomization = Field(default_factory=LearningPageCustomization)

    @classmethod
    def from_stored(cls, raw: object) -> "PageCustomization":
        """Load saved presentation, dropping fields this build no longer owns.

        Old accounts may still carry the retired starter prompts. They are
        ignored here rather than rejecting the whole record, so the rest of a
        learner's page choices survive the upgrade.
        """
        if not isinstance(raw, dict):
            return cls()
        value = deepcopy(raw)
        chat = value.get("chat")
        if isinstance(chat, dict):
            chat.pop("starters", None)
            controls = chat.get("controls")
            if isinstance(controls, dict):
                controls.pop("partners", None)
        learning = value.get("learning")
        if isinstance(learning, dict) and isinstance(learning.get("hidden_features"), list):
            learning["hidden_features"] = [
                item for item in learning["hidden_features"] if item != "books"
            ]
        return cls.model_validate(value)
