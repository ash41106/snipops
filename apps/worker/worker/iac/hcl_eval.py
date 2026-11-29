"""Best-effort partial evaluator for HCL expressions (Terraform semantics subset).

Used by the AST indexer to resolve tag maps (``merge(local.common_tags, {...})``), expand
``count`` / ``for_each`` instances and compare HCL values with live cloud attributes. Anything that
cannot be known statically (resource attributes, data sources, unknown variables) evaluates to
:data:`UNKNOWN`; templates with unknown parts evaluate to a :class:`PartialStr` that can still be
*matched* against a concrete value (``"prod-${each.key}-worker"`` vs ``"prod-analytics-worker"``
captures ``each.key = "analytics"``). Merges with unknown inputs keep the keys that are certain in a
:class:`PartialMap`.

The evaluator never raises on type errors: Terraform would reject such configurations, and the
mapper only needs a sound "known / unknown" answer.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from worker.iac.hcl_parser import (
    BinaryOpExpr,
    ConditionalExpr,
    DirectivePart,
    Expr,
    ForExpr,
    FunctionCallExpr,
    GetAttrExpr,
    IndexExpr,
    InterpolationPart,
    LiteralExpr,
    ObjectExpr,
    ParenExpr,
    SplatExpr,
    TemplateExpr,
    TupleExpr,
    UnaryOpExpr,
    VariableExpr,
)

__all__ = [
    "MISSING",
    "UNKNOWN",
    "ChildScope",
    "LazyNamespace",
    "MapScope",
    "Missing",
    "PartialMap",
    "PartialStr",
    "Scope",
    "Unknown",
    "UnknownPart",
    "evaluate",
    "get_attr",
    "index_value",
    "is_known",
    "to_template_string",
    "values_equal",
]


class Unknown:
    """A value that cannot be determined statically."""

    __slots__ = ("reason",)

    def __init__(self, reason: str = "unknown") -> None:
        self.reason = reason

    def __repr__(self) -> str:
        return f"<unknown: {self.reason}>"


class Missing(Unknown):
    """Attribute/key absent from a known object (an error in Terraform; ``try()`` skips it)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return f"<missing: {self.reason}>"


UNKNOWN = Unknown()
MISSING = Missing("missing key")


@dataclass(frozen=True, slots=True)
class UnknownPart:
    source: str  # raw expression text of the unknown interpolation, e.g. "each.key"


@dataclass(frozen=True, slots=True)
class PartialStr:
    """A string template with unknown segments."""

    parts: tuple[str | UnknownPart, ...]

    def pattern(self) -> re.Pattern[str]:
        regex = []
        for part in self.parts:
            regex.append(re.escape(part) if isinstance(part, str) else "(.+?)")
        return re.compile("^" + "".join(regex) + "$", re.DOTALL)

    def match(self, value: str) -> dict[str, str] | None:
        """Captured values per unknown segment source (e.g. ``{"each.key": "analytics"}``)."""
        found = self.pattern().match(value)
        if found is None:
            return None
        captures: dict[str, str] = {}
        index = 1
        for part in self.parts:
            if isinstance(part, UnknownPart):
                captures.setdefault(part.source, found.group(index))
                index += 1
        return captures

    @property
    def literal_chars(self) -> int:
        return sum(len(part) for part in self.parts if isinstance(part, str))

    def __str__(self) -> str:
        return "".join(part if isinstance(part, str) else "${" + part.source + "}" for part in self.parts)


@dataclass(frozen=True, slots=True)
class PartialMap:
    """An object whose listed keys are certain but which may contain other (unknown) keys."""

    known: Mapping[str, Any]


class Scope(Protocol):
    def lookup(self, name: str) -> Any: ...


