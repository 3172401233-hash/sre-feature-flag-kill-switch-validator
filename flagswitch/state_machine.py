# -*- coding: utf-8 -*-
"""开关状态机。

状态模型:
    OFF    关闭(初始/默认)
    ON     开启
    KILLED 紧急断路(由 ON 或 OFF 触发, 优先级最高的关闭态)

合法迁移:
    OFF    -> ON      常规开启
    ON     -> OFF     常规关闭
    ON     -> KILLED  紧急断路
    OFF    -> KILLED  预防性断路
    KILLED -> ON      故障恢复后重新开启
"""

from enum import Enum


class FlagState(Enum):
    OFF = "off"
    ON = "on"
    KILLED = "killed"

    @property
    def is_effective_on(self):
        """断路语义下, 只有 ON 视为生效开启。"""
        return self is FlagState.ON


class IllegalTransitionError(ValueError):
    """非法状态迁移。"""


_TRANSITIONS = {
    FlagState.OFF: frozenset({FlagState.ON, FlagState.KILLED}),
    FlagState.ON: frozenset({FlagState.OFF, FlagState.KILLED}),
    FlagState.KILLED: frozenset({FlagState.ON}),
}


class FlagStateMachine(object):
    """单个开关的状态机, 只负责迁移合法性校验。"""

    def __init__(self, initial=FlagState.OFF):
        if not isinstance(initial, FlagState):
            raise TypeError("initial 必须是 FlagState")
        self._state = initial

    @property
    def state(self):
        return self._state

    def can_transition(self, target):
        return target in _TRANSITIONS[self._state]

    def transition(self, target):
        if not isinstance(target, FlagState):
            raise TypeError("target 必须是 FlagState")
        if not self.can_transition(target):
            raise IllegalTransitionError(
                "非法迁移: %s -> %s" % (self._state.value, target.value)
            )
        self._state = target
        return self._state

    def kill(self):
        """紧急断路: OFF/ON 均可进入 KILLED。"""
        return self.transition(FlagState.KILLED)
