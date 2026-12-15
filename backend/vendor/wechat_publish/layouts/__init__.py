"""Pluggable layout registry for wechat-publish."""

from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path
from typing import Any, Callable

LayoutRenderer = Callable[..., str]

_REGISTRY: dict[str, LayoutRenderer] = {}
_DESCRIPTIONS: dict[str, str] = {}
_LOADED = False


def _ensure_loaded() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True

    pkg_dir = Path(__file__).resolve().parent
    for module_info in pkgutil.iter_modules([str(pkg_dir)]):
        if module_info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        name = getattr(module, "LAYOUT_NAME", module_info.name)
        renderer = getattr(module, "render", None)
        if callable(renderer):
            _REGISTRY[name] = renderer
            _DESCRIPTIONS[name] = getattr(module, "LAYOUT_DESCRIPTION", "")
            for alias in getattr(module, "LAYOUT_ALIASES", ()):
                _REGISTRY[alias] = renderer


def list_layouts() -> list[tuple[str, str]]:
    _ensure_loaded()
    return sorted(_DESCRIPTIONS.items(), key=lambda item: item[0])


def get_layout(name: str) -> LayoutRenderer:
    _ensure_loaded()
    key = name.strip().lower()
    if key not in _REGISTRY:
        available = ", ".join(sorted(_DESCRIPTIONS.keys()))
        raise ValueError(f"Unknown layout '{name}'. Available layouts: {available}")
    return _REGISTRY[key]
