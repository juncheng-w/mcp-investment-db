"""Safe AST whitelist expression validator & evaluator for Live Cards (RFC-015, zero eval/exec)."""

from __future__ import annotations

import ast
import math
from typing import Any

MAX_EXPR_LEN = 240
MAX_AST_NODES = 64

_ALLOWED_UNARY: tuple[type[ast.unaryop], ...] = (ast.UAdd, ast.USub, ast.Not)
_ALLOWED_BIN: tuple[type[ast.operator], ...] = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_ALLOWED_BOOL: tuple[type[ast.boolop], ...] = (ast.And, ast.Or)
_ALLOWED_CMP: tuple[type[ast.cmpop], ...] = (
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.Eq,
    ast.NotEq,
)

_ALLOWED_NODE_TYPES: tuple[type[ast.AST], ...] = (
    ast.Expression,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.UnaryOp,
    ast.BinOp,
    ast.BoolOp,
    ast.Compare,
    *_ALLOWED_UNARY,
    *_ALLOWED_BIN,
    *_ALLOWED_BOOL,
    *_ALLOWED_CMP,
)


class ExprValidationError(ValueError):
    """Raised when a declarative card expression uses unsupported syntax or nodes."""


def _parse_and_check(expr: str) -> tuple[ast.Expression, list[str]]:
    text = str(expr or "").strip()
    if not text:
        raise ExprValidationError("Expression cannot be empty")
    if len(text) > MAX_EXPR_LEN:
        raise ExprValidationError(f"Expression exceeds {MAX_EXPR_LEN} chars")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ExprValidationError(f"Invalid expression syntax: {exc.msg}") from None

    node_count = 0
    names: set[str] = set()
    for node in ast.walk(tree):
        node_count += 1
        if node_count > MAX_AST_NODES:
            raise ExprValidationError(f"Expression exceeds AST node limit ({MAX_AST_NODES})")
        if not isinstance(node, _ALLOWED_NODE_TYPES):
            raise ExprValidationError(
                f"Disallowed syntax node '{type(node).__name__}' in expression"
            )
        if isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float, bool)):
                raise ExprValidationError(
                    f"Disallowed constant type '{type(node.value).__name__}' in expression"
                )
            if isinstance(node.value, float) and not math.isfinite(node.value):
                raise ExprValidationError("Non-finite float constant is not allowed")
        elif isinstance(node, ast.Name):
            if node.id.startswith("_"):
                raise ExprValidationError(f"Identifier '{node.id}' cannot start with '_'")
            names.add(node.id)
    return tree, sorted(names)


def validate_expression(expr: str) -> list[str]:
    """Validate an expression against the strict AST whitelist and return referenced variable names."""
    _, names = _parse_and_check(expr)
    return names


class _MissingValueError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _is_valid_number(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _eval_node(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, env)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise _MissingValueError(f"missing:{node.id}")
        val = env[node.id]
        if val is None:
            raise _MissingValueError(f"null:{node.id}")
        if isinstance(val, bool):
            return val
        if not _is_valid_number(val):
            raise _MissingValueError(f"non_finite:{node.id}")
        return float(val)
    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand, env)
        if isinstance(node.op, ast.Not):
            return not bool(operand)
        if not _is_valid_number(operand):
            raise _MissingValueError("type_error:unary_operand")
        return +float(operand) if isinstance(node.op, ast.UAdd) else -float(operand)
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, env)
        right = _eval_node(node.right, env)
        if not (_is_valid_number(left) and _is_valid_number(right)):
            raise _MissingValueError("type_error:binary_operand")
        lf, rf = float(left), float(right)
        if isinstance(node.op, ast.Add):
            res = lf + rf
        elif isinstance(node.op, ast.Sub):
            res = lf - rf
        elif isinstance(node.op, ast.Mult):
            res = lf * rf
        elif isinstance(node.op, ast.Div):
            if rf == 0.0:
                raise _MissingValueError("division_by_zero")
            res = lf / rf
        else:
            raise _MissingValueError("unsupported_binop")
        if not math.isfinite(res):
            raise _MissingValueError("non_finite_result")
        return res
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            cur = True
            for v in node.values:
                cur = bool(_eval_node(v, env))
                if not cur:
                    return False
            return cur
        if isinstance(node.op, ast.Or):
            cur = False
            for v in node.values:
                cur = bool(_eval_node(v, env))
                if cur:
                    return True
            return cur
        raise _MissingValueError("unsupported_boolop")
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, env)
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval_node(comparator, env)
            if isinstance(op, ast.Lt):
                ok = left < right
            elif isinstance(op, ast.LtE):
                ok = left <= right
            elif isinstance(op, ast.Gt):
                ok = left > right
            elif isinstance(op, ast.GtE):
                ok = left >= right
            elif isinstance(op, ast.Eq):
                ok = left == right
            elif isinstance(op, ast.NotEq):
                ok = left != right
            else:
                raise _MissingValueError("unsupported_cmp")
            if not ok:
                return False
            left = right
        return True
    raise _MissingValueError(f"unsupported_node:{type(node).__name__}")


def evaluate_expression(expr: str, env: dict[str, Any]) -> dict[str, Any]:
    """Safely evaluate a validated expression against env.

    Missing or None variables ALWAYS yield status='unverified' (never coerced to 0).
    For short-circuit boolean expressions, we still check missing vars first so a
    partial observation never silently masquerades as a verified True/False signal.
    """
    try:
        tree, names = _parse_and_check(expr)
    except ExprValidationError as exc:
        return {"status": "unverified", "result": None, "missing": [], "error": str(exc)}

    missing = [
        name
        for name in names
        if name not in env or env[name] is None or (not isinstance(env[name], bool) and not _is_valid_number(env[name]))
    ]
    if missing:
        return {
            "status": "unverified",
            "result": None,
            "missing": missing,
            "error": f"Missing or null metric(s): {', '.join(missing)}",
        }
    try:
        val = _eval_node(tree, env)
    except _MissingValueError as exc:
        return {"status": "unverified", "result": None, "missing": [], "error": exc.reason}
    return {"status": "ok", "result": val, "missing": [], "error": None}
