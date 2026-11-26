"""Source name -> Flagsmith name, and value coercion."""

from __future__ import annotations

import re
from typing import Any

PREFIXES = ("ENABLE_", "FEATURE_", "FF_", "USE_")
TRUE_STRINGS = {"true", "1", "yes", "y", "on", "t"}
FALSE_STRINGS = {"false", "0", "no", "n", "off", "f", ""}


def to_flagsmith_name(source_name: str) -> str:
    """ENABLE_NEW_SEARCH -> new_search; settings.SHOW_BANNER -> show_banner;
    app.config["FF_DarkMode"] -> dark_mode."""
    name = source_name
    m = re.search(r"""\[\s*["']([^"']+)["']\s*\]\s*$""", name)
    if m:
        name = m.group(1)
    name = name.rsplit(".", 1)[-1]
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)  # camelCase -> snake
    name = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper()
    for p in PREFIXES:
        if name.startswith(p) and len(name) > len(p):
            name = name[len(p) :]
            break
    return name.lower()


def coerce(value: Any, value_type: str) -> Any:
    """Coerce a raw value (often a string from env files) to its typed form.
    Returns None for None. Raises ValueError if it cannot be coerced."""
    if value is None:
        return None
    if value_type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        s = str(value).strip().lower()
        if s in TRUE_STRINGS:
            return True
        if s in FALSE_STRINGS:
            return False
        raise ValueError(f"not a boolean: {value!r}")
    if value_type == "int":
        if isinstance(value, bool):
            raise ValueError("bool is not int")
        return int(str(value).strip())
    if value_type == "float":
        return float(str(value).strip())
    if value_type == "str":
        return str(value)
    raise ValueError(f"unknown value_type {value_type!r}")


def values_match(old: Any, new: Any, value_type: str) -> bool:
    try:
        return coerce(old, value_type) == coerce(new, value_type)
    except ValueError:
        return False
