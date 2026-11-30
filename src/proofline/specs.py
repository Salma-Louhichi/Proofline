"""Inputs about the app under test: user stories and a condensed OpenAPI view.

Agents get these as quoted data. The condensed OpenAPI text keeps every
operation, parameter, body field, constraint and documented status code, at
a fraction of the raw spec's tokens.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Self

import yaml
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from pathlib import Path


class AcceptanceCriterion(BaseModel):
    id: str = Field(pattern=r"^AC-\d{2}\.\d+$")
    text: str


class Story(BaseModel):
    id: str = Field(pattern=r"^US-\d{2}$")
    title: str
    story: str
    acceptance_criteria: list[AcceptanceCriterion]


class StorySet(BaseModel):
    app: str
    test_data: dict[str, Any] = Field(default_factory=dict)
    stories: list[Story]

    @classmethod
    def load(cls, path: Path) -> Self:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    @property
    def criteria(self) -> dict[str, AcceptanceCriterion]:
        return {ac.id: ac for s in self.stories for ac in s.acceptance_criteria}

    def story_of(self, criterion_id: str) -> Story:
        for story in self.stories:
            if any(ac.id == criterion_id for ac in story.acceptance_criteria):
                return story
        raise KeyError(criterion_id)

    def story_text(self, story_id: str) -> str:
        story = next((s for s in self.stories if s.id == story_id), None)
        if story is None:
            raise KeyError(story_id)
        criteria = [f"  {ac.id}: {ac.text}" for ac in story.acceptance_criteria]
        return "\n".join([f"{story.id} {story.title}: {story.story}", *criteria])

    def as_text(self) -> str:
        lines = [f"App: {self.app}", "Test data:", yaml.safe_dump(self.test_data).strip(), ""]
        for s in self.stories:
            lines.append(f"{s.id} {s.title}: {s.story}")
            lines += [f"  {ac.id}: {ac.text}" for ac in s.acceptance_criteria]
        return "\n".join(lines)


def _resolve(spec: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    seen = 0
    while "$ref" in node and seen < 10:
        path = node["$ref"].removeprefix("#/").split("/")
        target: Any = spec
        for part in path:
            target = target[part]
        node = target
        seen += 1
    return node


_CONSTRAINTS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength",
                "maxLength", "pattern", "enum", "default", "format")  # fmt: skip


def _num(value: Any) -> Any:
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _type_of(spec: dict[str, Any], schema: dict[str, Any], depth: int = 0) -> str:
    schema = _resolve(spec, schema)
    if "anyOf" in schema:
        return " | ".join(_type_of(spec, s, depth) for s in schema["anyOf"])
    kind = schema.get("type", "object")
    if kind == "array":
        return f"list[{_type_of(spec, schema.get('items', {}), depth)}]"
    if kind == "object" and "properties" in schema and depth < 2:
        return "{" + ", ".join(_fields(spec, schema, depth + 1)) + "}"
    if "title" in schema and kind == "object":
        return str(schema["title"])
    extras = [f"{k}={_num(schema[k])}" for k in _CONSTRAINTS if k in schema]
    return f"{kind}({', '.join(extras)})" if extras else str(kind)


def _fields(spec: dict[str, Any], schema: dict[str, Any], depth: int = 0) -> list[str]:
    required = set(schema.get("required", []))
    out = []
    for name, prop in schema.get("properties", {}).items():
        mark = "" if name in required else "?"
        out.append(f"{name}{mark}: {_type_of(spec, prop, depth)}")
    return out


def openapi_operations(spec: dict[str, Any]) -> list[tuple[str, str]]:
    """One compact text block per operation, keyed "METHOD /path"."""
    blocks: list[tuple[str, str]] = []
    for path, item in spec.get("paths", {}).items():
        for method, op in item.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            secured = " [auth: bearer]" if op.get("security") else ""
            key = f"{method.upper()} {path}"
            lines = [f"{key}{secured} — {op.get('summary', '')}"]
            if op.get("description"):
                lines.append(f"  about: {' '.join(str(op['description']).split())}")
            for param in op.get("parameters", []):
                param = _resolve(spec, param)
                req = "" if param.get("required") else "?"
                kind = _type_of(spec, param.get("schema", {}))
                lines.append(f"  {param['in']} {param['name']}{req}: {kind}")
            body = op.get("requestBody", {}).get("content", {}).get("application/json")
            if body:
                lines.append(f"  body: {_type_of(spec, body.get('schema', {}))}")
            for code, response in op.get("responses", {}).items():
                content = response.get("content", {}).get("application/json")
                shape = f" -> {_type_of(spec, content['schema'])}" if content else ""
                lines.append(f"  {code}: {response.get('description', '')}{shape}")
            blocks.append((key, "\n".join(lines)))
    return blocks


def condense_openapi(spec: dict[str, Any]) -> str:
    """A compact, model-friendly description of every operation."""
    info = spec.get("info", {})
    lines = [f"{info.get('title', 'API')} {info.get('version', '')}".strip()]
    if info.get("description"):
        lines.append(str(info["description"]).strip())
    for _key, block in openapi_operations(spec):
        lines.append("\n" + block)
    return "\n".join(lines)


def load_openapi(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data
