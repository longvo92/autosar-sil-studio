"""Safe per-signal arithmetic formulas of a mapping (``*1000``, ``x/10+5``).

Qt-free and light: nothing heavy loads at import, so the mapping config validates a formula without the
converter (numpy loads on the first ``apply_signal_formula``).
"""

from __future__ import annotations

import ast
from typing import Any

_ALLOWED_FORMULA_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.Pow)
_ALLOWED_FORMULA_UNARYOPS = (ast.UAdd, ast.USub)


def _normalize_signal_formula(formula: str) -> str:
    """Convert shorthand such as '*1000' into a normal expression 'x*1000'."""
    expr = str(formula or "").strip()
    if not expr:
        return ""

    # Convenient mapping syntax:
    #   *1000   -> x*1000
    #   /10     -> x/10
    #   +5      -> x+5
    #   -2.5    -> x-2.5
    if expr[0] in "+-*/%":
        expr = "x" + expr
    return expr


def _parse_signal_formula(formula: str) -> ast.Expression:
    expr = _normalize_signal_formula(formula)
    if not expr:
        raise ValueError("formula is empty")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"invalid formula syntax: {formula!r}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Expression):
            continue
        if isinstance(node, ast.BinOp):
            if not isinstance(node.op, _ALLOWED_FORMULA_BINOPS):
                raise ValueError(f"operator is not allowed in formula: {formula!r}")
            continue
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, _ALLOWED_FORMULA_UNARYOPS):
                raise ValueError(f"unary operator is not allowed in formula: {formula!r}")
            continue
        if isinstance(node, ast.Name):
            if node.id != "x":
                raise ValueError(f"only variable 'x' is allowed in formula: {formula!r}")
            continue
        if isinstance(node, ast.Load):
            continue
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError(f"only numeric constants are allowed in formula: {formula!r}")
            continue
        if isinstance(node, _ALLOWED_FORMULA_BINOPS + _ALLOWED_FORMULA_UNARYOPS):
            continue
        raise ValueError(f"unsupported expression in formula {formula!r}: {type(node).__name__}")

    return tree


def uses_signal(formula: str) -> bool:
    """Whether a valid formula reads the signal ``x`` at all."""
    return any(isinstance(node, ast.Name) for node in ast.walk(_parse_signal_formula(formula)))


def validate_signal_formula(formula: str) -> None:
    try:
        _parse_signal_formula(formula)
    except ValueError as exc:
        raise RuntimeError(
            f"Invalid signal formula {formula!r}. Supported examples: "
            "'*1000', '/10', '+5', '-2.5', 'x*1000+5'. "
            f"Details: {exc}"
        ) from exc


def _eval_signal_formula_node(node: ast.AST, x: Any) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_signal_formula_node(node.body, x)
    if isinstance(node, ast.Name):
        return x
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.UnaryOp):
        value = _eval_signal_formula_node(node.operand, x)
        if isinstance(node.op, ast.UAdd):
            return +value
        if isinstance(node.op, ast.USub):
            return -value
    if isinstance(node, ast.BinOp):
        left = _eval_signal_formula_node(node.left, x)
        right = _eval_signal_formula_node(node.right, x)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Mod):
            return left % right
        if isinstance(node.op, ast.Pow):
            return left**right
    raise RuntimeError(f"Unsupported formula node: {type(node).__name__}")


def apply_signal_formula(values: Any, formula: str, target_name: str) -> Any:
    """Apply a validated arithmetic transform before datatype conversion."""
    import numpy as np

    tree = _parse_signal_formula(formula)
    x = np.asarray(values, dtype=np.float64)
    try:
        with np.errstate(all="ignore"):
            result = _eval_signal_formula_node(tree, x)
        result = np.asarray(result, dtype=np.float64)
        if result.ndim == 0:
            result = np.full(x.shape, float(result), dtype=np.float64)
        else:
            result = np.broadcast_to(result, x.shape).astype(np.float64, copy=False)
    except Exception as exc:
        raise RuntimeError(f"Failed to apply formula {formula!r} to {target_name}: {exc}") from exc

    if not np.all(np.isfinite(result)):
        raise RuntimeError(f"Formula {formula!r} produced NaN/Inf for {target_name}.")
    return result
