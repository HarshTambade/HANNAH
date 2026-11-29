"""A small, strict subset of JSON Schema for action parameters.

Supported: type (string, integer, number, boolean, array, object, null),
enum, const, pattern (full match), minLength, maxLength, minimum, maximum,
items, minItems, maxItems, properties, required and additionalProperties
(default false: an unknown parameter is an error, never ignored).

Booleans are not integers here, and a pattern must match the whole string.
"""
from __future__ import annotations

import re
from typing import Any, List

_TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def validate(schema: dict, value: Any, path: str = "params") -> List[str]:
    """Every way `value` breaks `schema`, as readable messages. Empty means valid."""
    errors: List[str] = []
    expected = schema.get("type")
    if expected is not None:
        kinds = expected if isinstance(expected, list) else [expected]
        if not any(_TYPES[kind](value) for kind in kinds):
            return [f"{path} must be {' or '.join(kinds)}"]
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path} must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path} must be one of {', '.join(map(str, schema['enum']))}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path} is shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path} is longer than {schema['maxLength']} characters")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            errors.append(f"{path} has a form that isn't allowed")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path} is below {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path} is above {schema['maximum']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path} needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path} allows at most {schema['maxItems']} items")
        if "items" in schema:
            for index, item in enumerate(value):
                errors += validate(schema["items"], item, f"{path}[{index}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}.{key} is required")
        extra = schema.get("additionalProperties", False)
        for key, item in value.items():
            if key in properties:
                errors += validate(properties[key], item, f"{path}.{key}")
            elif extra is False:
                errors.append(f"{path}.{key} isn't a known parameter")
            elif isinstance(extra, dict):
                errors += validate(extra, item, f"{path}.{key}")
    return errors


def obj(properties: dict, required: tuple = ()) -> dict:
    """Shorthand for a closed object schema."""
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}
