"""Tests for the NSR (Neuro-Symbolic Reasoning) module."""

from __future__ import annotations

import time

import numpy as np
import pytest

from nwu_protocol.services.nsr.grounding import (
    SymbolicAtom,
    clear_registry,
    ground_intent,
    register_predicate,
)
from nwu_protocol.services.nsr.knowledge_vault import (
    SymbolicKnowledgeVault,
    VaultDecision,
)
from nwu_protocol.services.nsr.override import (
    DualButtonOverride,
    OverrideState,
    _AUDIT_LOG,
)
from nwu_protocol.services.nsr.rhns_dispatcher import RHNSDispatcher


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

DIM = 4


def make_vec(*values: float) -> np.ndarray:
    return np.array(values, dtype=float)


# ---------------------------------------------------------------------------
# Grounding
# ---------------------------------------------------------------------------

class TestGrounding:
    def setup_method(self):
        clear_registry()

    def test_register_and_ground_basic(self):
        centroid = make_vec(1.0, 0.0, 0.0, 0.0)
        register_predicate("move", centroid, threshold=0.9)

        intent = make_vec(0.99, 0.0, 0.1, 0.0)
        atoms = ground_intent(intent, "agent_1")

        assert len(atoms) == 1
        assert atoms[0].predicate == "move"
        assert atoms[0].arguments == ["agent_1"]
        assert atoms[0].confidence > 0.9

    def test_below_threshold_returns_empty(self):
        centroid = make_vec(1.0, 0.0, 0.0, 0.0)
        register_predicate("move", centroid, threshold=0.99)

        intent = make_vec(0.0, 1.0, 0.0, 0.0)  # orthogonal
        atoms = ground_intent(intent, "agent_1")
        assert atoms == []

    def test_top_k_respected(self):
        for i, name in enumerate(["a", "b", "c", "d"]):
            v = np.zeros(4)
            v[i] = 1.0
            register_predicate(name, v, threshold=0.0)

        intent = make_vec(0.6, 0.6, 0.0, 0.0)
        atoms = ground_intent(intent, "agent_1", top_k=2)
        assert len(atoms) <= 2

    def test_zero_vector_returns_empty(self):
        register_predicate("move", make_vec(1.0, 0.0, 0.0, 0.0))
        atoms = ground_intent(make_vec(0.0, 0.0, 0.0, 0.0), "agent_1")
        assert atoms == []

    def test_no_registry_raises(self):
        with pytest.raises(RuntimeError, match="No predicates registered"):
            ground_intent(make_vec(1.0, 0.0, 0.0, 0.0), "agent_1")

    def test_invalid_centroid_raises(self):
        with pytest.raises(ValueError):
            register_predicate("bad", np.zeros((2, 2)))

    def test_zero_centroid_raises(self):
        with pytest.raises(ValueError):
            register_predicate("bad", make_vec(0.0, 0.0, 0.0, 0.0))

    def test_symbolic_atom_str(self):
        atom = SymbolicAtom("move", ["agent_1", "waypoint_3"], 0.95)
        assert str(atom) == "move(agent_1, waypoint_3)"


# ---------------------------------------------------------------------------
# Knowledge Vault
# ---------------------------------------------------------------------------

class TestKnowledgeVault:
    def setup_method(self):
        self.vault = SymbolicKnowledgeVault()

    def _atom(self, predicate: str, agent: str = "a1", confidence: float = 0.9) -> SymbolicAtom:
        return SymbolicAtom(predicate=predicate, arguments=[agent], confidence=confidence)

    def test_permit_no_conflicts(self):
        result = self.vault.evaluate([self._atom("move")])
        assert result.decision == VaultDecision.PERMIT
        assert result.conflicting_atoms == []

    def test_block_prohibited_action(self):
        self.vault.load_policy("prohibited(move, a1).")
        result = self.vault.evaluate([self._atom("move", "a1")])
        assert result.decision in (VaultDecision.BLOCK, VaultDecision.ESCALATE)

    def test_escalate_on_multiple_resource_conflicts(self):
        # Escalation fires on soft conflicts (resource contention), not hard prohibition.
        # Three actions competing for the same two exclusive resources → >2 conflict atoms.
        self.vault.load_policy(
            "exclusive_resource(gpu_0). exclusive_resource(gpu_1)."
        )
        self.vault.assert_fact("holds(assigned(move, gpu_0)).")
        self.vault.assert_fact("holds(assigned(attack, gpu_0)).")
        self.vault.assert_fact("holds(assigned(deploy, gpu_1)).")
        self.vault.assert_fact("holds(assigned(scan, gpu_1)).")
        atoms = [
            self._atom("move"), self._atom("attack"),
            self._atom("deploy"), self._atom("scan"),
        ]
        result = self.vault.evaluate(atoms)
        assert result.decision == VaultDecision.ESCALATE

    def test_assert_and_retract_fact(self):
        self.vault.assert_fact("prohibited(move, a1).")
        result = self.vault.evaluate([self._atom("move")])
        assert result.decision in (VaultDecision.BLOCK, VaultDecision.ESCALATE)

        self.vault.retract_fact("prohibited(move, a1).")
        result2 = self.vault.evaluate([self._atom("move")])
        assert result2.decision == VaultDecision.PERMIT

    def test_retract_nonexistent_does_not_raise(self):
        self.vault.retract_fact("nonexistent(x).")  # should not raise

    def test_reset_facts_clears_state(self):
        self.vault.assert_fact("prohibited(move, a1).")
        self.vault.reset_facts()
        result = self.vault.evaluate([self._atom("move")])
        assert result.decision == VaultDecision.PERMIT

    def test_exclusive_resource_conflict(self):
        self.vault.load_policy("exclusive_resource(gpu_0).")
        self.vault.assert_fact("holds(assigned(move, gpu_0)).")
        self.vault.assert_fact("holds(assigned(attack, gpu_0)).")
        atoms = [self._atom("move"), self._atom("attack")]
        result = self.vault.evaluate(atoms)
        assert len(result.conflicting_atoms) >= 1


