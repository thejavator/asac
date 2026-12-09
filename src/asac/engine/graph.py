"""Deterministic conditional workflow graph engine and validator (Étape 4 / L2).

Implements ``MOTEUR_WORKFLOW.md`` § 1.1 & § 12.1 while upholding invariants G8 and G9:
- Safe read-only AST evaluator for ``when`` expressions (no arbitrary code execution).
- Static graph validation (``ASAC030``): every target exists, every ``when`` parses, and
  every step inside a cycle declares ``maxVisits`` (1..10).
- Deterministic edge selection: conditional edges sorted by descending ``weight``, then
  unconditional fallback. Governance outcomes (``blocked``, ``gate_waiting``,
  ``needs_attention``) are NEVER routable by ``next``.
- Identical failure-signature loop breaker -> transitions run to ``needs_attention``.
- ``goalGate: true`` enforcement: run fails if any goal gate step did not succeed.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from asac.model.manifest import NextEdge, Pipeline, Step

StepOutcome = Literal[
    "succeeded", "failed", "partial", "skipped", "blocked", "gate_waiting", "needs_attention"
]
_NON_ROUTABLE = frozenset({"blocked", "gate_waiting", "needs_attention"})
_ALLOWED_ROOTS = frozenset({"outcome", "evidence", "gate", "budget", "visits"})
END_NODE = "END"


class GraphError(Exception):
    """Raised when a workflow graph or ``when`` expression is invalid."""


@dataclass(frozen=True)
class GraphContext:
    outcome: StepOutcome
    visits: int
    evidence: dict[str, Any] = field(default_factory=dict)
    gate: dict[str, dict[str, Any]] = field(default_factory=dict)
    budget_remaining: float = 0.0


def _resolve_attr(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Name):
        if node.id not in _ALLOWED_ROOTS:
            raise GraphError(f"disallowed identifier in when expression: '{node.id}'")
        return env.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _resolve_attr(node.value, env)
        if isinstance(base, dict):
            return base.get(node.attr)
        return getattr(base, node.attr, None)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (bool, int, float, str)) or node.value is None:
            return node.value
        raise GraphError(f"unsupported literal in when expression: {type(node.value).__name__}")
    if isinstance(node, (ast.List, ast.Tuple)):
        return tuple(_resolve_attr(elt, env) for elt in node.elts)
    raise GraphError(f"disallowed syntax in when expression: {type(node).__name__}")


def _eval_node(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, env)
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return all(bool(_eval_node(v, env)) for v in node.values)
        if isinstance(node.op, ast.Or):
            return any(bool(_eval_node(v, env)) for v in node.values)
        raise GraphError("unsupported boolean operator")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not bool(_eval_node(node.operand, env))
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, env)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval_node(comparator, env)
            if isinstance(op, ast.Eq):
                ok = left == right
            elif isinstance(op, ast.NotEq):
                ok = left != right
            elif isinstance(op, ast.Lt):
                ok = left is not None and right is not None and left < right
            elif isinstance(op, ast.LtE):
                ok = left is not None and right is not None and left <= right
            elif isinstance(op, ast.Gt):
                ok = left is not None and right is not None and left > right
            elif isinstance(op, ast.GtE):
                ok = left is not None and right is not None and left >= right
            elif isinstance(op, ast.In):
                ok = right is not None and left in right
            elif isinstance(op, ast.NotIn):
                ok = right is not None and left not in right
            else:
                raise GraphError(f"unsupported comparator: {type(op).__name__}")
            if not ok:
                return False
            left = right
        return True
    return _resolve_attr(node, env)


def validate_when_expr(expr: str) -> None:
    """Statically validate that ``expr`` uses only the safe read-only grammar (G8)."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise GraphError(f"invalid when expression syntax: {exc}") from exc
    dummy_env: dict[str, Any] = {
        "outcome": "succeeded",
        "evidence": {},
        "gate": {},
        "budget": {"remaining": 0.0},
        "visits": 1,
    }
    _eval_node(tree, dummy_env)


