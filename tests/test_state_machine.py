# -*- coding: utf-8 -*-
import unittest

from flagswitch import FlagState, FlagStateMachine, IllegalTransitionError


class FlagStateMachineTest(unittest.TestCase):
    def test_default_initial_off(self):
        self.assertEqual(FlagStateMachine().state, FlagState.OFF)

    def test_legal_transitions(self):
        sm = FlagStateMachine()
        sm.transition(FlagState.ON)
        self.assertEqual(sm.state, FlagState.ON)
        sm.kill()
        self.assertEqual(sm.state, FlagState.KILLED)
        sm.transition(FlagState.ON)
        self.assertEqual(sm.state, FlagState.ON)
        sm.transition(FlagState.OFF)
        self.assertEqual(sm.state, FlagState.OFF)

    def test_preemptive_kill_from_off(self):
        sm = FlagStateMachine()
        sm.kill()
        self.assertEqual(sm.state, FlagState.KILLED)

    def test_illegal_transitions(self):
        sm = FlagStateMachine(FlagState.KILLED)
        with self.assertRaises(IllegalTransitionError):
            sm.transition(FlagState.OFF)
        with self.assertRaises(IllegalTransitionError):
            sm.kill()  # KILLED -> KILLED 非法

    def test_type_validation(self):
        with self.assertRaises(TypeError):
            FlagStateMachine("on")
        with self.assertRaises(TypeError):
            FlagStateMachine().transition("on")

    def test_is_effective_on(self):
        self.assertTrue(FlagState.ON.is_effective_on)
        self.assertFalse(FlagState.OFF.is_effective_on)
        self.assertFalse(FlagState.KILLED.is_effective_on)


if __name__ == "__main__":
    unittest.main()
