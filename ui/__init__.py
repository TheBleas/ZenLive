"""ZenLive CustomTkinter kullanıcı arayüzü paketi."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .app import ZenLiveApp

__all__ = ["ZenLiveApp"]


def __getattr__(name: str):
    if name == "ZenLiveApp":
        from .app import ZenLiveApp

        return ZenLiveApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