class LazyNamespace:
    """``var`` / ``local`` namespace evaluated on demand with cycle protection."""

    def __init__(self, resolver: Callable[[str], Any], *, label: str) -> None:
        self._resolver = resolver
        self._cache: dict[str, Any] = {}
        self._in_progress: set[str] = set()
        self.label = label

    def get(self, name: str) -> Any:
        if name in self._cache:
            return self._cache[name]
        if name in self._in_progress:
            return Unknown(f"cycle via {self.label}.{name}")
        self._in_progress.add(name)
        try:
            value = self._resolver(name)
        finally:
            self._in_progress.discard(name)
        self._cache[name] = value
        return value


class MapScope:
    """A scope backed by a plain mapping of root names."""

    def __init__(self, roots: Mapping[str, Any] | None = None) -> None:
        self._roots = dict(roots or {})

    def lookup(self, name: str) -> Any:
        return self._roots.get(name, Unknown(f"{name} not in scope"))


class ChildScope:
    """Adds ``for``-expression symbols on top of a parent scope."""

    def __init__(self, parent: Scope, symbols: Mapping[str, Any]) -> None:
        self._parent = parent
        self._symbols = dict(symbols)

    def lookup(self, name: str) -> Any:
        if name in self._symbols:
            return self._symbols[name]
        return self._parent.lookup(name)


def is_known(value: Any) -> bool:
    """True for fully known values (no Unknown / PartialStr / PartialMap anywhere inside)."""
    if isinstance(value, Unknown | PartialStr | PartialMap | LazyNamespace):
        return False
    if isinstance(value, list):
        return all(is_known(item) for item in value)
    if isinstance(value, dict):
        return all(is_known(item) for item in value.values())
    return True


def get_attr(value: Any, name: str) -> Any:
    if isinstance(value, LazyNamespace):
        return value.get(name)
    if isinstance(value, dict):
        return value[name] if name in value else Missing(f"no attribute {name!r}")
    if isinstance(value, PartialMap):
        return value.known.get(name, Unknown(f"{name} not known in partial object"))
    if isinstance(value, Unknown):
        return value
    return Unknown(f"cannot read attribute {name!r} of {type(value).__name__}")


def index_value(value: Any, key: Any) -> Any:
    if isinstance(key, Unknown | PartialStr):
        return Unknown("unknown index")
    if isinstance(value, list):
        if isinstance(key, bool) or not isinstance(key, int | float):
            return Unknown("non-numeric list index")
        position = int(key)
        if 0 <= position < len(value):
            return value[position]
        return Missing(f"index {position} out of range")
    if isinstance(value, dict | PartialMap | LazyNamespace):
        if isinstance(key, bool) or not isinstance(key, str | int | float):
            return Unknown("invalid map key")
        return get_attr(value, _key_str(key))
    if isinstance(value, Unknown):
        return value
    return Unknown("cannot index value")


def _key_str(key: Any) -> str:
    if isinstance(key, float) and key.is_integer():
        return str(int(key))
    return str(key)


def to_template_string(value: Any) -> str | None:
    """Terraform's string conversion for template interpolation (None when not convertible)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, str):
        return value
    return None


def values_equal(left: Any, right: Any) -> bool:
    """Equality used to compare HCL values with live cloud values (case-insensitive strings)."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, int | float) and isinstance(right, int | float):
        return math.isclose(float(left), float(right))
    if isinstance(left, str) and isinstance(right, int | float):
        return _numeric_str_equal(left, right)
    if isinstance(right, str) and isinstance(left, int | float):
        return _numeric_str_equal(right, left)
    if isinstance(left, str) and isinstance(right, str):
        return left.strip().lower() == right.strip().lower()
    return bool(left == right)


def _numeric_str_equal(text: str, number: int | float) -> bool:
    try:
        return math.isclose(float(text), float(number))
    except ValueError:
        return False


# --------------------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------------------


def evaluate(expr: Expr, scope: Scope) -> Any:
    """Evaluate ``expr`` in ``scope``; never raises for semantic errors."""
    try:
        return _eval(expr, scope, 0)
    except RecursionError:
        return Unknown("expression too deep")


