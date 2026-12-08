"""Neuro-Symbolic Reasoning (NSR) layer for RHNS.

Provides grounding, symbolic policy enforcement (Knowledge Vault),
dual-button manual override, and the unified RHNS dispatcher.
"""

from .grounding import SymbolicAtom, ground_intent, register_predicate
from .knowledge_vault import SymbolicKnowledgeVault, VaultDecision, VaultResult
from .override import DualButtonOverride, OverrideState
from .rhns_dispatcher import RHNSDispatcher

__all__ = [
    "SymbolicAtom",
    "ground_intent",
    "register_predicate",
    "SymbolicKnowledgeVault",
    "VaultDecision",
    "VaultResult",
    "DualButtonOverride",
    "OverrideState",
    "RHNSDispatcher",
]
