from __future__ import annotations

import ast
import re
from typing import Any, Dict, List, Optional

ATOMIC_PREDICATE_RE = re.compile(
    r"""(?P<quantifier>all|exist)\((?P<col>\w+)\)\.status\s*(?P<op>==|!=)\s*['"](?P<val>\w+)['"]"""
)


def _eval_atomic(quantifier: str, col: str, op: str, val: str, context: Dict[str, List[Dict[str, Any]]]) -> bool:
    items = context.get(col, [])
    if not items:
        return False

    if quantifier == "all":
        if op == "==":
            return all(it.get("status") == val for it in items)
        elif op == "!=":
            return all(it.get("status") != val for it in items)
    elif quantifier == "exist":
        if op == "==":
            return any(it.get("status") == val for it in items)
        elif op == "!=":
            return any(it.get("status") != val for it in items)

    return False


def eval_rule_condition(expr: str, context: Dict[str, List[Dict[str, Any]]]) -> bool:
    trimmed = expr.strip()
    if trimmed.lower() == "otherwise":
        return True

    def replace_atomic(match: re.Match) -> str:
        q = match.group("quantifier")
        col = match.group("col")
        op = match.group("op")
        val = match.group("val")
        res = _eval_atomic(q, col, op, val, context)
        return str(res)

    transformed = ATOMIC_PREDICATE_RE.sub(replace_atomic, trimmed)

    # Evaluate simple boolean expression using AST
    try:
        parsed = ast.parse(transformed, mode="eval")
        # Validate that AST only contains boolean operations, names (True/False), and unary not
        for node in ast.walk(parsed):
            if not isinstance(
                node,
                (
                    ast.Expression,
                    ast.BoolOp,
                    ast.UnaryOp,
                    ast.Not,
                    ast.And,
                    ast.Or,
                    ast.Constant,
                    ast.Name,
                ),
            ):
                return False
        res = bool(eval(compile(parsed, filename="<rule>", mode="eval"), {"__builtins__": {}}, {"True": True, "False": False}))
        return res
    except Exception:
        return False


def evaluate_logical_status(
    rules: Dict[str, str],
    context: Dict[str, List[Dict[str, Any]]],
    default_status: str = "to_do",
) -> str:
    """Evaluates logicalStatus rules in order.
    The first rule whose condition evaluates to True determines the logical status.
    Rules with 'otherwise' are typically placed last.
    """
    for target_status, condition in rules.items():
        if condition.strip().lower() == "otherwise":
            continue
        if eval_rule_condition(condition, context):
            return target_status

    if "otherwise" in (c.strip().lower() for c in rules.values()):
        for target_status, condition in rules.items():
            if condition.strip().lower() == "otherwise":
                return target_status

    return default_status
