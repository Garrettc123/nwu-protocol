"""Neural intent → symbolic atom grounding layer.

Maps continuous embedding vectors to discrete symbolic predicates using
cosine-similarity against registered predicate centroids. Confidence must
exceed the per-predicate threshold for a predicate to be emitted.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

logger = logging.getLogger(__name__)

# Registry: predicate_name → {centroid, threshold}
_PREDICATE_REGISTRY: dict[str, dict] = {}


@dataclass
class SymbolicAtom:
    """A grounded symbolic predicate with its agent binding and confidence."""

    predicate: str
    arguments: list[str]
    confidence: float  # 0.0 – 1.0

    def __str__(self) -> str:
        args = ", ".join(self.arguments)
        return f"{self.predicate}({args})"


def register_predicate(
    name: str,
    centroid: np.ndarray,
    threshold: float = 0.75,
) -> None:
    """Register a symbolic predicate with its embedding centroid.

    Args:
        name: Predicate name (used in ASP / LNN rules).
        centroid: Representative embedding vector for this predicate.
        threshold: Minimum cosine similarity to emit this predicate.
    """
    if centroid.ndim != 1:
        raise ValueError("centroid must be a 1-D array")
    norm = np.linalg.norm(centroid)
    if norm == 0.0:
        raise ValueError("centroid must be non-zero")
    _PREDICATE_REGISTRY[name] = {
        "centroid": centroid / norm,
        "threshold": float(threshold),
    }
    logger.debug("Registered predicate '%s' (threshold=%.2f)", name, threshold)


def clear_registry() -> None:
    """Remove all registered predicates (useful in tests)."""
    _PREDICATE_REGISTRY.clear()


def ground_intent(
    intent_vector: np.ndarray,
    agent_id: str,
    top_k: int = 3,
) -> list[SymbolicAtom]:
    """Map a neural intent embedding to ranked symbolic atoms.

    Args:
        intent_vector: Dense embedding produced by the neural encoder.
        agent_id: Identifier of the requesting agent (becomes an argument).
        top_k: Maximum number of atoms to return.

    Returns:
        List of SymbolicAtom, highest-confidence first, threshold-filtered.

    Raises:
        RuntimeError: If no predicates have been registered.
    """
    if not _PREDICATE_REGISTRY:
        raise RuntimeError("No predicates registered — call register_predicate() first.")

    norm = np.linalg.norm(intent_vector)
    if norm == 0.0:
        logger.warning("Agent %s: zero-norm intent vector — returning empty ground.", agent_id)
        return []
    vec = intent_vector / norm

    scored: list[tuple[float, str]] = []
    for name, meta in _PREDICATE_REGISTRY.items():
        sim = float(np.dot(vec, meta["centroid"]))
        if sim >= meta["threshold"]:
            scored.append((sim, name))

    scored.sort(reverse=True)
    atoms = [
        SymbolicAtom(predicate=name, arguments=[agent_id], confidence=score)
        for score, name in scored[:top_k]
    ]
    logger.debug("Agent %s: grounded %d atom(s) from intent.", agent_id, len(atoms))
    return atoms
