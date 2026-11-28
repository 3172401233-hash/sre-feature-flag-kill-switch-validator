# -*- coding: utf-8 -*-
import unittest

from flagswitch import (
    CacheEntry,
    CircuitBreakerValidator,
    Delivery,
    FlagSpec,
    FlagState,
    RollbackEvent,
)

ON, OFF, KILLED = FlagState.ON, FlagState.OFF, FlagState.KILLED


def make_validator(**kw):
    kw.setdefault("flags", {"pay": FlagSpec(default=ON, ttl=60)})
    kw.setdefault("now", 1000.0)
    return CircuitBreakerValidator(**kw)


class CrossRegionLatencyTest(unittest.TestCase):
    """跨区域延迟: 断路指令只下发到部分区域, 延迟区域仍在生效。"""

    def test_delayed_region_still_on(self):
        v = make_validator(
            deliveries=[
                Delivery("pay", "cn-east", ON, 0),
                Delivery("pay", "us-west", ON, 0),
                Delivery("pay", "cn-east", KILLED, 900),   # 已到达
                Delivery("pay", "us-west", KILLED, 1200),  # 延迟, now=1000 未到达
            ],
        )
        report = v.validate(["cn-east", "us-west"])
        self.assertEqual(report.effective["cn-east"]["pay"], KILLED)
        self.assertEqual(report.effective["us-west"]["pay"], ON)
        self.assertIn(("pay", "us-west", ON), report.regions_not_closed)
        self.assertFalse(any(r == "cn-east"
                             for _, r, _ in report.regions_not_closed))
        self.assertTrue(any("FORCE_REFRESH" in a and "us-west" in a
                            for a in report.rollback_actions))

    def test_partial_rollout_missing_region_uses_default(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", KILLED, 900)],
        )
        report = v.validate(["cn-east", "eu-central"])
        # eu-central 无任何下发记录 -> 默认 ON, 目标即默认, 不算未关闭
        self.assertEqual(report.effective["eu-central"]["pay"], ON)
        self.assertEqual(report.regions_not_closed, [])


class DependencyFlagTest(unittest.TestCase):
    """依赖开关: 父开关覆盖子开关。"""

    def setUp(self):
        self.flags = {
            "checkout": FlagSpec(default=ON, ttl=60),
            "coupon": FlagSpec(default=ON, parent="checkout", ttl=60),
        }

    def test_parent_kill_overrides_child(self):
        v = make_validator(
            flags=self.flags,
            deliveries=[
                Delivery("checkout", "cn-east", KILLED, 900),
                Delivery("coupon", "cn-east", ON, 950),  # 子开关仍下发 ON
            ],
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["coupon"], OFF)
        self.assertTrue(any("父开关覆盖" in n for n in report.notes))

    def test_parent_on_child_follows_own_state(self):
        v = make_validator(
            flags=self.flags,
            deliveries=[
                Delivery("checkout", "cn-east", ON, 900),
                Delivery("coupon", "cn-east", ON, 950),
            ],
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["coupon"], ON)

    def test_dependency_cycle_detected(self):
        flags = {
            "a": FlagSpec(default=ON, parent="b"),
            "b": FlagSpec(default=ON, parent="a"),
        }
        v = make_validator(flags=flags)
        with self.assertRaises(ValueError):
            v.validate(["cn-east"])

    def test_unknown_parent_raises(self):
        flags = {"a": FlagSpec(default=ON, parent="ghost")}
        v = make_validator(flags=flags)
        with self.assertRaises(KeyError):
            v.validate(["cn-east"])


class CacheResidueTest(unittest.TestCase):
    """缓存残留: 断路后缓存未过期仍返回旧值, 过期后回源。"""

    def test_fresh_stale_cache_keeps_old_value(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", KILLED, 900)],
            caches=[CacheEntry("pay", "cn-east", ON, 980)],  # age=20 <= ttl=60
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["pay"], ON)
        self.assertIn(("pay", "cn-east", ON), report.regions_not_closed)
        self.assertTrue(any("缓存残留" in n for n in report.notes))

    def test_expired_cache_falls_back_to_desired(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", KILLED, 800)],
            caches=[CacheEntry("pay", "cn-east", ON, 900)],  # age=100 > ttl=60
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["pay"], KILLED)
        self.assertEqual(report.regions_not_closed, [])

    def test_expired_cache_with_config_service_down_keeps_stale(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", KILLED, 800)],
            caches=[CacheEntry("pay", "cn-east", ON, 900)],
            service_status={"flag-config": False},
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["pay"], ON)
        self.assertIn(("pay", "cn-east", ON), report.regions_not_closed)
        self.assertTrue(any("配置服务不可用" in n for n in report.notes))

    def test_latest_cache_wins(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", KILLED, 900)],
            caches=[
                CacheEntry("pay", "cn-east", ON, 950),
                CacheEntry("pay", "cn-east", KILLED, 990),  # 已刷新
            ],
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["pay"], KILLED)
        self.assertEqual(report.regions_not_closed, [])


class DependencyServiceTest(unittest.TestCase):
    """依赖服务不可用 -> 失败关闭。"""

    def test_required_service_down_forces_off(self):
        flags = {"pay": FlagSpec(default=ON, ttl=60, requires=("risk-ctl",))}
        v = make_validator(
            flags=flags,
            deliveries=[Delivery("pay", "cn-east", ON, 900)],
            service_status={"risk-ctl": False},
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["pay"], OFF)
        self.assertTrue(any("依赖服务不可用" in n for n in report.notes))

    def test_required_service_up_keeps_state(self):
        flags = {"pay": FlagSpec(default=ON, ttl=60, requires=("risk-ctl",))}
        v = make_validator(
            flags=flags,
            deliveries=[Delivery("pay", "cn-east", ON, 900)],
            service_status={"risk-ctl": True},
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["pay"], ON)


class ErrorScopeAndRollbackTest(unittest.TestCase):
    def test_error_scope_and_rollback_actions(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", ON, 0)],
            error_rates={("pay", "cn-east"): 0.20},
            error_threshold=0.05,
        )
        report = v.validate(["cn-east"])
        self.assertIn(("pay", "cn-east", 0.20), report.error_scope)
        self.assertTrue(any(a.startswith("ROLLBACK pay@cn-east")
                            for a in report.rollback_actions))

    def test_error_below_threshold_ignored(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", ON, 0)],
            error_rates={("pay", "cn-east"): 0.01},
            error_threshold=0.05,
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.error_scope, [])
        self.assertEqual(report.rollback_actions, [])

    def test_killed_flag_with_high_error_not_in_scope(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", KILLED, 900)],
            error_rates={("pay", "cn-east"): 0.50},
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.error_scope, [])

    def test_rollback_event_applies_as_desired(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", ON, 0)],
            rollback_events=[RollbackEvent("pay", "cn-east", KILLED, 950)],
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["pay"], KILLED)

    def test_future_rollback_event_ignored(self):
        v = make_validator(
            deliveries=[Delivery("pay", "cn-east", ON, 0)],
            rollback_events=[RollbackEvent("pay", "cn-east", KILLED, 1500)],
        )
        report = v.validate(["cn-east"])
        self.assertEqual(report.effective["cn-east"]["pay"], ON)


class FlagSpecValidationTest(unittest.TestCase):
    def test_invalid_spec_args(self):
        with self.assertRaises(TypeError):
            FlagSpec(default="on")
        with self.assertRaises(ValueError):
            FlagSpec(default=ON, ttl=-1)


if __name__ == "__main__":
    unittest.main()
