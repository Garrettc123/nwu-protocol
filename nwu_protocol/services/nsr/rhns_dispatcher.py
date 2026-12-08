"""RHNS Dispatcher — unified entry point for the Recursive Hierarchical Network System.

Every neural intent passes through this dispatcher before reaching agents:

    neural_intent → grounding → vault check → executor
                                     ↑
                        dual-button override bypasses vault
"""

from __future__ import annotations

import logging
from typing import Any, Callable

import numpy as np

from .grounding import SymbolicAtom, ground_intent
from .knowledge_vault import SymbolicKnowledgeVault, VaultDecision
from .override import DualButtonOverride

logger = logging.getLogger(__name__)


class RHNSDispatcher:
    """Unified dispatch gate for the Recursive Hierarchical Network System.

    Args:
        vault: Configured SymbolicKnowledgeVault instance.
        override: DualButtonOverride instance.
        executor: Callable that receives (atoms, agent_id) and executes them.
                  Should return any serialisable result dict.
    """

    def __init__(
        self,
        vault: SymbolicKnowledgeVault,
        override: DualButtonOverride,
        executor: Callable[[list[SymbolicAtom], str], Any],
    ) -> None:
        self._vault = vault
        self._override = override
        self._executor = executor

    def dispatch(
        self,
        intent_vector: np.ndarray,
        agent_id: str,
        metadata: dict | None = None,
    ) -> dict[str, Any]:
        """Process a neural intent through the full NSR pipeline.

        Flow:
            1. Ground intent_vector → SymbolicAtoms
            2. If dual-button override is active → bypass vault, execute, reset
            3. Otherwise → evaluate through SymbolicKnowledgeVault
            4. PERMIT → execute; BLOCK / ESCALATE → return blocked result

        Args:
            intent_vector: Dense embedding from the neural encoder.
            agent_id: Identifier of the requesting agent.
            metadata: Optional extra context (logged but not evaluated).

        Returns:
            Dict with keys: decision, atoms, result (or conflicts/explanation).
        """
        atoms = ground_intent(intent_vector, agent_id)
        if not atoms:
            logger.warning(
                "Agent %s: intent produced no atoms above threshold.", agent_id
            )
            return {"decision": "no_ground", "atoms": [], "result": None}

        # --- Override path ---
        if self._override.is_active():
            logger.critical(
                "OVERRIDE ACTIVE — bypassing Symbolic Knowledge Vault (agent=%s)", agent_id
            )
            result = self._executor(atoms, agent_id)
            self._override.reset()
            return {
                "decision": "override",
                "atoms": [str(a) for a in atoms],
                "result": result,
            }

        # --- Normal path: symbolic circuit breaker ---
        vault_result = self._vault.evaluate(atoms)
        logger.info(
            "Vault decision for agent %s: %s | conflicts=%s",
            agent_id,
            vault_result.decision,
            vault_result.conflicting_atoms,
        )

        if vault_result.decision == VaultDecision.PERMIT:
            result = self._executor(atoms, agent_id)
            return {
                "decision": "permit",
                "atoms": [str(a) for a in atoms],
                "result": result,
            }

        if vault_result.decision == VaultDecision.ESCALATE:
            logger.error(
                "ESCALATION required for agent %s: %s", agent_id, vault_result.explanation
            )
            return {
                "decision": "escalate",
                "atoms": [str(a) for a in atoms],
                "conflicts": vault_result.conflicting_atoms,
                "explanation": vault_result.explanation,
                "result": None,
            }

        # BLOCK
        logger.warning("BLOCKED agent %s: %s", agent_id, vault_result.explanation)
        return {
            "decision": "block",
            "atoms": [str(a) for a in atoms],
            "conflicts": vault_result.conflicting_atoms,
            "explanation": vault_result.explanation,
            "result": None,
        }
