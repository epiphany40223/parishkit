"""The page document (``pk-page/1``), the pages list (``pk-pages/1``) and their schema.

The automation spec's "Page document schema" lists the members; this module
builds the documents and publishes a JSON Schema (draft 2020-12 subset) for
them, so scripts can check what they read (AUTO-R-005, AUTO-R-007). Members
may be added without a version change; removing or renaming one, or
changing its meaning, raises the version.

``validate`` checks a document against the schema with the small subset of
JSON Schema used here (``type``, ``enum``, ``properties``, ``required``,
``items``, ``additionalProperties``), so the shared package needs no
third-party validator.
"""

PAGE_SCHEMA = "pk-page/1"
PAGES_SCHEMA = "pk-pages/1"
HELP_SCHEMA = "pk-help/1"

OUTCOMES = ("saved", "refused", "invalid", "none")
NOTICE_LEVELS = ("success", "info", "warning", "error")
KINDS = ("page", "action", "status", "file")

_STRING = {"type": "string"}
_NULLABLE_STRING = {"type": ["string", "null"]}
_ARGS = {"type": "object", "additionalProperties": {"type": ["string", "array"]}}
_TARGET = {
    "type": "object",
    "properties": {
        "page": _NULLABLE_STRING,
        "args": _ARGS,
        "query": _ARGS,
        "url": _NULLABLE_STRING,
    },
}
_LINK = {
    "type": "object",
    "required": ["text"],
    "properties": {
        "text": _STRING,
        "page": _NULLABLE_STRING,
        "args": _ARGS,
        "query": _ARGS,
        "url": _NULLABLE_STRING,
    },
}
_CHOICE = {
    "type": "object",
    "required": ["value", "label"],
    "properties": {
        "value": _STRING,
        "label": _STRING,
        "disabled": {"type": "boolean"},
    },
}
_FIELD = {
    "type": "object",
    "required": ["name", "label", "type", "required", "errors"],
    "properties": {
        "name": _STRING,
        "label": _NULLABLE_STRING,
        "type": _STRING,
        "required": {"type": "boolean"},
        "value": {"type": ["string", "array", "null"]},
        "choices": {"type": "array", "items": _CHOICE},
        "multiple": {"type": "boolean"},
        "limits": {"type": "object"},
        "errors": {"type": "array", "items": _STRING},
        "disabled": {"type": "boolean"},
        "secret": {"type": "boolean"},
        "depends_on": {
            "type": "object",
            "required": ["field", "values"],
            "properties": {
                "field": _STRING,
                "values": {"type": "array", "items": _STRING},
                "except": {"type": "array", "items": _STRING},
            },
        },
    },
}
_SUBMITTER = {
    "type": "object",
    "required": ["label"],
    "properties": {
        "name": _NULLABLE_STRING,
        "value": _NULLABLE_STRING,
        "label": _STRING,
        "available": {"type": "boolean"},
        "reason": _NULLABLE_STRING,
        "temporary": {"type": "boolean"},
        "clears": {"type": "boolean"},
    },
}
_FORM = {
    "type": "object",
    "required": ["id", "method", "available", "fields", "hidden"],
    "properties": {
        "id": _STRING,
        "target": _TARGET,
        "method": {"enum": ["get", "post"]},
        "action_label": _NULLABLE_STRING,
        "submitters": {"type": "array", "items": _SUBMITTER},
        "available": {"type": "boolean"},
        "reason": _NULLABLE_STRING,
        "temporary": {"type": "boolean"},
        "prerequisites": {"type": "array", "items": _STRING},
        "confirm": _NULLABLE_STRING,
        "fields": {"type": "array", "items": _FIELD},
        "hidden": {
            "type": "object",
            "additionalProperties": {"type": ["string", "array"]},
        },
        "kept": {"type": "array", "items": _STRING},
    },
}
_TABLE = {
    "type": "object",
    "required": ["id", "columns", "rows"],
    "properties": {
        "id": _STRING,
        "caption": _NULLABLE_STRING,
        "columns": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "label"],
                "properties": {"id": _STRING, "label": _STRING},
            },
        },
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["cells"],
                "properties": {
                    "cells": {"type": "object"},
                    "links": {"type": "array", "items": _LINK},
                    "forms": {"type": "array", "items": _FORM},
                },
            },
        },
    },
}
_MENU = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["label", "entries"],
        "properties": {
            "label": _STRING,
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["text"],
                    "properties": {
                        "text": _STRING,
                        "page": _NULLABLE_STRING,
                        "args": _ARGS,
                        "available": {"type": "boolean"},
                        "reason": _NULLABLE_STRING,
                    },
                },
            },
        },
    },
}

