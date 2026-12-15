from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


ALL_REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
DEFAULT_REASONING_EFFORTS = frozenset(ALL_REASONING_EFFORTS)


@dataclass(frozen=True)
class ModelSpec:
    public_id: str
    upstream_id: str
    aliases: tuple[str, ...]
    allowed_efforts: frozenset[str]
    variant_efforts: tuple[str, ...]


_MODEL_SPECS = (
    ModelSpec(
        public_id="gpt-6-luna",
        upstream_id="gpt-6-luna",
        aliases=("gpt6-luna", "gpt-6-luna-latest"),
        allowed_efforts=frozenset(("none", "low", "medium", "high", "xhigh", "max")),
        variant_efforts=("max", "xhigh", "high", "medium", "low", "none"),
    ),
    ModelSpec(
        public_id="gpt-5.6-terra",
        upstream_id="gpt-5.6-terra",
        aliases=("gpt5.6-terra", "gpt-5.6-terra-latest"),
        allowed_efforts=frozenset(("none", "low", "medium", "high", "xhigh", "max")),
        variant_efforts=("max", "xhigh", "high", "medium", "low", "none"),
    ),
    ModelSpec(
        public_id="gpt-5.6-luna",
        upstream_id="gpt-5.6-luna",
        aliases=("gpt5.6-luna", "gpt-5.6-luna-latest"),
        allowed_efforts=frozenset(("none", "low", "medium", "high", "xhigh", "max")),
        variant_efforts=("max", "xhigh", "high", "medium", "low", "none"),
    ),
)

_SPECS_BY_UPSTREAM = {spec.upstream_id: spec for spec in _MODEL_SPECS}
_ALIASES = {}
for _spec in _MODEL_SPECS:
    _ALIASES[_spec.public_id] = _spec.upstream_id
    for _alias in _spec.aliases:
        _ALIASES[_alias] = _spec.upstream_id


def _strip_model_name(model: str | None) -> tuple[str, str | None]:
    if not isinstance(model, str):
        return "", None
    value = model.strip().lower()
    if not value:
        return "", None
    if ":" in value:
        base, maybe_effort = value.rsplit(":", 1)
        if maybe_effort in DEFAULT_REASONING_EFFORTS:
            return base, maybe_effort
    for separator in ("-", "_"):
        for effort in ALL_REASONING_EFFORTS:
            suffix = f"{separator}{effort}"
            if value.endswith(suffix):
                return value[: -len(suffix)], effort
    return value, None


def model_spec_for_name(model: str | None) -> ModelSpec | None:
    base, _ = _strip_model_name(model)
    upstream_id = _ALIASES.get(base)
    if not upstream_id:
        return None
    return _SPECS_BY_UPSTREAM.get(upstream_id)


class UnsupportedModelError(ValueError):
    pass


def normalize_model_name(model: str | None, debug_model: str | None = None) -> str:
    requested_name = model if isinstance(model, str) and model.strip() else "gpt-6-luna"
    requested_spec = model_spec_for_name(requested_name)
    if requested_spec is None:
        raise UnsupportedModelError(f"Model '{requested_name}' is not supported.")

    if isinstance(debug_model, str) and debug_model.strip():
        override_spec = model_spec_for_name(debug_model)
        if override_spec is None:
            raise UnsupportedModelError(f"Debug model '{debug_model}' is not supported.")
        return override_spec.upstream_id

    return requested_spec.upstream_id


def allowed_efforts_for_model(model: str | None) -> frozenset[str]:
    spec = model_spec_for_name(model)
    if spec is not None:
        return spec.allowed_efforts
    return DEFAULT_REASONING_EFFORTS


def extract_reasoning_from_model_name(model: str | None) -> dict[str, str] | None:
    _, effort = _strip_model_name(model)
    if not effort:
        return None
    return {"effort": effort}


def list_public_models(expose_reasoning_models: bool = False) -> list[str]:
    model_ids: list[str] = []
    for spec in _MODEL_SPECS:
        model_ids.append(spec.public_id)
        if expose_reasoning_models:
            model_ids.extend(f"{spec.public_id}-{effort}" for effort in spec.variant_efforts)
    return model_ids


def iter_public_models() -> Iterable[ModelSpec]:
    return _MODEL_SPECS
