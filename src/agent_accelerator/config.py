"""Legacy and versioned TOML evaluation settings, independent of the CLI."""

import tomllib
from math import isfinite
from pathlib import Path
from typing import Any

ADAPTERS = ("strands", "langgraph")
CONFIG_KEYS = ("adapter", "agent", "input_map", "output_map")
_REF_KEYS = ("agent", "input_map", "output_map")


class ConfigError(ValueError):
    """An unreadable or invalid config file; the message starts with the file path."""


def load_config(path: Path) -> dict[str, Any]:
    """Return explicitly configured settings; legacy files retain their original contract."""
    shown = Path(path).as_posix()
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"{shown}: file not found") from None
    except OSError as exc:
        raise ConfigError(f"{shown}: {exc.strerror or exc}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{shown}: {exc}") from None
    if "schema_version" in data:
        return _versioned_config(data, path)
    for key, value in data.items():
        if key not in CONFIG_KEYS:
            raise ConfigError(f"{shown}: unknown key {key!r}; allowed: {', '.join(CONFIG_KEYS)}")
        if not isinstance(value, str):
            raise ConfigError(f"{shown}: {key} must be a string, got {type(value).__name__}")
    if "adapter" in data and data["adapter"] not in ADAPTERS:
        raise ConfigError(f"{shown}: adapter must be one of {', '.join(ADAPTERS)}, got {data['adapter']!r}")
    for key in _REF_KEYS:
        if key in data and ":" not in data[key]:
            raise ConfigError(f"{shown}: {key} must be module:function, got {data[key]!r}")
    return dict(data)


# Version 1 deliberately excludes credentials, content capture and baseline
# activation. These settings can be consumed by CLI and future local tooling.
EVALUATION_KEYS = (
    "epochs", "max_samples", "case_timeout", "run_timeout", "scorer",
    "judge", "golden", "judge_rubric", "judge_baseline",
)
GATE_KEYS = (
    "strict", "max_new_failures", "max_pass_rate_drop", "max_error_rate_increase",
    "min_case_pass_rate", "max_p_value",
)
_POSITIVE_INT_KEYS = ("epochs", "max_samples", "case_timeout", "run_timeout")
_PATH_KEYS = ("golden", "judge_rubric", "judge_baseline")


def _versioned_config(data: dict[str, Any], path: Path) -> dict[str, Any]:
    def fail(message: str) -> None:
        raise ConfigError(f"{path.as_posix()}: {message}")

    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        fail("unsupported schema_version; expected integer 1")
    if set(data) - {"schema_version", "evaluation", "gate", *CONFIG_KEYS}:
        fail("unknown versioned configuration key")
    settings: dict[str, Any] = {}
    for key in CONFIG_KEYS:
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str):
            fail(f"{key} must be a string")
        if key == "adapter" and value not in ADAPTERS:
            fail("adapter must be strands or langgraph")
        if key in _REF_KEYS and ":" not in value:
            fail(f"{key} must be module:function")
        settings[key] = value
    for section, keys in (("evaluation", EVALUATION_KEYS), ("gate", GATE_KEYS)):
        values = data.get(section, {})
        if not isinstance(values, dict) or set(values) - set(keys):
            fail(f"invalid or unknown setting in [{section}]")
        for key, value in values.items():
            if key in _POSITIVE_INT_KEYS:
                if type(value) is not int or value < 1:
                    fail(f"{key} must be a positive integer")
            elif key == "max_new_failures":
                if type(value) is not int or value < 0:
                    fail(f"{key} must be a non-negative integer")
            elif key == "strict":
                if type(value) is not bool:
                    fail("strict must be a boolean")
            elif key == "scorer":
                if not isinstance(value, list) or not all(isinstance(v, str) and ":" in v for v in value):
                    fail("scorer must be an array of module:function strings")
            elif key == "judge" or key in _PATH_KEYS:
                if not isinstance(value, str) or not value.strip():
                    fail(f"{key} must be a non-empty string")
                if key in _PATH_KEYS:
                    value = path.absolute().parent / value
            else:
                if type(value) not in (int, float) or not 0 <= value <= 1 or not isfinite(value):
                    fail(f"{key} must be a finite proportion")
                if key in ("min_case_pass_rate", "max_p_value") and value == 0:
                    fail(f"{key} must be positive")
                if key == "max_p_value" and value == 1:
                    fail("max_p_value must be less than 1")
                value = float(value)
            settings[key] = value
    return settings
