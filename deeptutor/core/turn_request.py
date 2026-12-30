# Modified by the Gradus project, 2026.
"""Typed turn request value object shared by application and runtime layers."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator


class LLMSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: str
    model_id: str


#: A longer passage is refused here; the page clips it before sending.
QUOTE_MAX_CHARS = 12_000

UploadId = Annotated[
    str,
    Field(
        pattern=r"^[0-9a-f]{32}$",
        description="Opaque name of an uploaded file, valid only for the account that sent it.",
    ),
]


class NewAttachment(BaseModel):
    """A file uploaded for this message, whatever its size or kind."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["upload"]
    upload_id: UploadId


class SentAttachment(BaseModel):
    """A file this conversation already has, sent again by an edit or a resend."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["sent"]
    id: str = Field(min_length=1, max_length=128)


class QuotedPassage(BaseModel):
    """Text the student selected. It is no file and is never uploaded."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["quote"]
    text: str = Field(min_length=1, max_length=QUOTE_MAX_CHARS)


TurnAttachment = Annotated[
    NewAttachment | SentAttachment | QuotedPassage, Field(discriminator="type")
]


class MasteryCardAnswer(BaseModel):
    """An answer submitted from a mastery question card.

    The card outlives the turn that posed it — posing a question ends that
    turn — so the answer arrives as the next turn's message. This says which
    question the message is answering, letting the runtime commit it to the
    engine before the tutor's first token instead of asking the model to
    recover the pairing from prose.
    """

    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    answers: dict[str, StrictStr] | None = Field(default=None, min_length=1, max_length=4)

    @field_validator("answers")
    @classmethod
    def validate_group_answers(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is not None:
            for question_id, answer in value.items():
                if not question_id.strip() or len(question_id) > 200:
                    raise ValueError("group answers require bounded nonempty question IDs")
                if not answer.strip() or len(answer) > 8000:
                    raise ValueError("group answers require bounded nonempty answer text")
        return value


class MasteryCardSkip(BaseModel):
    """A question the learner dropped instead of answering.

    The same shape of problem as :class:`MasteryCardAnswer`: the card outlives
    the turn that posed it, so "not this one" also arrives as the next turn's
    message. Naming the question is what keeps the runtime from abandoning
    whatever happens to be open by the time the turn starts.
    """

    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1)


MemoryReference = Literal["recent", "profile", "scope", "preferences", "summary"]


class TurnRequest(BaseModel):
    """Validated turn input; ``config`` contains capability options only."""

    model_config = ConfigDict(extra="forbid")

    content: str
    # Browser-minted causal identity for a newly submitted user row. A retry
    # can then distinguish its own persisted row from identical text sent in
    # another tab without relying on clocks or stale transcript baselines.
    client_submission_id: str | None = Field(default=None, min_length=1, max_length=100)
    capability: str | None = "chat"
    session_id: str | None = None
    tools: list[str] | None = None
    knowledge_bases: list[str] = Field(default_factory=list)
    language: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)

    history_references: list[str] = Field(default_factory=list)
    question_notebook_references: list[int] = Field(default_factory=list)
    # Retained for older clients; memory references are ignored at runtime.
    memory_references: list[MemoryReference] = Field(default_factory=list)
    attachments: list[TurnAttachment] = Field(default_factory=list)
    # Per-conversation narrowing of the workspace's skill and MCP selections.
    # Empty means inherit — everything the workspace allows — so a client that
    # never picks behaves exactly as it did before the pickers existed. A
    # non-empty list is intersected with the workspace allowlist, never added to
    # it: a conversation can narrow its own reach but never widen it.
    skills: list[str] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)

    persona: str | None = None
    # What this conversation is authoring ("skill", "persona", ...). Durable
    # session state like ``persona``: null/empty clears it. Unknown kinds are
    # ignored by the creator extension (see deeptutor.services.creations).
    create_target: str | None = Field(default=None, pattern=r"^$|^[a-z][a-z0-9_]{0,31}$")
    llm_selection: LLMSelection | None = None
    workspace_mode: str | None = None
    # Content workspace ownership; omitted means inherit, null/empty means the general workspace.
    workspace_id: str | None = None
    mastery_path_id: str | None = None
    #: What this mastery conversation is for — "outline" | "study" | "review".
    #: Durable session state (see
    #: :mod:`deeptutor.capabilities.mastery.mode`); an absent value is
    #: read as the ordinary study session every mastery conversation was
    #: before kinds existed.
    mastery_session_mode: str | None = None
    mastery_path_lease_managed: bool = False
    mastery_answer: MasteryCardAnswer | None = None
    mastery_skip: MasteryCardSkip | None = None
    # The last message the sender had on screen. A send whose parent already has
    # later turns continues after the newest of them; it never discards any.
    parent_message_id: int | None = None
    # The user message this one replaces. Only this field, or ``regenerate``,
    # discards later turns; the parent is then read from the replaced row.
    edited_message_id: int | None = None
    # The newest saved message the page holds; with ``edited_message_id``, among
    # those the edit discards, in any version. Anything newer refuses the edit.
    newest_seen_message_id: int | None = None

    # Runtime options are explicit and never passed to a capability schema.
    persist_user_message: bool = True
    regenerate: bool = False
    # A saved failed-turn Resend repeats the old request without changing the
    # conversation's current settings for future turns.
    preserve_session_preferences: bool = False
    # This turn runs in `capability` without making it the conversation's mode.
    capability_once: bool = False
    # Preserve the saved message ID in the SESSION event for clients.
    regenerated_from_message_id: int | str | None = None
    superseded_turn_id: str | None = None
    followup_question_context: dict[str, Any] | None = None
    selection_tutor_context: dict[str, Any] | None = None
    subagent_consult_budget: int | None = Field(default=None, ge=0)
    # Who answers this turn: ``subagent:<connection>``.
    answer_by: str | None = Field(default=None, pattern=r"^subagent:\S.*$")
    auto_route: bool | None = None

    @field_validator("answer_by", mode="before")
    @classmethod
    def _blank_answer_by_hands_back(cls, value: Any) -> Any:
        # Clients restate ``answer_by`` every turn and send "" to hand the
        # thread back to DeepTutor; the field stays set, so that still clears it.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("config")
    @classmethod
    def _forbid_runtime_keys_in_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        # A request field, or one spelled with a leading underscore, belongs on
        # the request itself. Other underscore keys such as ``_resource_reuse``
        # are turn-runtime hints the composer sends and the preparer pops.
        forbidden = sorted(key for key in value if key.lstrip("_") in cls.model_fields)
        if forbidden:
            raise ValueError(
                "Runtime turn options are not allowed in config; use explicit TurnRequest "
                f"fields instead ({', '.join(forbidden)})"
            )
        return value

    def to_payload(self) -> dict[str, Any]:
        """Return an execution payload while preserving omitted-field semantics."""

        return self.model_dump(mode="python", exclude_unset=True)


__all__ = [
    "LLMSelection",
    "MasteryCardAnswer",
    "MasteryCardSkip",
    "MemoryReference",
    "NewAttachment",
    "QUOTE_MAX_CHARS",
    "QuotedPassage",
    "SentAttachment",
    "TurnAttachment",
    "UploadId",
    "TurnRequest",
]
