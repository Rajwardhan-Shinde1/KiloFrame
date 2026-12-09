"""Renderer plugins: get('blender'), all()."""
from __future__ import annotations

from .base import Renderer

_REGISTRY: dict[str, Renderer] = {}


def _load() -> None:
    if _REGISTRY:
        return
    from .blender import BlenderRenderer
    _REGISTRY["blender"] = BlenderRenderer()
    try:
        from .unreal import UnrealRenderer
        _REGISTRY["unreal"] = UnrealRenderer()
    except ImportError:  # until the Unreal plugin exists
        pass


def get(name: str) -> Renderer:
    _load()
    if name not in _REGISTRY:
        raise KeyError(f"unknown renderer {name!r}")
    return _REGISTRY[name]


def all() -> list[Renderer]:  # noqa: A001  (plan's name)
    _load()
    return list(_REGISTRY.values())
