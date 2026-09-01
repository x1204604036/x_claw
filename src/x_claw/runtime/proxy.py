"""Lazy object references used by domain runtime modules."""

from __future__ import annotations

from threading import RLock
from typing import Callable, Generic, TypeVar, cast
from weakref import WeakSet


T = TypeVar("T")
_UNRESOLVED = object()
_proxies: WeakSet[LazyProxy] = WeakSet()


class LazyProxy(Generic[T]):
    """Resolve one shared target on first meaningful use."""

    __slots__ = ("_name", "_resolver", "_target", "_lock", "__weakref__")

    def __init__(self, name: str, resolver: Callable[[], T]) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_resolver", resolver)
        object.__setattr__(self, "_target", _UNRESOLVED)
        object.__setattr__(self, "_lock", RLock())
        _proxies.add(self)

    def resolve(self) -> T:
        target = object.__getattribute__(self, "_target")
        if target is _UNRESOLVED:
            lock = object.__getattribute__(self, "_lock")
            with lock:
                target = object.__getattribute__(self, "_target")
                if target is _UNRESOLVED:
                    resolver = object.__getattribute__(self, "_resolver")
                    target = resolver()
                    object.__setattr__(self, "_target", target)
        return cast(T, target)

    def __getattr__(self, name: str):
        return getattr(self.resolve(), name)

    def __repr__(self) -> str:
        name = object.__getattribute__(self, "_name")
        target = object.__getattribute__(self, "_target")
        if target is _UNRESOLVED:
            return f"<LazyProxy {name} unresolved>"
        return f"<LazyProxy {name} resolved={target!r}>"

    def _reset(self) -> None:
        with object.__getattribute__(self, "_lock"):
            object.__setattr__(self, "_target", _UNRESOLVED)


def reset_all_proxies() -> None:
    for proxy in tuple(_proxies):
        proxy._reset()
