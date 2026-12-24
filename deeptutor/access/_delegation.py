"""Lazy delegation preserving the caller's positional and keyword arguments."""

import asyncio
from functools import wraps
from importlib import import_module
from typing import Awaitable, Callable, ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")


def _delegate(module: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Use a typed declaration's name and signature for a lazy upstream call."""

    def decorate(declaration: Callable[P, R]) -> Callable[P, R]:
        @wraps(declaration)
        def forward(*args: P.args, **kwargs: P.kwargs) -> R:
            from .entry import _casdoor

            backend = _casdoor()
            from .casdoor_adapters import dispatch

            handled, result = dispatch(backend, module, declaration.__name__, args, kwargs)
            if handled:
                return result
            implementation = getattr(import_module(module), declaration.__name__)
            return implementation(*args, **kwargs)

        forward.__delegate__ = (module, declaration.__name__)  # type: ignore[attr-defined]
        return forward

    return decorate


def _awaitable(
    sync: Callable[P, R],
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Give a delegated facade function an event-loop-safe awaitable variant.

    The Casdoor backend refuses synchronous remote checks on a running event
    loop. Under it, projections with a native async backend operation are
    awaited directly and the others run in a worker thread, where the
    synchronous interface is allowed.
    """
    module, name = sync.__delegate__  # type: ignore[attr-defined]
    facade = import_module(sync.__module__)

    def decorate(declaration: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @wraps(declaration)
        async def forward(*args: P.args, **kwargs: P.kwargs) -> R:
            from .entry import _casdoor

            # Look the facade function up per call so a replaced one is honored.
            function = getattr(facade, sync.__name__)
            backend = _casdoor()
            from .casdoor_adapters import adispatch

            handled, result = await adispatch(backend, module, name, args, kwargs)
            if handled:
                return result
            return await asyncio.to_thread(function, *args, **kwargs)

        return forward

    return decorate
