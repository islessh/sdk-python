from __future__ import annotations

import dataclasses
import types
import typing
from functools import cache
from typing import Any, Literal, TypeVar, Union, get_args, get_origin

T = TypeVar("T")

_MISSING = dataclasses.MISSING


@cache
def _fields(cls: type) -> tuple[tuple[str, str, Any, bool], ...]:
    hints = typing.get_type_hints(cls)
    out = []
    for field in dataclasses.fields(cls):
        required = field.default is _MISSING and field.default_factory is _MISSING
        out.append((field.name, field.metadata.get("json", field.name), hints[field.name], required))
    return tuple(out)


def _matches(cls: type, value: dict[str, Any]) -> bool:
    """True if every single-value `Literal` field of the class, such as `kind`, has that value."""
    return all(
        value.get(key) == get_args(hint)[0]
        for _, key, hint, _ in _fields(cls)
        if get_origin(hint) is Literal and len(get_args(hint)) == 1
    )


def decode(hint: Any, value: Any) -> Any:
    """Turn parsed JSON into the given type. Unknown fields are ignored, and a missing field becomes None."""
    if value is None:
        return None
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        if not isinstance(value, dict):
            return value
        args = {}
        for name, key, field_hint, required in _fields(hint):
            if key in value:
                args[name] = decode(field_hint, value[key])
            elif required:
                args[name] = None
        return hint(**args)
    origin = get_origin(hint)
    if origin is list and isinstance(value, list):
        (item,) = get_args(hint) or (Any,)
        return [decode(item, entry) for entry in value]
    if origin is dict and isinstance(value, dict):
        _, item = get_args(hint) or (Any, Any)
        return {key: decode(item, entry) for key, entry in value.items()}
    if origin is Union or origin is types.UnionType:
        options = [option for option in get_args(hint) if option is not type(None)]
        classes = [option for option in options if isinstance(option, type) and dataclasses.is_dataclass(option)]
        if classes and isinstance(value, dict):
            for cls in classes:
                if _matches(cls, value):
                    return decode(cls, value)
        if len(options) == 1:
            return decode(options[0], value)
    return value


def load(cls: type[T], value: Any) -> T:
    result: T = decode(cls, value)
    return result
