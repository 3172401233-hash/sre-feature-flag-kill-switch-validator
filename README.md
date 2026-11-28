# sre-feature-flag-kill-switch-validator

验证功能开关、紧急断路和依赖回滚。

> **重要说明**: 本项目是**纯本地仿真/验证工具**, 所有输入(下发记录、缓存、
> 错误率、服务可用性)均由调用方以数据结构传入, **不调用任何真实开关平台、
> 配置中心或线上服务**, 不产生任何外部副作用。用于在变更前离线评估
> "关闭主开关后各地区实际生效状态"。

## 环境

- Python 3.8.2+(仅标准库, 无第三方依赖)

## 组成

- `flagswitch/state_machine.py` — 开关状态机, 状态 `OFF / ON / KILLED`,
  校验迁移合法性(`KILLED` 只能恢复为 `ON`)
- `flagswitch/validator.py` — 断路验证器 `CircuitBreakerValidator`,
  计算每地区实际生效状态并输出诊断报告

## 输入

| 输入 | 说明 |
| --- | --- |
| `flags` | `{开关名: FlagSpec(default, parent, ttl, requires)}` |
| `deliveries` | 下发记录 `(flag, region, state, delivered_at)`, 支持部分下发 |
| `caches` | 地区缓存 `(flag, region, value, cached_at)` |
| `error_rates` | `{(flag, region): 错误率}` |
| `rollback_events` | 已执行的回滚事件, 作为高优先级下发参与计算 |
| `service_status` | 依赖服务可用性; 保留名 `flag-config` 表示配置服务本身 |
| `now` / `error_threshold` | 评估时刻 / 错误率阈值 |

## 生效状态判定规则(优先级从高到低)

1. **依赖服务不可用** → 强制 `OFF`(失败关闭)
2. **缓存未过期** → 返回缓存值(可能是断路前的旧值, 即缓存残留)
3. **缓存过期** → 回源取目标状态; 若配置服务不可用则继续残留旧值
4. **父开关覆盖** → 父开关生效非 `ON` 时, 子开关强制 `OFF`

## 输出(ValidationReport)

- `effective`: 每地区每开关的实际生效状态
- `regions_not_closed`: 意图关闭(含在途断路指令)但实际仍 `ON` 的地区
- `error_scope`: 生效为 `ON` 且错误率超过阈值的范围
- `rollback_actions`: 建议动作(`FORCE_REFRESH` / `ROLLBACK`)
- `notes`: 诊断信息(缓存残留、父开关覆盖、服务不可用等)

## 示例

```python
from flagswitch import (
    CacheEntry, CircuitBreakerValidator, Delivery, FlagSpec, FlagState,
)

v = CircuitBreakerValidator(
    flags={"pay": FlagSpec(default=FlagState.ON, ttl=60)},
    deliveries=[Delivery("pay", "cn-east", FlagState.KILLED, 900)],
    caches=[CacheEntry("pay", "cn-east", FlagState.ON, 980)],  # 未过期的旧值
    now=1000.0,
)
report = v.validate(["cn-east"])
print(report.regions_not_closed)  # [('pay', 'cn-east', FlagState.ON)]
print(report.rollback_actions)    # ['FORCE_REFRESH pay@cn-east: ...']
```

## 测试

```bash
python -m unittest
```

覆盖: 跨区域下发延迟、部分下发、父开关依赖覆盖、缓存残留/TTL 过期、
配置服务不可用、依赖服务失败关闭、错误率阈值与回滚动作、状态机迁移合法性。