# The JSON Schema of a pk-page/1 document.
SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": PAGE_SCHEMA,
    "type": "object",
    "required": ["schema", "ok", "correlation_id"],
    "properties": {
        "schema": {"enum": [PAGE_SCHEMA]},
        "ok": {"type": "boolean"},
        "error": {
            "type": "object",
            "required": ["code", "message"],
            "properties": {
                "code": _STRING,
                "message": _STRING,
                "reason": _NULLABLE_STRING,
                "detail": _NULLABLE_STRING,
                "request_key": _NULLABLE_STRING,
            },
        },
        "page": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": _NULLABLE_STRING,
                "args": _ARGS,
                "query": _ARGS,
                "title": _NULLABLE_STRING,
                "group": _NULLABLE_STRING,
            },
        },
        "status": {"type": ["integer", "null"]},
        "outcome": {
            "type": "object",
            "required": ["result"],
            "properties": {
                "result": {"enum": list(OUTCOMES)},
                "reason": _NULLABLE_STRING,
                "message": _NULLABLE_STRING,
                "status": {"type": ["integer", "null"]},
            },
        },
        "notices": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["level", "text"],
                "properties": {"level": {"enum": list(NOTICE_LEVELS)}, "text": _STRING},
            },
        },
        "live": {"type": "boolean"},
        "final": {"type": "boolean"},
        "data": {},
        "tables": {"type": "array", "items": _TABLE},
        "links": {"type": "array", "items": _LINK},
        "forms": {"type": "array", "items": _FORM},
        "outputs": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "value"],
                "properties": {
                    "name": _NULLABLE_STRING,
                    "label": _NULLABLE_STRING,
                    "value": _STRING,
                },
            },
        },
        "menu": _MENU,
        "session": {"type": ["object", "null"]},
        "correlation_id": _NULLABLE_STRING,
        "request_key": _NULLABLE_STRING,
    },
}

# The JSON Schema of a pk-pages/1 document.
PAGES_JSON_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": PAGES_SCHEMA,
    "type": "object",
    "required": ["schema", "pages"],
    "properties": {
        "schema": {"enum": [PAGES_SCHEMA]},
        "pages": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "kind", "args", "personal_data", "excluded"],
                "properties": {
                    "name": _STRING,
                    "kind": {"enum": list(KINDS)},
                    "title": _NULLABLE_STRING,
                    "group": _NULLABLE_STRING,
                    "purpose": _NULLABLE_STRING,
                    "role": _NULLABLE_STRING,
                    "args": {"type": "array", "items": _STRING},
                    "personal_data": {"type": ["boolean", "null"]},
                    "excluded": _NULLABLE_STRING,
                },
            },
        },
    },
}

_TYPES = {
    "string": str,
    "boolean": bool,
    "object": dict,
    "array": list,
    "null": type(None),
}


def _is(value, name):
    """Whether ``value`` has JSON type ``name`` (a bool is not an integer)."""
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


def validate(instance, schema=SCHEMA, path="$"):
    """Return the list of places where ``instance`` breaks ``schema``.

    An empty list means the document is valid. Only the JSON Schema
    keywords this module uses are understood.
    """
    problems = []
    kinds = schema.get("type")
    if kinds is not None:
        names = [kinds] if isinstance(kinds, str) else kinds
        if not any(_is(instance, name) for name in names):
            return [f"{path}: expected {'/'.join(names)}"]
    if "enum" in schema and instance not in schema["enum"]:
        problems.append(f"{path}: not one of {schema['enum']}")
    if isinstance(instance, dict):
        for name in schema.get("required", ()):
            if name not in instance:
                problems.append(f"{path}: missing {name}")
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties")
        for name, value in instance.items():
            if name in properties:
                problems += validate(value, properties[name], f"{path}.{name}")
            elif isinstance(extra, dict):
                problems += validate(value, extra, f"{path}.{name}")
            elif extra is False:
                problems.append(f"{path}: unexpected {name}")
    if isinstance(instance, list) and "items" in schema:
        for index, value in enumerate(instance):
            problems += validate(value, schema["items"], f"{path}[{index}]")
    return problems


def page_document(*, correlation_id, session, extracted, page, status, outcome=None):
    """One successful page document from the extractor's members.

    ``page`` holds the route ``name``, ``args`` and ``query``, plus the
    ``title`` and ``group`` the product's registry gives; the extracted
    title wins when the registry has none.
    """
    document = {
        "schema": PAGE_SCHEMA,
        "ok": True,
        "correlation_id": correlation_id,
        "session": session,
        "page": {
            **page,
            "title": page.get("title") or extracted.get("title"),
        },
        "status": status,
        "outcome": outcome or {"result": "none", "reason": None, "message": None},
    }
    for name in (
        "notices",
        "live",
        "tables",
        "links",
        "forms",
        "outputs",
        "menu",
        "data",
    ):
        if name in extracted:
            document[name] = extracted[name]
    return document


def error_document(*, correlation_id, session, code, message, **extra):
    """One failure document: ``ok`` false and a closed ``error`` code.

    ``extra`` may carry the page reached (``page``, ``status``, ``outcome``)
    and the error's closed ``reason``, the page's ``detail`` sentence or the
    request key; never exception text.
    """
    error = {"code": code, "message": message}
    for name in ("reason", "detail", "request_key"):
        if extra.get(name) is not None:
            error[name] = extra.pop(name)
        else:
            extra.pop(name, None)
    document = {
        "schema": PAGE_SCHEMA,
        "ok": False,
        "correlation_id": correlation_id,
        "session": session,
        "error": error,
    }
    document.update({name: value for name, value in extra.items() if value is not None})
    return document
