# -*- coding: utf-8 -*-
"""
三层参数模型（提案第五节）：内置默认 < 配置文件 < 请求覆盖
====================================================================
每个参数声明"允许出现在哪几层"：
  * 体系属性（连射间隔/切换延迟/过杀阈值等）只允许到"配置文件"层，
    请求传了也不生效——防止调用方把 0.5s 传成 5s 的事故；
  * 任务策略（齐射占比/评分权重/随机种子）开放到"请求覆盖"层，
    每次调用可按任务味道调整。

规则（提案 5.2，已定稿）：
  * 白名单制：请求只能覆盖 REQUEST_OVERRIDABLE 里列出的键；
  * 已知键校验：非法值抛 ValueError（含键名与合法区间）；
  * 未知键忽略并回显提示：由 api 层收集进结果的 ignored_params。
====================================================================
"""
import copy

# ------------------------------------------------------------------
# 内置默认（代码兜底层）。与 config.default.json 保持一致。
# ------------------------------------------------------------------
BUILTIN_DEFAULTS = {
    "mode": {
        "salvo_ratio": 0.5,        # 混合模式齐射占比（0~1）
        "ripple_interval_s": 0.5,  # 连射间隔（秒），体系属性
        "mode_switch_delay_s": 1.0,# 模式切换延迟（秒），体系属性
    },
    "scoring": {
        "weights": {               # 四项评分权重按配置值直接参与计算。
            "hit_prob": 0.5,
            "time": 0.25,
            "resource": 0.15,
            "concentration": 0.10,
        },
        "p_saturation": 0.99,      # 命中收益的饱和阈值。
        "reference_tnt_kg": "max_single",  # 资源效率归一化参考（数值或 max_single）
        "time_reference_s": 1.0,   # 时间收益参考尺度，单位为秒。
        "round_reference": 100.0,  # 线性发数惩罚的参考发数。
        "concentration_reference": 100.0,  # 齐射集中惩罚的参考发数。
    },
    "defaults": {
        "default_available_count": 4,  # 武器未携带 available_count 时的兜底数量
    },
    "solver": {                    # 遗传算法参数
        "population": 50,
        "generations": 100,
        "mutation": 0.1,
        "seed": None,              # None=每次随机；整数=可复现
    },
    "ripple_order": "by_hit_prob", # 打击顺序策略：by_hit_prob | by_input_order
}

# ------------------------------------------------------------------
# 请求可覆盖白名单（提案 5.1 打 ✓ 的键）。
# 白名单外的键一律忽略并回显提示（用户定稿：忽略 + ignored_params）。
# ------------------------------------------------------------------
REQUEST_OVERRIDABLE = {
    "salvo_ratio": {"range": "[0,1]"},
    "weights": {"keys": ["hit_prob", "time", "resource", "concentration"]},
    "seed": {"type": int},
}


def _deep_merge(base, override):
    """递归合并：override 中的值覆盖 base，嵌套 dict 同步合并，返回新对象。"""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config(config_file=None):
    """内置默认 ← 配置文件（部署级）。

    config_file: 配置文件路径（JSON）；None 或文件不存在时直接用内置默认。
    返回 (配置dict, 警告列表)。配置文件里未知的小节/键不报错（前向兼容），
    但类型/取值非法会在 validate 里拦下。
    """
    import json
    from pathlib import Path

    cfg = copy.deepcopy(BUILTIN_DEFAULTS)
    warnings = []
    if config_file:
        path = Path(config_file)
        if path.is_file():
            try:
                file_cfg = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise ValueError("配置文件解析失败 %s: %s" % (path, exc))
            cfg = _deep_merge(cfg, file_cfg)
        else:
            warnings.append("配置文件不存在，使用内置默认: %s" % path)
    validate_config(cfg)
    return cfg, warnings