# ---------------------------------------------------------------------------
# DualButtonOverride
# ---------------------------------------------------------------------------

class TestDualButtonOverride:
    def setup_method(self):
        _AUDIT_LOG.clear()
        self.override = DualButtonOverride(hmac_secret=b"test-secret")

    def test_full_activation_cycle(self):
        assert not self.override.is_active()
        token = self.override.arm("alice", "P0 incident")
        confirmed = self.override.confirm("bob", token)
        assert confirmed
        assert self.override.is_active()
        self.override.reset()
        assert not self.override.is_active()

    def test_same_operator_cannot_confirm(self):
        token = self.override.arm("alice", "test")
        result = self.override.confirm("alice", token)
        assert result is False
        assert not self.override.is_active()

    def test_wrong_token_rejected(self):
        self.override.arm("alice", "test")
        result = self.override.confirm("bob", "wrongtoken")
        assert result is False

    def test_double_arm_raises(self):
        self.override.arm("alice", "first")
        with pytest.raises(RuntimeError, match="already armed"):
            self.override.arm("charlie", "second")

    def test_cancel_before_confirm(self):
        token = self.override.arm("alice", "test")
        self.override.cancel("alice")
        result = self.override.confirm("bob", token)
        assert result is False

    def test_window_expiry(self):
        import nwu_protocol.services.nsr.override as override_mod
        original = override_mod.OVERRIDE_WINDOW_SECONDS
        override_mod.OVERRIDE_WINDOW_SECONDS = 0.01
        try:
            token = self.override.arm("alice", "test")
            time.sleep(0.05)
            result = self.override.confirm("bob", token)
            assert result is False
        finally:
            override_mod.OVERRIDE_WINDOW_SECONDS = original

    def test_audit_log_records_events(self):
        token = self.override.arm("alice", "test")
        self.override.confirm("bob", token)
        self.override.reset()
        events = [e["event"] for e in _AUDIT_LOG]
        assert "ARM" in events
        assert "CONFIRM" in events
        assert "RESET" in events

    def test_is_idle_initially(self):
        assert not self.override.is_active()


# ---------------------------------------------------------------------------
# RHNSDispatcher
# ---------------------------------------------------------------------------

class TestRHNSDispatcher:
    def setup_method(self):
        clear_registry()
        _AUDIT_LOG.clear()

        centroid = make_vec(1.0, 0.0, 0.0, 0.0)
        register_predicate("move", centroid, threshold=0.5)

        self.vault = SymbolicKnowledgeVault()
        self.override = DualButtonOverride(hmac_secret=b"test-secret")
        self.executed: list = []

        def executor(atoms, agent_id):
            self.executed.append((atoms, agent_id))
            return {"status": "ok", "atoms": [str(a) for a in atoms]}

        self.dispatcher = RHNSDispatcher(self.vault, self.override, executor)

    def test_permit_path_calls_executor(self):
        intent = make_vec(1.0, 0.0, 0.0, 0.0)
        result = self.dispatcher.dispatch(intent, "agent_1")
        assert result["decision"] == "permit"
        assert len(self.executed) == 1

    def test_block_path_skips_executor(self):
        self.vault.load_policy("prohibited(move, agent_1).")
        intent = make_vec(1.0, 0.0, 0.0, 0.0)
        result = self.dispatcher.dispatch(intent, "agent_1")
        assert result["decision"] in ("block", "escalate")
        assert len(self.executed) == 0

    def test_override_bypasses_vault(self):
        self.vault.load_policy("prohibited(move, agent_1).")
        token = self.override.arm("alice", "P0")
        self.override.confirm("bob", token)

        intent = make_vec(1.0, 0.0, 0.0, 0.0)
        result = self.dispatcher.dispatch(intent, "agent_1")
        assert result["decision"] == "override"
        assert len(self.executed) == 1
        assert not self.override.is_active()

    def test_no_ground_returns_no_ground(self):
        intent = make_vec(0.0, 0.0, 0.0, 0.0)  # zero vector
        result = self.dispatcher.dispatch(intent, "agent_1")
        assert result["decision"] == "no_ground"
        assert len(self.executed) == 0
