"""Data model for code-defined llm-d router feature sets.

Pure Python: no I/O, no DB. Later tasks render EPP configs from these
definitions and validate recipes against them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal


class _Never:
    """Sentinel for ``omit_when``: the parameter is always rendered."""

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return "NEVER"


NEVER = _Never()

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def version_tuple(version: str) -> tuple[int, int, int]:
    """Parse ``v1.1.0`` / ``1.1.0-mirror`` into ``(1, 1, 0)``."""
    core = str(version or "").strip().split("-", 1)[0]
    match = _VERSION_RE.match(core)
    if not match:
        raise ValueError(f"Unreadable chart version '{version}'")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


@dataclass(frozen=True)
class InputField:
    name: str
    kind: Literal["int", "float", "bool", "choice"]
    default: Any
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = ()
    required: bool = False
    min_chart_version: str | None = None
    omit_when: Any = NEVER

    def is_rendered(self, value: Any) -> bool:
        """False when the value equals ``omit_when`` (parameter left out)."""
        return self.omit_when is NEVER or value != self.omit_when


@dataclass(frozen=True)
class Feature:
    key: str
    label_key: str
    modes: frozenset[str]
    fields: tuple[InputField, ...]
    requires_any: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    single_epp: bool = False
    serving_change: bool = False
    mandatory_in: frozenset[str] = frozenset()


@dataclass(frozen=True)
class FeatureSet:
    name: str
    api_version: str
    features: dict[str, Feature]
    default_sidecar_args: tuple[str, ...]
    mode_defaults: dict[str, dict[str, dict]] = field(default_factory=dict)
    ha_mode: bool = False
