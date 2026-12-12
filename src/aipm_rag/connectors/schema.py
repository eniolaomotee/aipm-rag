"""A small JSON-schema check for operation arguments.

The model's arguments are checked here, on this side, before anything runs:
a provider's own schema enforcement is not relied on. Only a subset of JSON
schema is supported, and a schema that uses anything else is refused when
the operation is defined, so that no keyword is silently ignored.
"""

from __future__ import annotations

import math

SUPPORTED = frozenset(
    {
        "type",
        "description",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
    }
)

TYPES = ("object", "array", "string", "integer", "number", "boolean")


class SchemaError(ValueError):
    """An operation's argument schema is not one this module enforces."""


def check_schema(schema: dict, where: str = "schema") -> None:
    """Refuse a schema that would not be fully enforced.

    Every object must be closed (`additionalProperties: false`) and list all
    its properties as required: the same shape the strict modes of hosted
    models ask for, and no optional argument the model could leave out.
    """

    if not isinstance(schema, dict):
        raise SchemaError(f"{where}: a schema must be an object")

    unknown = set(schema) - SUPPORTED

    if unknown:
        raise SchemaError(f"{where}: unsupported keywords {sorted(unknown)}")

    kind = schema.get("type")

    if kind not in TYPES:
        raise SchemaError(f"{where}: type must be one of {', '.join(TYPES)}")

    if kind == "object":
        properties = schema.get("properties")

        if not isinstance(properties, dict):
            raise SchemaError(f"{where}: an object needs properties")

        if schema.get("additionalProperties") is not False:
            raise SchemaError(f"{where}: an object must set additionalProperties to false")

        if sorted(schema.get("required", [])) != sorted(properties):
            raise SchemaError(f"{where}: every property of an object must be required")

        for name, child in properties.items():
            check_schema(child, f"{where}.{name}")

    if kind == "array":
        if "items" not in schema:
            raise SchemaError(f"{where}: an array needs items")

        if "maxItems" not in schema:
            raise SchemaError(f"{where}: an array needs maxItems")

        check_schema(schema["items"], f"{where}[]")

    if "enum" in schema:
        allowed = schema["enum"]

        if not isinstance(allowed, list) or not allowed:
            raise SchemaError(f"{where}: enum must be a list with at least one value")

        if not all(_is(value, kind) for value in allowed):
            raise SchemaError(f"{where}: every enum value must be {'an' if kind[0] in 'aeiou' else 'a'} {kind}")

    if kind == "string" and "enum" not in schema and "maxLength" not in schema:
        raise SchemaError(f"{where}: a string needs maxLength or enum")


def problems(value: object, schema: dict, path: str = "arguments") -> list[str]:
    """What is wrong with `value`, by path. Empty when it matches. Values
    are never repeated: they can come from outside text."""

    found: list[str] = []
    kind = schema["type"]

    if not _is(value, kind):
        return [f"{path}: must be {'an' if kind[0] in 'aeiou' else 'a'} {kind}"]

    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{path}: must be one of the allowed values")

    if kind == "object":
        properties = schema["properties"]

        for name in value:
            if name not in properties:
                found.append(f"{path}: unknown field {name!r}" if _plain(name) else f"{path}: unknown field")

        for name, child in properties.items():
            if name not in value:
                found.append(f"{path}.{name}: is required")
            else:
                found.extend(problems(value[name], child, f"{path}.{name}"))

    elif kind == "array":
        if len(value) < schema.get("minItems", 0):
            found.append(f"{path}: needs at least {schema['minItems']} item(s)")

        if len(value) > schema["maxItems"]:
            found.append(f"{path}: takes at most {schema['maxItems']} item(s)")

        for index, item in enumerate(value):
            found.extend(problems(item, schema["items"], f"{path}[{index}]"))

    elif kind == "string":
        if len(value) < schema.get("minLength", 0):
            found.append(f"{path}: is too short")

        if "maxLength" in schema and len(value) > schema["maxLength"]:
            found.append(f"{path}: is too long")

    elif kind in ("integer", "number"):
        if "minimum" in schema and value < schema["minimum"]:
            found.append(f"{path}: is below {schema['minimum']}")

        if "maximum" in schema and value > schema["maximum"]:
            found.append(f"{path}: is above {schema['maximum']}")

    return found


def _is(value: object, kind: str) -> bool:
    # bool is an int in Python; JSON keeps them apart, and so does this.
    if kind == "object":
        return isinstance(value, dict) and all(isinstance(key, str) for key in value)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        # NaN and the infinities are not JSON numbers, and no limit holds
        # for NaN: every comparison with it is false.
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return isinstance(value, bool)


def _plain(name: str) -> bool:
    """Whether a field name is short and plain enough to repeat."""

    return len(name) <= 40 and name.replace("_", "").isalnum()
