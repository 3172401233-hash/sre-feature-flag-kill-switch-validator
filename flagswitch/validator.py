# -*- coding: utf-8 -*-
"""断路验证器。

输入(全部为本地数据, 不访问真实开关平台):
    flags           开关定义: 默认状态 / 父开关依赖 / 缓存 TTL / 依赖服务
    deliveries      下发记录: (开关, 地区, 目标状态, 下发时间), 支持部分下发
    caches          地区缓存: (开关, 地区, 缓存值, 写入时间)
    error_rates     错误率: (开关, 地区) -> 0.0~1.0
    rollback_events 已执行的回滚事件(作为高优先级下发参与计算)
    service_status  依赖服务可用性: 服务名 -> bool
    now             评估时刻(秒级时间戳)

输出 ValidationReport:
    effective           每地区每开关的实际生效状态
    regions_not_closed  期望关闭(KILLED/OFF)但实际仍 ON 的 (开关, 地区)
    error_scope         生效为 ON 且错误率超过阈值的 (开关, 地区, 错误率)
    rollback_actions    建议的回滚动作列表
"""

from collections import namedtuple

from .state_machine import FlagState


class FlagSpec(object):
    """开关定义。

    :param default: 无任何下发记录时的默认状态
    :param parent:  父开关名; 父开关在某地区生效为非 ON 时, 子开关被强制覆盖为 OFF
    :param ttl:     地区缓存 TTL(秒)
    :param requires: 依赖服务名列表; 任一不可用则该开关强制 OFF(失败关闭)
    """

    def __init__(self, default=FlagState.OFF, parent=None, ttl=0.0, requires=()):
        if not isinstance(default, FlagState):
            raise TypeError("default 必须是 FlagState")
        if ttl < 0:
            raise ValueError("ttl 不能为负")
        self.default = default
        self.parent = parent
        self.ttl = float(ttl)
        self.requires = tuple(requires)


Delivery = namedtuple("Delivery", ["flag", "region", "state", "delivered_at"])
CacheEntry = namedtuple("CacheEntry", ["flag", "region", "value", "cached_at"])
RollbackEvent = namedtuple("RollbackEvent", ["flag", "region", "to_state", "at"])


class ValidationReport(object):
    def __init__(self):
        self.effective = {}           # region -> {flag: FlagState}
        self.regions_not_closed = []  # [(flag, region, effective_state)]
        self.error_scope = []         # [(flag, region, error_rate)]
        self.rollback_actions = []    # [str]
        self.notes = []               # [str] 诊断信息(缓存残留/服务不可用等)

    def __repr__(self):
        return (
            "ValidationReport(not_closed=%d, error_scope=%d, actions=%d)"
            % (len(self.regions_not_closed), len(self.error_scope),
               len(self.rollback_actions))
        )


