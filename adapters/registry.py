"""Name -> adapter class lookup, per category, so workspaces pick providers by config."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from adapters import base

CATEGORIES: dict[str, type] = {
    "techdata": base.TechDataProvider,
    "contacts": base.ContactProvider,
    "verify": base.EmailVerifier,
    "crm": base.CRM,
    "mail": base.Mailer,
    "linkedin": base.LinkedInChannel,
    "llm": base.LLM,
    "calendar": base.Calendar,
}

_REGISTRY: dict[str, dict[str, type]] = {c: {} for c in CATEGORIES}

T = TypeVar("T", bound=type)


def register(category: str, name: str) -> Callable[[T], T]:
    if category not in CATEGORIES:
        raise ValueError(f"unknown adapter category {category!r}")

    def deco(cls: T) -> T:
        if not issubclass(cls, CATEGORIES[category]):
            raise TypeError(f"{cls.__name__} must subclass {CATEGORIES[category].__name__}")
        if name in _REGISTRY[category]:
            raise ValueError(f"{category} adapter {name!r} already registered")
        _REGISTRY[category][name] = cls
        cls.name = name
        return cls

    return deco


def get(category: str, name: str) -> type:
    try:
        return _REGISTRY[category][name]
    except KeyError:
        available = sorted(_REGISTRY.get(category, {}))
        raise LookupError(f"no {category} adapter {name!r}; available: {available}") from None


def available(category: str) -> list[str]:
    return sorted(_REGISTRY[category])
