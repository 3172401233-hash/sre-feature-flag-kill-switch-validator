"""功能开关状态机与紧急断路验证器。

纯本地计算, 不调用任何真实开关平台 / 配置中心。
"""

from .state_machine import FlagState, FlagStateMachine, IllegalTransitionError
from .validator import (
    CacheEntry,
    Delivery,
    FlagSpec,
    RollbackEvent,
    ValidationReport,
    CircuitBreakerValidator,
)

__all__ = [
    "FlagState",
    "FlagStateMachine",
    "IllegalTransitionError",
    "CacheEntry",
    "Delivery",
    "FlagSpec",
    "RollbackEvent",
    "ValidationReport",
    "CircuitBreakerValidator",
]
