"""Data model for code-defined llm-d router feature sets.

Pure Python: no I/O, no DB. Later tasks render EPP configs from these
definitions and validate recipes against them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Literal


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


class RenderCtx:
    """Collects the plugins and profile entries features contribute to an EPP config.

    Plugins and profile entries carry a *stage*; the renderer emits them in stage
    order (stable within a stage) so the layout is the same however features are
    combined.
    """

    # Plugin stages, in output order.
    DECIDER, HANDLER, PREFILL_FILTER, DECODE_FILTER, PRODUCER, PRODUCER_LOAD, FILTER, SCORER, PICKER = range(9)

    def __init__(self, mode: str, served_model: str) -> None:
        self.mode = mode
        self.served_model = served_model
        self.precise = False
        self.plugins: list[tuple[int, dict]] = []
        self.data_layer: dict | None = None
        names = ("prefill", "decode") if mode == "pd" else ("default",)
        self.profiles: dict[str, list[tuple[int, dict]]] = {name: [] for name in names}

    @property
    def main_profile(self) -> str:
        """The profile that carries filters and scorers (``prefill`` in P/D)."""
        return "prefill" if self.mode == "pd" else "default"

    @property
    def prefix_producer_params(self) -> dict:
        """Parameters pointing a consumer at the precise producer, or none."""
        return {"prefixMatchInfoProducerName": "precise-prefix-cache-producer"} if self.precise else {}

    def add_plugin(self, stage: int, type_: str, parameters: dict | None = None) -> None:
        if any(p["type"] == type_ for _, p in self.plugins):
            return
        plugin: dict = {"type": type_}
        if parameters:
            plugin["parameters"] = parameters
        self.plugins.append((stage, plugin))

    def add_entry(self, profile: str, stage: int, ref: str, weight: int | None = None) -> None:
        entry: dict = {"pluginRef": ref}
        if weight is not None:
            entry["weight"] = weight
        self.profiles[profile].append((stage, entry))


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
    contribute: Callable[[dict, RenderCtx], None] | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class FeatureSet:
    name: str
    api_version: str
    features: dict[str, Feature]
    default_sidecar_args: tuple[str, ...]
    mode_defaults: dict[str, dict[str, dict]] = field(default_factory=dict)
    ha_mode: bool = False
