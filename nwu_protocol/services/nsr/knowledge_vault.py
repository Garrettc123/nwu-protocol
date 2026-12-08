"""Symbolic Knowledge Vault — circuit breaker for the RHNS.

Uses clingo (Answer Set Programming) to evaluate whether a proposed
set of agent actions is consistent with the current symbolic policy.
Acts as a hard gate: conflicting plans are blocked or escalated before
they reach the task dispatcher.
"""

from __future__ import annotations

import logging
import textwrap
from dataclasses import dataclass, field
from enum import Enum
from typing import Sequence

import clingo

from .grounding import SymbolicAtom

logger = logging.getLogger(__name__)


class VaultDecision(str, Enum):
    PERMIT = "permit"
    BLOCK = "block"
    ESCALATE = "escalate"  # multiple conflicts — requires human review


@dataclass
class VaultResult:
    decision: VaultDecision
    conflicting_atoms: list[str]
    explanation: str
    model_count: int


# ---------------------------------------------------------------------------
# Base policy (ASP)
# ---------------------------------------------------------------------------
_BASE_POLICY = textwrap.dedent("""\
    % An action is safe when no prohibition covers it.
    safe_action(A, Agent) :- proposed(A, Agent), not prohibited(A, Agent).

    % Two agents claiming the same exclusive resource is a conflict.
    conflict(A1, A2, R) :-
        holds(assigned(A1, R)),
        holds(assigned(A2, R)),
        A1 != A2,
        exclusive_resource(R).

    % A prohibited action being proposed is a violation.
    violation(A, Agent) :- proposed(A, Agent), prohibited(A, Agent).

    % Hard integrity constraint: no solution if any violation exists.
    :- violation(_, _).

    #show violation/2.
    #show conflict/3.
""")


class SymbolicKnowledgeVault:
    """Circuit breaker: blocks RHNS actions that violate symbolic policy.

    Usage::

        vault = SymbolicKnowledgeVault()
        vault.load_policy("exclusive_resource(gpu_0).")
        vault.assert_fact("holds(assigned(agent_1, gpu_0)).")
        result = vault.evaluate([atom1, atom2])
    """

    def __init__(self) -> None:
        self._static_facts: list[str] = []
        self._extra_rules: list[str] = []

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def load_policy(self, asp_rules: str) -> None:
        """Append additional ASP rules to the policy."""
        self._extra_rules.append(asp_rules.strip())
        logger.info("Policy loaded (%d chars).", len(asp_rules))

    def assert_fact(self, asp_fact: str) -> None:
        """Assert a static world-state fact (persists across evaluations)."""
        self._static_facts.append(asp_fact.strip())

    def retract_fact(self, asp_fact: str) -> None:
        """Remove a previously asserted fact."""
        try:
            self._static_facts.remove(asp_fact.strip())
        except ValueError:
            logger.warning("Fact not found for retraction: %s", asp_fact)

    def reset_facts(self) -> None:
        """Clear all dynamic facts (keep policy rules)."""
        self._static_facts.clear()

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------

    def evaluate(
        self,
        proposed_atoms: Sequence[SymbolicAtom],
        timeout_seconds: float = 2.0,
    ) -> VaultResult:
        """Evaluate proposed atoms against the current symbolic policy.

        Args:
            proposed_atoms: Atoms to check (from the grounding layer).
            timeout_seconds: Soft wall-clock limit for ASP solving.

        Returns:
            VaultResult with PERMIT, BLOCK, or ESCALATE decision.
        """
        proposed_facts = "\n".join(
            f"proposed({a.predicate}, {a.arguments[0]})."
            for a in proposed_atoms
        )
        program = "\n".join([
            _BASE_POLICY,
            *self._extra_rules,
            *self._static_facts,
            proposed_facts,
        ])

        violations: list[str] = []
        conflicts: list[str] = []
        model_count = 0

        def on_model(model: clingo.Model) -> None:
            nonlocal model_count
            model_count += 1
            for sym in model.symbols(shown=True):
                if sym.name == "violation":
                    violations.append(str(sym))
                elif sym.name == "conflict":
                    conflicts.append(str(sym))

        ctl = clingo.Control(["--models=1"])
        ctl.add("base", [], program)
        ctl.ground([("base", [])])

        solve_result = ctl.solve(on_model=on_model)

        if solve_result.unsatisfiable:
            return VaultResult(
                decision=VaultDecision.BLOCK,
                conflicting_atoms=[str(a) for a in proposed_atoms],
                explanation=(
                    "ASP integrity constraint violated — "
                    "action plan is unsatisfiable under current policy."
                ),
                model_count=0,
            )

        all_issues = violations + conflicts
        if all_issues:
            decision = (
                VaultDecision.ESCALATE if len(all_issues) > 2 else VaultDecision.BLOCK
            )
            return VaultResult(
                decision=decision,
                conflicting_atoms=all_issues,
                explanation=f"Policy conflicts detected: {', '.join(all_issues)}",
                model_count=model_count,
            )

        return VaultResult(
            decision=VaultDecision.PERMIT,
            conflicting_atoms=[],
            explanation="All proposed actions are consistent with current policy.",
            model_count=model_count,
        )