def _eval(expr: Expr, scope: Scope, depth: int) -> Any:
    if depth > 200:
        return Unknown("expression too deep")
    depth += 1
    if isinstance(expr, LiteralExpr):
        return expr.value
    if isinstance(expr, ParenExpr):
        return _eval(expr.inner, scope, depth)
    if isinstance(expr, TemplateExpr):
        return _eval_template(expr, scope, depth)
    if isinstance(expr, TupleExpr):
        return [_eval(item, scope, depth) for item in expr.items]
    if isinstance(expr, ObjectExpr):
        return _eval_object(expr, scope, depth)
    if isinstance(expr, VariableExpr):
        return scope.lookup(expr.name)
    if isinstance(expr, GetAttrExpr):
        return get_attr(_eval(expr.source, scope, depth), expr.name)
    if isinstance(expr, IndexExpr):
        return index_value(_eval(expr.source, scope, depth), _eval(expr.key, scope, depth))
    if isinstance(expr, SplatExpr):
        return _eval_splat(expr, scope, depth)
    if isinstance(expr, FunctionCallExpr):
        return _eval_call(expr, scope, depth)
    if isinstance(expr, ConditionalExpr):
        condition = _eval(expr.condition, scope, depth)
        if condition is True:
            return _eval(expr.true_expr, scope, depth)
        if condition is False:
            return _eval(expr.false_expr, scope, depth)
        true_value = _eval(expr.true_expr, scope, depth)
        false_value = _eval(expr.false_expr, scope, depth)
        if is_known(true_value) and is_known(false_value) and true_value == false_value:
            return true_value
        return Unknown("conditional with unknown condition")
    if isinstance(expr, BinaryOpExpr):
        return _eval_binary(expr, scope, depth)
    if isinstance(expr, UnaryOpExpr):
        operand = _eval(expr.operand, scope, depth)
        if expr.op == "!" and isinstance(operand, bool):
            return not operand
        if expr.op == "-" and isinstance(operand, int | float) and not isinstance(operand, bool):
            return -operand
        return Unknown("unary operator on unknown value")
    if isinstance(expr, ForExpr):
        return _eval_for(expr, scope, depth)
    return Unknown(f"unsupported expression {type(expr).__name__}")


def _eval_template(expr: TemplateExpr, scope: Scope, depth: int) -> Any:
    if any(isinstance(part, DirectivePart) for part in expr.parts):
        return Unknown("template directive")
    parts: list[str | UnknownPart] = []
    for part in expr.parts:
        if isinstance(part, str):
            parts.append(part)
            continue
        if isinstance(part, InterpolationPart):
            value = _eval(part.expr, scope, depth)
            # a template consisting of a single interpolation yields the raw value
            if len(expr.parts) == 1 and not expr.heredoc:
                return value
            text = to_template_string(value)
            if text is None:
                parts.append(UnknownPart(part.source))
            else:
                parts.append(text)
    if all(isinstance(part, str) for part in parts):
        return "".join(part for part in parts if isinstance(part, str))
    merged: list[str | UnknownPart] = []
    for piece in parts:
        if isinstance(piece, str) and merged and isinstance(merged[-1], str):
            merged[-1] = merged[-1] + piece
        else:
            merged.append(piece)
    return PartialStr(tuple(merged))


def _eval_object(expr: ObjectExpr, scope: Scope, depth: int) -> Any:
    result: dict[str, Any] = {}
    complete = True
    for item in expr.items:
        key: Any = item.key_name
        if key is None:
            key = _eval(item.key, scope, depth)
            key = to_template_string(key) if not isinstance(key, Unknown | PartialStr) else None
        if key is None:
            complete = False
            continue
        result[key] = _eval(item.value, scope, depth)
    return result if complete else PartialMap(result)