def eval_when(expr: str, ctx: GraphContext) -> bool:
    """Evaluate a read-only ``when`` expression deterministically (G9)."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise GraphError(f"invalid when expression syntax: {exc}") from exc
    env: dict[str, Any] = {
        "outcome": ctx.outcome,
        "evidence": ctx.evidence,
        "gate": ctx.gate,
        "budget": {"remaining": ctx.budget_remaining},
        "visits": ctx.visits,
    }
    return bool(_eval_node(tree, env))


def validate_pipeline_graph(pipeline: Pipeline) -> list[str]:
    """Validate conditional transitions and enforce ``maxVisits`` on every cycle (ASAC030 / G8)."""
    errors: list[str] = []
    steps = pipeline.steps
    adj: dict[str, list[str]] = {sid: [] for sid in steps}

    for sid, step in steps.items():
        for edge in step.next:
            if edge.to != END_NODE and edge.to not in steps:
                errors.append(f"ASAC030 step '{sid}': next target '{edge.to}' does not exist")
            elif edge.to != END_NODE:
                adj[sid].append(edge.to)
            if edge.when is not None:
                try:
                    validate_when_expr(edge.when)
                except GraphError as exc:
                    errors.append(f"ASAC030 step '{sid}': {exc}")

    # Tarjan-like cycle membership check: any node that can reach itself is in a cycle.
    for start in steps:
        seen: set[str] = set()
        stack = list(adj[start])
        in_cycle = False
        while stack:
            cur = stack.pop()
            if cur == start:
                in_cycle = True
                break
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(adj.get(cur, ()))
        if in_cycle and steps[start].maxVisits is None:
            errors.append(
                f"ASAC030 step '{start}': participates in a cycle and must declare "
                "maxVisits (1..10)"
            )
    return errors


def select_next_step(step: Step, ctx: GraphContext) -> str | None:
    """Deterministically pick the next step ID (or None to terminate).

    Governance stop outcomes (``blocked``, ``gate_waiting``, ``needs_attention``) are never
    routed via ``next``.
    """
    if ctx.outcome in _NON_ROUTABLE:
        return None
    if not step.next:
        return None

    conditional: list[tuple[int, int, NextEdge]] = []
    unconditional: list[NextEdge] = []
    for idx, edge in enumerate(step.next):
        if edge.when is None:
            unconditional.append(edge)
        else:
            conditional.append((-edge.weight, idx, edge))

    conditional.sort(key=lambda t: (t[0], t[1]))
    for _, _, edge in conditional:
        if edge.when is not None and eval_when(edge.when, ctx):
            return None if edge.to == END_NODE else edge.to

    if unconditional:
        target = unconditional[0].to
        return None if target == END_NODE else target
    return None


@dataclass(frozen=True)
class StepExecutionResult:
    outcome: StepOutcome
    evidence: dict[str, Any] = field(default_factory=dict)
    error_signature: str | None = None
    touched_files: tuple[str, ...] = ()
    budget_remaining: float = 0.0


@dataclass(frozen=True)
class GraphRunReport:
    final_status: Literal["completed", "failed", "blocked", "gate_waiting", "needs_attention"]
    visits: tuple[str, ...]  # e.g. ("implement@1", "verify@1", "fix@1", "verify@2")
    reason: str = ""
    unmet_goal_gates: tuple[str, ...] = ()


def execute_graph(
    pipeline: Pipeline,
    start_step: str,
    run_step: Callable[[str, int], StepExecutionResult],
    *,
    max_identical_failures: int = 3,
    default_cycle_max_visits: int = 3,
) -> GraphRunReport:
    """Execute a conditional pipeline graph deterministically with cycle & goalGate guards."""
    errors = validate_pipeline_graph(pipeline)
    if errors:
        raise GraphError("; ".join(errors))
    if start_step not in pipeline.steps:
        raise GraphError(f"unknown start step '{start_step}'")

    visit_counts: dict[str, int] = {}
    visit_log: list[str] = []
    succeeded_steps: set[str] = set()
    failure_sigs: dict[tuple[str, str, tuple[str, ...]], int] = {}

    current: str | None = start_step
    while current is not None:
        step = pipeline.steps[current]
        count = visit_counts.get(current, 0) + 1
        cap = step.maxVisits if step.maxVisits is not None else default_cycle_max_visits
        if count > cap:
            return GraphRunReport(
                final_status="needs_attention",
                visits=tuple(visit_log),
                reason=f"step '{current}' exceeded maxVisits ({cap})",
            )
        visit_counts[current] = count
        visit_log.append(f"{current}@{count}")

        res = run_step(current, count)
        if res.outcome == "succeeded":
            succeeded_steps.add(current)

        if res.outcome == "blocked":
            return GraphRunReport(
                final_status="blocked", visits=tuple(visit_log), reason=f"blocked at {current}"
            )
        if res.outcome == "gate_waiting":
            return GraphRunReport(
                final_status="gate_waiting",
                visits=tuple(visit_log),
                reason=f"waiting at gate of {current}",
            )
        if res.outcome == "needs_attention":
            return GraphRunReport(
                final_status="needs_attention",
                visits=tuple(visit_log),
                reason=f"needs attention at {current}",
            )

        if res.outcome == "failed" and res.error_signature is not None:
            sig = (current, res.error_signature, tuple(sorted(res.touched_files)))
            failure_sigs[sig] = failure_sigs.get(sig, 0) + 1
            if failure_sigs[sig] >= max_identical_failures:
                return GraphRunReport(
                    final_status="needs_attention",
                    visits=tuple(visit_log),
                    reason=(
                        f"repeated identical failure signature at '{current}' "
                        f"({failure_sigs[sig]}x): {res.error_signature}"
                    ),
                )

        ctx = GraphContext(
            outcome=res.outcome,
            visits=count,
            evidence=res.evidence,
            budget_remaining=res.budget_remaining,
        )
        current = select_next_step(step, ctx)

    unmet = tuple(
        sid for sid, s in pipeline.steps.items() if s.goalGate and sid not in succeeded_steps
    )
    if unmet:
        return GraphRunReport(
            final_status="failed",
            visits=tuple(visit_log),
            reason=f"unmet goalGate step(s): {', '.join(unmet)}",
            unmet_goal_gates=unmet,
        )
    return GraphRunReport(final_status="completed", visits=tuple(visit_log), reason="completed")
