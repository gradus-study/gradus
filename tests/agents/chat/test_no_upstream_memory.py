"""Retired upstream memory tools are not part of the runtime tool catalog."""

from deeptutor.agents._shared.tool_composition import AUTO_MOUNTED_TOOLS
from deeptutor.tools.builtin_specs import BUILTIN_TOOL_NAMES


def test_memory_tools_are_not_registered_or_auto_mounted() -> None:
    assert {"read_memory", "write_memory"}.isdisjoint(BUILTIN_TOOL_NAMES)
    assert {"read_memory", "write_memory"}.isdisjoint(AUTO_MOUNTED_TOOLS)
