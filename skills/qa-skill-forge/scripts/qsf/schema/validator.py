"""Zero-dependency JSON Schema Draft 2020-12 subset validator (stdlib only).

Supported keywords:
  type, const, enum, required, properties, patternProperties, additionalProperties,
  items, minItems, maxItems, uniqueItems, minLength, maxLength, pattern,
  minimum, maximum, exclusiveMinimum, exclusiveMaximum,
  $ref (local #/...), $defs, allOf, anyOf, oneOf, not, if/then/else,
  minProperties, maxProperties.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ValidationIssue:
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


class SchemaValidationError(ValueError):
    """Raised when schema itself is malformed or an unresolved $ref is encountered."""


def load_schema(path: str | Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise SchemaValidationError(f"schema at {path} must be a JSON object")
    return data


def _resolve_ref(ref: str, root: dict[str, Any]) -> Any:
    if not ref.startswith("#"):
        raise SchemaValidationError(f"external $ref not supported: {ref}")
    if ref == "#":
        return root
    parts = ref[2:].split("/") if ref.startswith("#/") else []
    cur: Any = root
    for raw_part in parts:
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise SchemaValidationError(f"unresolved $ref: {ref}")
    return cur


def _is_type(instance: Any, expected: str) -> bool:
    if expected == "null":
        return instance is None
    if expected == "boolean":
        return isinstance(instance, bool)
    if expected == "integer":
        return isinstance(instance, int) and not isinstance(instance, bool)
    if expected == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    if expected == "string":
        return isinstance(instance, str)
    if expected == "array":
        return isinstance(instance, list)
    if expected == "object":
        return isinstance(instance, dict)
    raise SchemaValidationError(f"unknown JSON Schema type: {expected}")


def _join_path(base: str, segment: str | int) -> str:
    if isinstance(segment, int):
        return f"{base}[{segment}]"
    return f"{base}.{segment}" if base != "$" else f"$.{segment}"


def _canonical_json(val: Any) -> str:
    return json.dumps(val, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _validate_node(
    instance: Any,
    schema: Any,
    root: dict[str, Any],
    path: str,
) -> list[ValidationIssue]:
    if isinstance(schema, bool):
        return [] if schema else [ValidationIssue(path, "value disallowed by false schema")]
    if not isinstance(schema, dict):
        raise SchemaValidationError(f"invalid schema node at {path}: expected object or bool")

    issues: list[ValidationIssue] = []

    if "$ref" in schema:
        target = _resolve_ref(schema["$ref"], root)
        issues.extend(_validate_node(instance, target, root, path))
        # Draft 2020-12 allows sibling keywords alongside $ref.

    if "type" in schema:
        t = schema["type"]
        allowed_types = [t] if isinstance(t, str) else list(t)
        if not any(_is_type(instance, item) for item in allowed_types):
            actual = "null" if instance is None else type(instance).__name__
            issues.append(
                ValidationIssue(path, f"expected type {'|'.join(allowed_types)}, got {actual}")
            )
            return issues

    if "const" in schema:
        expected_const = schema["const"]
        if type(instance) is not type(expected_const) or instance != expected_const:
            # Handle int/float equivalence only for numbers, never bool vs int
            if not (
                isinstance(instance, (int, float))
                and isinstance(expected_const, (int, float))
                and not isinstance(instance, bool)
                and not isinstance(expected_const, bool)
                and instance == expected_const
            ):
                issues.append(ValidationIssue(path, f"must equal constant {expected_const!r}"))

    if "enum" in schema:
        matched = False
        for candidate in schema["enum"]:
            if isinstance(instance, bool) != isinstance(candidate, bool):
                continue
            if instance == candidate:
                matched = True
                break
        if not matched:
            issues.append(ValidationIssue(path, f"value {instance!r} not in enum {schema['enum']!r}"))

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            issues.append(
                ValidationIssue(path, f"string length {len(instance)} < minLength {schema['minLength']}")
            )
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            issues.append(
                ValidationIssue(path, f"string length {len(instance)} > maxLength {schema['maxLength']}")
            )
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            issues.append(
                ValidationIssue(path, f"string {instance!r} does not match pattern {schema['pattern']!r}")
            )

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            issues.append(ValidationIssue(path, f"value {instance} < minimum {schema['minimum']}"))
        if "maximum" in schema and instance > schema["maximum"]:
            issues.append(ValidationIssue(path, f"value {instance} > maximum {schema['maximum']}"))
        if "exclusiveMinimum" in schema and instance <= schema["exclusiveMinimum"]:
            issues.append(
                ValidationIssue(path, f"value {instance} <= exclusiveMinimum {schema['exclusiveMinimum']}")
            )
        if "exclusiveMaximum" in schema and instance >= schema["exclusiveMaximum"]:
            issues.append(
                ValidationIssue(path, f"value {instance} >= exclusiveMaximum {schema['exclusiveMaximum']}")
            )

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            issues.append(
                ValidationIssue(path, f"array length {len(instance)} < minItems {schema['minItems']}")
            )
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            issues.append(
                ValidationIssue(path, f"array length {len(instance)} > maxItems {schema['maxItems']}")
            )
        if schema.get("uniqueItems"):
            seen: set[str] = set()
            for idx, item in enumerate(instance):
                key = _canonical_json(item)
                if key in seen:
                    issues.append(ValidationIssue(_join_path(path, idx), "duplicate array item"))
                seen.add(key)
        if "items" in schema:
            item_schema = schema["items"]
            for idx, item in enumerate(instance):
                issues.extend(_validate_node(item, item_schema, root, _join_path(path, idx)))

    if isinstance(instance, dict):
        if "minProperties" in schema and len(instance) < schema["minProperties"]:
            issues.append(
                ValidationIssue(
                    path, f"object has {len(instance)} properties < minProperties {schema['minProperties']}"
                )
            )
        if "maxProperties" in schema and len(instance) > schema["maxProperties"]:
            issues.append(
                ValidationIssue(
                    path, f"object has {len(instance)} properties > maxProperties {schema['maxProperties']}"
                )
            )
        for req in schema.get("required", []):
            if req not in instance:
                issues.append(ValidationIssue(_join_path(path, req), "missing required property"))

        props = schema.get("properties", {})
        pat_props = schema.get("patternProperties", {})
        addl = schema.get("additionalProperties", True)

        for k, v in instance.items():
            matched_prop = False
            if k in props:
                matched_prop = True
                issues.extend(_validate_node(v, props[k], root, _join_path(path, k)))
            for pat, sub_schema in pat_props.items():
                if re.search(pat, k) is not None:
                    matched_prop = True
                    issues.extend(_validate_node(v, sub_schema, root, _join_path(path, k)))
            if not matched_prop:
                if addl is False:
                    issues.append(ValidationIssue(_join_path(path, k), "additional property not allowed"))
                elif isinstance(addl, dict):
                    issues.extend(_validate_node(v, addl, root, _join_path(path, k)))

    if "allOf" in schema:
        for sub in schema["allOf"]:
            issues.extend(_validate_node(instance, sub, root, path))

    if "anyOf" in schema:
        if not any(len(_validate_node(instance, sub, root, path)) == 0 for sub in schema["anyOf"]):
            issues.append(ValidationIssue(path, "value did not match any schema in anyOf"))

    if "oneOf" in schema:
        matches = sum(1 for sub in schema["oneOf"] if len(_validate_node(instance, sub, root, path)) == 0)
        if matches != 1:
            issues.append(
                ValidationIssue(path, f"value matched {matches} schemas in oneOf (expected exactly 1)")
            )

    if "not" in schema:
        if len(_validate_node(instance, schema["not"], root, path)) == 0:
            issues.append(ValidationIssue(path, "value must not match schema in 'not'"))

    if "if" in schema:
        if len(_validate_node(instance, schema["if"], root, path)) == 0:
            if "then" in schema:
                issues.extend(_validate_node(instance, schema["then"], root, path))
        else:
            if "else" in schema:
                issues.extend(_validate_node(instance, schema["else"], root, path))

    return issues


def validate(instance: Any, schema: dict[str, Any]) -> list[ValidationIssue]:
    """Validate `instance` against `schema`, returning a list of ValidationIssues."""
    return _validate_node(instance, schema, schema, "$")