def _eval_splat(expr: SplatExpr, scope: Scope, depth: int) -> Any:
    source = _eval(expr.source, scope, depth)
    if isinstance(source, Unknown | PartialMap | PartialStr):
        return Unknown("splat over unknown value")
    if source is None:
        return []
    items = source if isinstance(source, list) else [source]
    result = []
    for item in items:
        value: Any = item
        for step in expr.steps:
            if step.kind == "attr" and step.name is not None:
                value = get_attr(value, step.name)
            elif step.key is not None:
                value = index_value(value, _eval(step.key, scope, depth))
        result.append(value)
    return result


def _eval_for(expr: ForExpr, scope: Scope, depth: int) -> Any:
    collection = _eval(expr.collection, scope, depth)
    if isinstance(collection, dict):
        pairs = list(collection.items())
    elif isinstance(collection, list):
        pairs = list(enumerate(collection))
    else:
        return Unknown("for over unknown collection")
    tuple_result: list[Any] = []
    object_result: dict[str, Any] = {}
    for key, value in pairs:
        symbols: dict[str, Any] = {expr.value_var: value}
        if expr.key_var:
            symbols[expr.key_var] = key
        child = ChildScope(scope, symbols)
        if expr.condition is not None:
            keep = _eval(expr.condition, child, depth)
            if keep is False:
                continue
            if keep is not True:
                return Unknown("for condition unknown")
        produced = _eval(expr.value_expr, child, depth)
        if not expr.is_object:
            tuple_result.append(produced)
            continue
        produced_key = _eval(expr.key_expr, child, depth) if expr.key_expr is not None else None
        key_text = to_template_string(produced_key)
        if key_text is None:
            return Unknown("for object key unknown")
        if expr.grouping:
            object_result.setdefault(key_text, []).append(produced)
        else:
            object_result[key_text] = produced
    return object_result if expr.is_object else tuple_result


_ARITHMETIC: dict[str, Callable[[float, float], float]] = {
    "+": lambda a, b: a + b,
    "-": lambda a, b: a - b,
    "*": lambda a, b: a * b,
}


def _eval_binary(expr: BinaryOpExpr, scope: Scope, depth: int) -> Any:
    op = expr.op
    left = _eval(expr.left, scope, depth)
    if op == "&&" and left is False:
        return False
    if op == "||" and left is True:
        return True
    right = _eval(expr.right, scope, depth)
    if op in ("&&", "||"):
        if isinstance(left, bool) and isinstance(right, bool):
            return (left and right) if op == "&&" else (left or right)
        if op == "&&" and right is False:
            return False
        if op == "||" and right is True:
            return True
        return Unknown("logical operator on unknown value")
    if op in ("==", "!="):
        if not (is_known(left) and is_known(right)):
            return Unknown("comparison with unknown value")
        equal = _strict_equal(left, right)
        return equal if op == "==" else not equal
    numbers = (
        isinstance(left, int | float)
        and isinstance(right, int | float)
        and not isinstance(left, bool)
        and not isinstance(right, bool)
    )
    if not numbers:
        return Unknown("arithmetic on non-numeric value")
    if op in _ARITHMETIC:
        return _normalize_number(_ARITHMETIC[op](left, right))
    if op == "/":
        return Unknown("division by zero") if right == 0 else _normalize_number(left / right)
    if op == "%":
        return Unknown("modulo by zero") if right == 0 else _normalize_number(math.fmod(left, right))
    comparisons: dict[str, bool] = {
        "<": left < right,
        ">": left > right,
        "<=": left <= right,
        ">=": left >= right,
    }
    if op in comparisons:
        return comparisons[op]
    return Unknown(f"unsupported operator {op}")


def _strict_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    return bool(left == right)


def _normalize_number(value: float) -> int | float:
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return int(value)
    return value


# --------------------------------------------------------------------------------------
# Functions
# --------------------------------------------------------------------------------------