def validate_config(cfg):
    """配置合法性校验（部署层与覆盖层共用）。非法直接抛 ValueError。"""
    def _fail(msg):
        raise ValueError("配置非法: " + msg)

    mode = cfg.get("mode", {})
    if not (0.0 <= float(mode.get("salvo_ratio", 0.5)) <= 1.0):
        _fail("salvo_ratio 必须在 [0,1]")
    if not (float(mode.get("ripple_interval_s", 0.5)) > 0):
        _fail("ripple_interval_s 必须 > 0")
    if float(mode.get("mode_switch_delay_s", 1.0)) < 0:
        _fail("mode_switch_delay_s 必须 ≥ 0")

    sc = cfg.get("scoring", {})
    if not (0.0 < float(sc.get("p_saturation", 0.99)) <= 1.0):
        _fail("p_saturation 必须在 (0,1]")
    w = sc.get("weights", {})
    for k in ("hit_prob", "time", "resource", "concentration"):
        if float(w.get(k, 0)) < 0:
            _fail("评分权重 %s 必须 ≥ 0" % k)
    if sum(float(w.get(k, 0)) for k in ("hit_prob", "time", "resource", "concentration")) <= 0:
        _fail("评分权重之和必须 > 0")
    for key in ("time_reference_s", "round_reference", "concentration_reference"):
        if not float(sc.get(key, 0)) > 0:
            _fail("评分参考尺度 %s 必须 > 0" % key)
    ref = sc.get("reference_tnt_kg", "max_single")
    if ref != "max_single" and float(ref) <= 0:
        _fail("reference_tnt_kg 必须为正数或 'max_single'")

    if int(cfg.get("defaults", {}).get("default_available_count", 4)) < 0:
        _fail("default_available_count 必须 ≥ 0")

    solver = cfg.get("solver", {})
    if int(solver.get("population", 50)) < 4:
        _fail("ga.population 必须 ≥ 4")
    if int(solver.get("generations", 100)) < 1:
        _fail("ga.generations 必须 ≥ 1")
    if not (0.0 <= float(solver.get("mutation", 0.1)) <= 1.0):
        _fail("ga.mutation 必须在 [0,1]")

    if cfg.get("ripple_order", "by_hit_prob") not in ("by_hit_prob", "by_input_order"):
        _fail("ripple_order 只能是 by_hit_prob 或 by_input_order")


def apply_param_overrides(cfg, params):
    """请求覆盖层：白名单内的键覆盖配置，并做范围校验。

    返回 (新配置, 覆盖明细dict, 忽略明细dict)。
      * 白名单外  → 忽略（调用方定稿：忽略并回显提示），进忽略明细；
      * 白名单内非法 → 抛 ValueError（调用方能拿到键名与合法区间）。
    """
    out = copy.deepcopy(cfg)
    overridden, ignored = {}, {}
    params = params or {}
    if not isinstance(params, dict):
        raise ValueError("params 必须是 JSON 对象")

    for key, value in params.items():
        if key == "salvo_ratio":
            v = float(value)
            if not (0.0 <= v <= 1.0):
                raise ValueError("参数 salvo_ratio 必须在 [0,1]，收到 %r" % value)
            out["mode"]["salvo_ratio"] = v
            overridden[key] = v
        elif key == "weights":
            if not isinstance(value, dict):
                raise ValueError("参数 weights 必须是对象 {hit_prob,time,resource,concentration}")
            merged = dict(out["scoring"]["weights"])
            for wk, wv in value.items():
                if wk not in ("hit_prob", "time", "resource", "concentration"):
                    raise ValueError("未知评分权重键 %r（合法: hit_prob/time/resource/concentration）" % wk)
                if float(wv) < 0:
                    raise ValueError("评分权重 %s 必须 ≥ 0" % wk)
                merged[wk] = float(wv)
            if sum(merged.values()) <= 0:
                raise ValueError("评分权重之和必须 > 0")
            out["scoring"]["weights"] = merged
            overridden["weights"] = merged
        elif key == "seed":
            out["solver"]["seed"] = int(value)
            overridden[key] = int(value)
        else:
            # 未知键：忽略并回显提示（不参与求解）
            ignored[key] = value

    validate_config(out)
    return out, overridden, ignored
