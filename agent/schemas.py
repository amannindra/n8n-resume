"""Restricted action schema.

The model may ONLY emit one of these actions; nothing here can run shell/Python.
Each action is its own model with only its own REQUIRED fields (discriminated union), so a grammar-
constrained decoder cannot produce e.g. a click without coordinates or coordinates stuffed in `key`.
"""
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, TypeAdapter, field_validator

# Allow-list: the model cannot press arbitrary key combos (no ctrl+w, alt+f4, cmd-anything...).
ALLOWED_KEYS = ["Enter", "Tab", "Escape", "Backspace", "Delete", "ArrowDown", "ArrowUp",
                "ArrowLeft", "ArrowRight", "PageDown", "PageUp", "Home", "End", "ctrl+a", "ctrl+l"]
MAX_TEXT = 2000
MAX_WAIT_S = 10


class Click(BaseModel):
    action: Literal["click"]
    x: int = Field(ge=0, le=10000)
    y: int = Field(ge=0, le=10000)


class DoubleClick(BaseModel):
    action: Literal["double_click"]
    x: int = Field(ge=0, le=10000)
    y: int = Field(ge=0, le=10000)


class TripleClick(BaseModel):
    action: Literal["triple_click"]
    x: int = Field(ge=0, le=10000)
    y: int = Field(ge=0, le=10000)


class TypeText(BaseModel):
    action: Literal["type"]
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class PressKey(BaseModel):
    action: Literal["press_key"]
    key: Literal[tuple(ALLOWED_KEYS)]  # type: ignore[valid-type]


class Scroll(BaseModel):
    action: Literal["scroll"]
    direction: Literal["up", "down"]
    amount: int = Field(3, ge=1, le=10)


class Wait(BaseModel):
    action: Literal["wait"]
    seconds: float = Field(gt=0, le=MAX_WAIT_S)


class RequestHumanInput(BaseModel):
    action: Literal["request_human_input"]
    reason: str = Field(min_length=3, max_length=500)


class Finish(BaseModel):
    action: Literal["finish"]
    status: Literal["ready_for_review", "failed"]


Action = Annotated[
    Union[Click, DoubleClick, TripleClick, TypeText, PressKey, Scroll, Wait, RequestHumanInput, Finish],
    Field(discriminator="action"),
]
_adapter = TypeAdapter(Action)
POINTER_ACTIONS = {"click", "double_click", "triple_click"}


def parse_action(raw: str):
    """Validate a model's JSON output. Raises pydantic.ValidationError on any violation."""
    return _adapter.validate_json(raw)


def _inline_refs(node, defs):
    """Inline $ref/$defs and strip decoration so any grammar-based decoder can consume the schema."""
    if isinstance(node, dict):
        if "$ref" in node:
            return _inline_refs(defs[node["$ref"].split("/")[-1]], defs)
        return {k: _inline_refs(v, defs) for k, v in node.items()
                if k not in ("$defs", "title", "discriminator")}
    if isinstance(node, list):
        return [_inline_refs(v, defs) for v in node]
    return node


def action_json_schema() -> dict:
    """JSON schema for Ollama's `format`, so decoding is grammar-constrained instead of just prompted."""
    s = _adapter.json_schema()
    return _inline_refs(s, s.get("$defs", {}))