def _eval_call(expr: FunctionCallExpr, scope: Scope, depth: int) -> Any:
    name = expr.name
    args = [_eval(arg, scope, depth) for arg in expr.args]
    if expr.expand_final and args:
        last = args.pop()
        if not isinstance(last, list):
            return Unknown("cannot expand unknown argument list")
        args.extend(last)
    special = _SPECIAL_FUNCTIONS.get(name)
    if special is not None:
        return special(args)
    function = _FUNCTIONS.get(name)
    if function is None:
        return Unknown(f"function {name} not evaluated")
    if not all(is_known(arg) for arg in args):
        return Unknown(f"{name}() with unknown arguments")
    try:
        return function(args)
    except (TypeError, ValueError, KeyError, IndexError, ZeroDivisionError, OverflowError):
        return Unknown(f"{name}() failed")


def _fn_merge(args: list[Any]) -> Any:
    known: dict[str, Any] = {}
    complete = True
    for arg in args:
        if arg is None:
            continue
        if isinstance(arg, dict):
            known.update(arg)
        elif isinstance(arg, PartialMap):
            # keys from earlier arguments may be overridden by this argument's unknown keys
            known = dict(arg.known)
            complete = False
        else:
            known = {}
            complete = False
    return known if complete else PartialMap(known)


def _fn_lookup(args: list[Any]) -> Any:
    if len(args) not in (2, 3):
        return Unknown("lookup() arity")
    mapping, key = args[0], args[1]
    default = args[2] if len(args) == 3 else MISSING
    if isinstance(key, Unknown | PartialStr):
        return Unknown("lookup() with unknown key")
    key_text = _key_str(key)
    if isinstance(mapping, dict):
        return mapping.get(key_text, default)
    if isinstance(mapping, PartialMap):
        if key_text in mapping.known:
            return mapping.known[key_text]
        return Unknown("lookup() in partial map")
    if isinstance(mapping, LazyNamespace):
        value = mapping.get(key_text)
        return default if isinstance(value, Missing) else value
    return Unknown("lookup() on unknown map")


def _fn_try(args: list[Any]) -> Any:
    for arg in args:
        if isinstance(arg, Missing):
            continue
        return arg
    return Unknown("try() exhausted")


def _fn_coalesce(args: list[Any]) -> Any:
    for arg in args:
        if isinstance(arg, Unknown | PartialStr | PartialMap):
            return Unknown("coalesce() with unknown argument")
        if arg is None or arg == "":
            continue
        return arg
    return Unknown("coalesce() without non-null argument")


def _fn_format(args: list[Any]) -> Any:
    if not args or not isinstance(args[0], str):
        raise ValueError("format() needs a string")
    values = list(args[1:])
    out: list[str] = []
    template = args[0]
    index = 0
    position = 0
    while position < len(template):
        char = template[position]
        if char != "%":
            out.append(char)
            position += 1
            continue
        verb = template[position + 1 : position + 2]
        position += 2
        if verb == "%":
            out.append("%")
            continue
        if verb not in ("s", "d", "v", "q") or index >= len(values):
            raise ValueError("unsupported format verb")
        value = values[index]
        index += 1
        if verb == "q":
            out.append(json.dumps(value))
        elif verb == "d":
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError("%d needs a number")
            out.append(str(int(value)))
        else:
            text = to_template_string(value)
            if text is None:
                raise ValueError("value not convertible to string")
            out.append(text)
    return "".join(out)


def _sorted_keys(mapping: dict[str, Any]) -> list[str]:
    return sorted(mapping)


def _flatten(values: list[Any]) -> list[Any]:
    result: list[Any] = []
    for item in values:
        if isinstance(item, list):
            result.extend(_flatten(item))
        else:
            result.append(item)
    return result


def _to_set(values: list[Any]) -> list[Any]:
    seen: list[Any] = []
    for item in values:
        if item not in seen:
            seen.append(item)
    try:
        return sorted(seen)
    except TypeError:
        return seen


