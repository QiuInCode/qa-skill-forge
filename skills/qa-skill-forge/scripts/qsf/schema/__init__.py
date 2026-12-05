"""Zero-dependency JSON Schema Draft 2020-12 subset validator."""

from .validator import SchemaValidationError, ValidationIssue, load_schema, validate

__all__ = ["SchemaValidationError", "ValidationIssue", "load_schema", "validate"]
