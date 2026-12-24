"""Retrieval material vocabulary from the published evidence contract."""

from dataclasses import dataclass

VALID_TYPES = frozenset(
    {"定义", "定理陈述", "证明", "例题", "应用", "习题", "图表/插图", "其他"}
)
#: The types to ask for when none were chosen: all but exercises, which academic affairs supplies.
FALLBACK_CONTENT_TYPES = ("定义", "定理陈述", "证明", "例题", "应用", "图表/插图", "其他")


@dataclass(frozen=True)
class IntentSpec:
    """The material request retained for observability."""

    intent_id: str
    required_types: tuple[str, ...]
    intent_text: str
    provisional: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "required_types", tuple(self.required_types))
