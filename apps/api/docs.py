"""/api/docs/ (the reference page), /api/schema/ (OpenAPI 3) and /api/docs/example.py.

The page is made from the same OpenAPI schema programs can download, so the two never disagree.
It is public (no login): it holds no company data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import translation
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_GET
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.renderers import OpenApiJsonRenderer, OpenApiYamlRenderer

from apps.core.platform import brand_name

from . import webhooks
from .auth import FAILED_LIMIT
from .catalog import EVENTS, SCOPES, TEST_EVENT, grouped

EXAMPLE_FILE = Path(settings.BASE_DIR) / "examples" / "api_example.py"
RECEIVER_FILE = Path(settings.BASE_DIR) / "examples" / "webhook_receiver.py"

TAGS = [
    ("Key", "Key", "ti-key"),
    ("contacts", "Contacts", "ti-address-book"),
    ("channels", "Channels", "ti-plug-connected"),
    ("conversations", "Conversations", "ti-messages"),
    ("messages", "Messages", "ti-send"),
    ("pipelines", "Pipelines", "ti-layout-kanban"),
    ("deals", "Deals", "ti-currency-taka"),
    ("tickets", "Tickets", "ti-ticket"),
]
METHODS = ["get", "post", "patch", "put", "delete"]

# Example request bodies for the docs (curl samples).
EXAMPLES = {
    "contacts_create": {
        "full_name": "Rahim Uddin",
        "mobile": "01712345678",
        "email": "rahim@example.com",
        "tags": ["Website", "VIP"],
    },
    "contacts_partial_update": {"lifecycle_stage": "customer", "tags": ["VIP"]},
    "messages_create": {"channel": "<channel id>", "to": "+8801712345678", "text": "Your order has shipped."},
    "deals_create": {"title": "100 T-shirts", "value": "25000.00", "contact": "<contact id>"},
    "deals_partial_update": {"stage": "<stage id>"},
    "tickets_create": {"subject": "Refund request", "description": "Order #1042", "priority": "high"},
    "tickets_partial_update": {"status": "resolved"},
}

_cache: dict = {}


def schema_dict() -> dict:
    """The OpenAPI schema as plain JSON data (made once per process, in English)."""
    if "schema" not in _cache:
        with translation.override("en"):
            raw = SchemaGenerator().get_schema(request=None, public=True)
            _cache["schema"] = json.loads(OpenApiJsonRenderer().render(raw, renderer_context={}))
    return _cache["schema"]


def _with_server(schema: dict) -> dict:
    schema = dict(schema)
    schema["info"] = {**schema.get("info", {}), "title": f"{brand_name()} API"}
    schema["servers"] = [{"url": settings.SITE_URL}]
    return schema


@require_GET
def schema(request):
    data = _with_server(schema_dict())
    if request.GET.get("format") == "yaml":
        body = OpenApiYamlRenderer().render(data, renderer_context={})
        response = HttpResponse(body, content_type="application/yaml; charset=utf-8")
        response["Content-Disposition"] = 'inline; filename="openapi.yaml"'
        return response
    response = HttpResponse(json.dumps(data, indent=2), content_type="application/json")
    response["Content-Disposition"] = 'inline; filename="openapi.json"'
    return response


@require_GET
def example_file(request, name: str):
    path = {"api_example.py": EXAMPLE_FILE, "webhook_receiver.py": RECEIVER_FILE}.get(name)
    if path is None or not path.exists():
        raise Http404
    response = HttpResponse(path.read_text(encoding="utf-8"), content_type="text/plain; charset=utf-8")
    response["Content-Disposition"] = f'inline; filename="{name}"'
    return response


@require_GET
def docs_page(request):
    data = schema_dict()
    components = data.get("components", {}).get("schemas", {})
    base = settings.SITE_URL
    sections = {
        tag: {"tag": tag, "title": title, "icon": icon, "operations": []} for tag, title, icon in TAGS
    }
    for path, item in data.get("paths", {}).items():
        for method in METHODS:
            operation = item.get(method)
            if not operation:
                continue
            tag = (operation.get("tags") or ["other"])[0]
            section = sections.setdefault(
                tag, {"tag": tag, "title": tag.title(), "icon": "ti-api", "operations": []}
            )
            section["operations"].append(_operation(base, path, method, operation, components))
    with translation.override("en"):
        context = {
            "sections": [s for s in sections.values() if s["operations"]],
            "base_url": f"{base}/api/v1/",
            "site_url": base,
            "scopes": [(group, items) for group, items in grouped(SCOPES)],
            "events": [(group, items) for group, items in grouped(EVENTS)],
            "test_event": TEST_EVENT,
            "rate_limit": getattr(settings, "API_RATE_LIMIT", "120/min"),
            "failed_limit": FAILED_LIMIT,
            "retry_delays": [_duration(seconds) for seconds in webhooks.RETRY_DELAYS],
            "max_attempts": webhooks.MAX_ATTEMPTS,
            "failures_to_disable": webhooks.FAILURES_TO_DISABLE,
            "keep_days": webhooks.KEEP_DAYS,
            "example": EXAMPLE_FILE.read_text(encoding="utf-8") if EXAMPLE_FILE.exists() else "",
            "receiver": RECEIVER_FILE.read_text(encoding="utf-8") if RECEIVER_FILE.exists() else "",
            "sample_event": json.dumps(_sample_event(), indent=2),
        }
    return render(request, "api/docs.html", context)


def _duration(seconds: int) -> str:
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h"


def _sample_event() -> dict:
    return {
        "id": "8f0f8f9e-2a3b-4c5d-8e9f-0a1b2c3d4e5f",
        "event": "message.received",
        "created_at": "2026-12-14T09:30:00Z",
        "data": {
            "message": {
                "id": "1c2d3e4f-5a6b-7c8d-9e0f-a1b2c3d4e5f6",
                "conversation": "0b1c2d3e-4f5a-6b7c-8d9e-0f1a2b3c4d5e",
                "direction": "in",
                "sender": "contact",
                "sender_name": "Rahim Uddin",
                "kind": "text",
                "text": "Is my order on the way?",
                "status": "received",
                "error": "",
                "attachments": [],
                "created_at": "2026-12-14T09:30:00Z",
                "sent_at": None,
                "delivered_at": None,
                "read_at": None,
            }
        },
    }


# --- Turning the schema into rows -----------------------------------------------------------------
def _operation(base: str, path: str, method: str, operation: dict, components: dict) -> dict:
    op_id = operation.get("operationId", f"{method}_{path}")
    params = [p for p in operation.get("parameters", []) if p.get("in") in ("query", "path", "header")]
    body_schema = (
        operation.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
    )
    body_fields = _fields(_resolve(body_schema, components), components) if body_schema else []
    responses = []
    response_fields = []
    for code, answer in sorted(operation.get("responses", {}).items()):
        responses.append({"code": code, "description": answer.get("description", "")})
        content = answer.get("content", {}).get("application/json", {}).get("schema")
        if content and code in ("200", "201") and not response_fields:
            target = _resolve(content, components)
            if target.get("type") == "array":  # a list without pages
                target = _resolve(target.get("items", {}), components)
            elif "results" in target.get("properties", {}):  # a page: the rows' fields
                target = _resolve(target["properties"]["results"].get("items", {}), components)
            response_fields = _fields(target, components)
    example = EXAMPLES.get(op_id)
    return {
        "id": op_id,
        "method": method.upper(),
        "path": path,
        "summary": operation.get("summary", ""),
        "description": _text(operation.get("description", "")),
        "params": [
            {
                "name": p["name"],
                "where": p["in"],
                "type": _type(p.get("schema", {}), components),
                "required": p.get("required", False),
                "description": p.get("description", ""),
            }
            for p in params
        ],
        "body": body_fields,
        "response_fields": response_fields,
        "responses": responses,
        "curl": _curl(base, path, method, example),
    }


def _resolve(schema: dict | None, components: dict) -> dict:
    schema = schema or {}
    seen = 0
    while "$ref" in schema and seen < 10:
        schema = components.get(schema["$ref"].rsplit("/", 1)[-1], {})
        seen += 1
    if "allOf" in schema and len(schema["allOf"]) == 1:
        return _resolve(schema["allOf"][0], components)
    return schema


def _ref_name(schema: dict) -> str:
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "allOf" in schema and schema["allOf"] and "$ref" in schema["allOf"][0]:
        return schema["allOf"][0]["$ref"].rsplit("/", 1)[-1]
    return ""


def _type(schema: dict, components: dict) -> str:
    name = _ref_name(schema)
    target = _resolve(schema, components)
    if target.get("enum"):
        values = [v for v in target["enum"] if v not in ("", None)]
        return "one of: " + ", ".join(str(v) for v in values)
    if name and target.get("type", "object") == "object":
        return "object"
    kind = target.get("type", "")
    if kind == "array":
        return "list of " + _type(target.get("items", {}), components)
    fmt = target.get("format", "")
    label = {"uuid": "id", "date-time": "date-time", "date": "date", "decimal": "decimal (text)"}.get(
        fmt, kind
    )
    if schema.get("nullable") or target.get("nullable"):
        label += ", may be null"
    return label or "any"


def _fields(schema: dict, components: dict) -> list[dict]:
    required = set(schema.get("required", []))
    rows = []
    for name, prop in schema.get("properties", {}).items():
        target = _resolve(prop, components)
        rows.append(
            {
                "name": name,
                "type": _type(prop, components),
                "required": name in required,
                "description": prop.get("description") or target.get("description", ""),
                "read_only": prop.get("readOnly", False),
                "children": [child["name"] for child in _fields(target, components)]
                if target.get("properties")
                else [],
            }
        )
    return rows


def _curl(base: str, path: str, method: str, example: dict | None) -> str:
    url = base + re.sub(r"\{(\w+)\}", lambda m: "<" + m.group(1) + ">", path)
    lines = [
        f"curl{' -X ' + method.upper() if method != 'get' else ''} '{url}'",
        '  -H "Authorization: Bearer $CRM_API_KEY"',
    ]
    if method in ("post", "patch", "put"):
        lines.append('  -H "Content-Type: application/json"')
        if method == "post" and path.endswith("/messages/"):
            lines.append('  -H "Idempotency-Key: order-1042-shipped"')
        body = json.dumps(example or {}, ensure_ascii=False)
        lines.append(f"  -d '{body}'")
    return " \\\n".join(lines)


def _text(raw: str):
    """The little Markdown the descriptions use: `code`, * bullets, blank-line paragraphs."""
    if not raw:
        return ""
    out = []
    for block in raw.strip().split("\n\n"):
        lines = block.split("\n")
        if all(line.startswith("* ") for line in lines):
            items = "".join(f"<li>{_inline(line[2:])}</li>" for line in lines)
            out.append(f"<ul>{items}</ul>")
        else:
            out.append(f"<p>{_inline(' '.join(lines))}</p>")
    return mark_safe("".join(out))  # noqa: S308 - every piece is escaped in _inline


def _inline(text: str) -> str:
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escape(text))