class CircuitBreakerValidator(object):
    def __init__(self, flags, deliveries=(), caches=(), error_rates=None,
                 rollback_events=(), service_status=None, now=0.0,
                 error_threshold=0.05):
        """
        :param flags: {flag_name: FlagSpec}
        :param deliveries: Delivery 列表(部分下发: 缺失地区走默认态)
        :param caches: CacheEntry 列表(每地区每开关取最新一条)
        :param error_rates: {(flag, region): float}
        :param rollback_events: RollbackEvent 列表, 视为同时刻优先下发的状态
        :param service_status: {service_name: bool}, 缺省视为可用;
            保留服务名 "flag-config" 表示配置/下发服务本身
        :param now: 评估时刻
        :param error_threshold: 错误率阈值, 超过且生效为 ON 则计入 error_scope
        """
        self.flags = dict(flags)
        self.deliveries = list(deliveries)
        self.caches = list(caches)
        self.error_rates = dict(error_rates or {})
        self.rollback_events = list(rollback_events)
        self.service_status = dict(service_status or {})
        self.now = float(now)
        self.error_threshold = float(error_threshold)

    # ---- 内部计算 ----

    def _desired_state(self, flag, region, include_pending=False):
        """地区目标状态: 最新下发/回滚事件优先, 否则用默认态。

        :param include_pending: True 时包含在途(生效时刻晚于 now)的指令,
            用于判断操作意图; False 时只算已到达指令, 用于生效状态计算。
        """
        spec = self.flags[flag]
        best_state = spec.default
        best_at = None
        for d in self.deliveries:
            if d.flag == flag and d.region == region \
                    and (include_pending or d.delivered_at <= self.now):
                if best_at is None or d.delivered_at >= best_at:
                    best_state, best_at = d.state, d.delivered_at
        for r in self.rollback_events:
            if r.flag == flag and r.region == region \
                    and (include_pending or r.at <= self.now):
                if best_at is None or r.at >= best_at:
                    best_state, best_at = r.to_state, r.at
        return best_state

    def _latest_cache(self, flag, region):
        latest = None
        for c in self.caches:
            if c.flag == flag and c.region == region:
                if latest is None or c.cached_at >= latest.cached_at:
                    latest = c
        return latest

    def _service_available(self, flag):
        spec = self.flags[flag]
        return all(self.service_status.get(svc, True) for svc in spec.requires)

    def _config_service_available(self):
        return self.service_status.get("flag-config", True)

    def _effective_unlocked(self, flag, region, report):
        """不考虑父开关覆盖时的生效状态(处理缓存与 TTL)。"""
        spec = self.flags[flag]
        desired = self._desired_state(flag, region)
        cache = self._latest_cache(flag, region)

        if cache is None:
            return desired

        age = self.now - cache.cached_at
        if age <= spec.ttl:
            if cache.value != desired:
                report.notes.append(
                    "缓存残留: %s@%s 缓存值=%s 与目标=%s 不一致 "
                    "(age=%.0fs, ttl=%.0fs)"
                    % (flag, region, cache.value.value, desired.value,
                       age, spec.ttl)
                )
            return cache.value

        # 缓存已过期
        if not self._config_service_available():
            report.notes.append(
                "缓存过期且配置服务不可用: %s@%s 继续使用过期值=%s"
                % (flag, region, cache.value.value)
            )
            return cache.value  # 无法刷新, 残留旧值
        return desired  # 过期后回源, 拿到目标状态

    def effective_state(self, flag, region, report, _resolving=()):
        """地区实际生效状态: 依赖服务 -> 缓存/TTL -> 父开关覆盖。"""
        if flag in _resolving:
            raise ValueError(
                "开关依赖成环: %s" % " -> ".join(_resolving + (flag,)))
        spec = self.flags[flag]

        if not self._service_available(flag):
            report.notes.append(
                "依赖服务不可用: %s@%s 强制 OFF (requires=%s)"
                % (flag, region, ",".join(spec.requires))
            )
            return FlagState.OFF

        state = self._effective_unlocked(flag, region, report)

        if spec.parent is not None:
            if spec.parent not in self.flags:
                raise KeyError("未知父开关: %s" % spec.parent)
            parent_state = self.effective_state(
                spec.parent, region, report, _resolving + (flag,)
            )
            if not parent_state.is_effective_on:
                if state.is_effective_on:
                    report.notes.append(
                        "父开关覆盖: %s@%s 父开关 %s=%s, 强制 OFF"
                        % (flag, region, spec.parent, parent_state.value)
                    )
                return FlagState.OFF
        return state

    # ---- 主入口 ----

    def validate(self, regions):
        report = ValidationReport()
        for region in regions:
            report.effective[region] = {}
            for flag in self.flags:
                report.effective[region][flag] = self.effective_state(
                    flag, region, report
                )

        for region in regions:
            for flag, state in report.effective[region].items():
                # 操作意图(含在途指令)为关闭, 但实际仍 ON -> 未关闭
                intended = self._desired_state(flag, region, include_pending=True)
                if not intended.is_effective_on and state.is_effective_on:
                    report.regions_not_closed.append((flag, region, state))
                    report.rollback_actions.append(
                        "FORCE_REFRESH %s@%s: 目标=%s 但生效=ON, "
                        "强制刷新缓存并重发断路指令"
                        % (flag, region, intended.value)
                    )
                rate = self.error_rates.get((flag, region))
                if rate is not None and state.is_effective_on \
                        and rate >= self.error_threshold:
                    report.error_scope.append((flag, region, rate))
                    report.rollback_actions.append(
                        "ROLLBACK %s@%s: 生效=ON 且错误率 %.2f%% >= 阈值 "
                        "%.2f%%, 执行 KILLED 回滚"
                        % (flag, region, rate * 100,
                           self.error_threshold * 100)
                    )
        return report