def _jsonencode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _to_number(value: Any) -> int | float:
    if isinstance(value, bool):
        raise ValueError("bool is not a number")
    if isinstance(value, int | float):
        return value
    return _normalize_number(float(str(value)))


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value in ("true", "false"):
        return value == "true"
    raise ValueError("not a bool")


def _to_string(value: Any) -> str:
    text = to_template_string(value)
    if text is None:
        raise ValueError("not convertible to string")
    return text


def _element(values: list[Any], index: Any) -> Any:
    if not values:
        raise IndexError("element() of empty list")
    return values[int(index) % len(values)]


_SPECIAL_FUNCTIONS: dict[str, Callable[[list[Any]], Any]] = {
    "merge": _fn_merge,
    "lookup": _fn_lookup,
    "try": _fn_try,
    "coalesce": _fn_coalesce,
}

_FUNCTIONS: dict[str, Callable[[list[Any]], Any]] = {
    "format": _fn_format,
    "concat": lambda a: [item for arg in a for item in arg],
    "coalescelist": lambda a: next((arg for arg in a if arg), []),
    "tomap": lambda a: dict(a[0]),
    "tolist": lambda a: list(a[0]),
    "toset": lambda a: _to_set(list(a[0])),
    "tostring": lambda a: _to_string(a[0]),
    "tonumber": lambda a: _to_number(a[0]),
    "tobool": lambda a: _to_bool(a[0]),
    "join": lambda a: str(a[0]).join(_to_string(x) for arg in a[1:] for x in arg),
    "split": lambda a: str(a[1]).split(str(a[0])),
    "lower": lambda a: str(a[0]).lower(),
    "upper": lambda a: str(a[0]).upper(),
    "title": lambda a: str(a[0]).title(),
    "trimspace": lambda a: str(a[0]).strip(),
    "trimprefix": lambda a: str(a[0]).removeprefix(str(a[1])),
    "trimsuffix": lambda a: str(a[0]).removesuffix(str(a[1])),
    "replace": lambda a: (
        str(a[0]).replace(str(a[1]), str(a[2]))
        if not (str(a[1]).startswith("/") and str(a[1]).endswith("/") and len(str(a[1])) > 1)
        else _raise_unsupported()
    ),
    "substr": lambda a: str(a[0])[int(a[1]) : (None if int(a[2]) < 0 else int(a[1]) + int(a[2]))],
    "length": lambda a: len(a[0]),
    "keys": lambda a: _sorted_keys(a[0]),
    "values": lambda a: [a[0][k] for k in _sorted_keys(a[0])],
    "element": lambda a: _element(list(a[0]), a[1]),
    "contains": lambda a: a[1] in a[0],
    "distinct": lambda a: [x for i, x in enumerate(a[0]) if x not in a[0][:i]],
    "compact": lambda a: [x for x in a[0] if x not in (None, "")],
    "flatten": lambda a: _flatten(list(a[0])),
    "zipmap": lambda a: {str(k): v for k, v in zip(a[0], a[1], strict=True)},
    "max": lambda a: _normalize_number(max(_to_number(x) for x in a)),
    "min": lambda a: _normalize_number(min(_to_number(x) for x in a)),
    "abs": lambda a: abs(_to_number(a[0])),
    "ceil": lambda a: math.ceil(_to_number(a[0])),
    "floor": lambda a: math.floor(_to_number(a[0])),
    "startswith": lambda a: str(a[0]).startswith(str(a[1])),
    "endswith": lambda a: str(a[0]).endswith(str(a[1])),
    "jsonencode": lambda a: _jsonencode(a[0]),
    "range": lambda a: list(range(*[int(_to_number(x)) for x in a])),
    "slice": lambda a: list(a[0])[int(a[1]) : int(a[2])],
    "reverse": lambda a: list(reversed(a[0])),
    "sort": lambda a: sorted(_to_string(x) for x in a[0]),
}


def _raise_unsupported() -> Any:
    raise ValueError("regular-expression replace is not evaluated")
