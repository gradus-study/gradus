"""Facade delegates retain omission and positional/keyword call compatibility."""

import asyncio
import importlib
import inspect
from unittest.mock import Mock

import pytest

from deeptutor.access import account, grants, knowledge, models, skills, tools

MODULES = (account, grants, knowledge, models, skills, tools)
DELEGATES = [
    pytest.param(module, name, id=f"{module.__name__}.{name}")
    for module in MODULES
    for name, binding in vars(module).items()
    if not name.startswith("_") and hasattr(binding, "__wrapped__") and name != "account_context"
]


@pytest.mark.parametrize(("module", "name"), DELEGATES)
def test_delegate_preserves_original_arguments(module, name, monkeypatch):
    declared = binding = getattr(module, name)
    if inspect.iscoroutinefunction(declared):
        # Awaitable variants forward to the same upstream function.
        name = name.removeprefix("a")

        def binding(*args, **kwargs):
            return asyncio.run(declared(*args, **kwargs))

    upstream_name = {
        "account": "context",
        "grants": "grants",
        "knowledge": "knowledge_access",
        "models": "model_access",
        "skills": "skill_access",
        "tools": "tool_access",
    }[module.__name__.rsplit(".", 1)[1]]
    upstream = importlib.import_module(f"deeptutor.multi_user.{upstream_name}")
    result = object()
    implementation = Mock(return_value=result)
    monkeypatch.setattr(upstream, name, implementation, raising=False)
    from deeptutor.access import casdoor_adapters
    monkeypatch.setattr(casdoor_adapters, 'dispatch',
                        lambda _b, _m, _n, a, kw: (True, implementation(*a, **kw)))
    async def dispatch(_b, _m, _n, a, kw):
        return True, implementation(*a, **kw)
    monkeypatch.setattr(casdoor_adapters, 'adispatch', dispatch)
    parameters = list(inspect.signature(declared).parameters.values())
    required = [p for p in parameters if p.default is inspect.Parameter.empty]
    args = tuple(object() for _p in required)
    cases = [(args, {}), ((), {p.name: arg for p, arg in zip(required, args)})]
    for parameter in parameters:
        if parameter.default is inspect.Parameter.empty:
            continue
        for value in (parameter.default, None, object()):
            cases.append((args, {parameter.name: value}))
            if parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD:
                cases.append(((*args, value), {}))
    for call_args, call_kwargs in cases:
        implementation.reset_mock()
        assert binding(*call_args, **call_kwargs) is result
        implementation.assert_called_once_with(*call_args, **call_kwargs)


@pytest.mark.parametrize(
    ("module", "names"),
    [
        (grants, ("save_grant", "DefaultGrantStore", "grant_path")),
        (knowledge, ("KbDocumentToc",)),
        (skills, ("assigned_skill_detail",)),
    ],
)
def test_privileged_operations_are_absent_from_facades(module, names):
    for name in names:
        assert not hasattr(module, name)


def test_individual_grant_query_does_not_expose_a_path(mu_isolated_root):
    from deeptutor.access.entry import Forbidden

    with pytest.raises(Forbidden):
        grants.has_individual_grant("missing")
