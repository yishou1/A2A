# -*- coding: utf-8 -*-
"""
对外入口：inputs + params → 结果卡（提案 2.3 七项输出 + 参数回显）
====================================================================
本模块是 CLI 与在线服务共用的唯一业务入口：
  1. 解析并校验武器列表（models.parse_weapons）
  2. 三层参数合并（config.apply_param_overrides：白名单/校验/未知键忽略）
  3. GA 求解决策核（solver.solve：每型几发 + 攻击模式）
  4. 展开打击序列与时间轴（expander.expand）
  5. 组装结果卡：七项输出 + 甲方口径对照列 + 参数回显 + 求解统计
====================================================================
"""
from . import config
from . import models
from . import solver
from . import expander
from . import scoring


def solve_from_inputs(inputs, params=None, cfg=None, cfg_warnings=None):
    """业务主入口。

    inputs: 业务输入 {"weapons": [...], "target_id": 可选}
    params: 请求覆盖参数（白名单：salvo_ratio / weights / seed；未知键忽略并回显）
    cfg:    已加载的部署配置；None 则用内置默认
    cfg_warnings: 配置文件层产生的警告（透传到结果）

    返回结果卡 dict（JSON 可序列化）。
    """
    if not isinstance(inputs, dict):
        raise ValueError("inputs 必须是 JSON 对象")

    # ---- 1) 配置：内置默认/部署配置 ← 请求覆盖（白名单+校验+未知键忽略） ----
    base_cfg = cfg or config.BUILTIN_DEFAULTS
    cfg_eff, overridden, ignored = config.apply_param_overrides(base_cfg, params)

    # ---- 2) 武器列表解析与校验（含逐型可用数量兜底） ----
    weapons, input_warnings = models.parse_weapons(
        inputs.get("weapons"), cfg_eff["defaults"]["default_available_count"])
    warnings = list(cfg_warnings or []) + input_warnings

    # ---- 3) GA 求解决策核 ----
    result = solver.solve(weapons, cfg_eff)
    counts, mode = result["best_counts"], result["best_mode"]

    # ---- 4) 展开打击序列与时间轴（含打击顺序策略） ----
    timeline = expander.expand(weapons, counts, mode, cfg_eff)
    ref_tnt, ref_source = scoring.reference_tnt(weapons, cfg_eff)

    # ---- 5) 指标与得分（展开后的逐发行与适应度路径同口径） ----
    rounds = []
    for row in timeline["rounds"]:
        w = weapons[_find_weapon(weapons, row["weapon_id"])]
        rounds.append(w)
    metrics = scoring.evaluate_metrics(rounds, timeline["total_time_s"],
                                       ref_tnt, cfg_eff)
    score, breakdown = scoring.score_plan(metrics, cfg_eff, timeline["effective_mode"])

    # ---- 6) 组装结果卡 ----
    selected_records = _selected_source_records(weapons, counts)
    selected_records.sort(key=lambda item: (
        -item["hit_probability"], item["weapon_id"], item["source_index"]
    ))
    weapon_ids = [item["weapon_id"] for item in selected_records]
    selected_weapons = {}
    summary = []
    for item in selected_records:
        key = str(item["weapon_id"])
        selected_weapons[key] = selected_weapons.get(key, 0) + 1
    for weapon_id, count in selected_weapons.items():
        source = next(
            record
            for group in weapons
            for record in group["_source_records"]
            if record["weapon_id"] == int(weapon_id)
        )
        entry = {
            "weapon_id": int(weapon_id),
            "count": count,
            "hit_probability": source["hit_probability"],
            "tnt_kg": source["tnt_kg"],
        }
        if "weapon_model" in source:
            entry["weapon_model"] = source["weapon_model"]
        summary.append(entry)

    card = {
        "target_id": inputs.get("target_id", ""),
        # --- 输出1：武器数量 ---
        "weapon_count": metrics["n"],
        # --- 输出2：攻击模式（退化归一后的实际模式，见 expander） ---
        "mode": timeline["effective_mode"],
        "mode_name": expander.MODE_NAMES[timeline["effective_mode"]],
        # --- 输出3：总命中概率（标准口径 + 甲方累乘口径对照） ---
        "total_hit_probability": round(metrics["p_hit"], 6),
        "total_hit_probability_client_product": round(metrics["p_hit_client"], 6),
        # --- 输出4：总时间 ---
        "total_time_s": metrics["total_time_s"],
        # --- 输出5：总等效当量 ---
        "total_tnt_kg": metrics["total_tnt_kg"],
        # --- 输出6：选择的武器 IDs（型号计数列表，按打击顺序逐发重复） ---
        "weapon_ids": weapon_ids,
        "selected_weapons": selected_weapons,
        "selection_summary": summary,
        # --- 输出7：得分 ---
        "score": round(score, 6),
        "score_breakdown": breakdown,
        # --- 参数回显（可追溯：本方案在什么参数下算出） ---
        "effective_params": {
            "salvo_ratio": cfg_eff["mode"]["salvo_ratio"],
            "ripple_interval_s": cfg_eff["mode"]["ripple_interval_s"],
            "mode_switch_delay_s": cfg_eff["mode"]["mode_switch_delay_s"],
            "weights": cfg_eff["scoring"]["weights"],
            "p_saturation": cfg_eff["scoring"]["p_saturation"],
            "reference_tnt_kg": cfg_eff["scoring"]["reference_tnt_kg"],
            "time_reference_s": cfg_eff["scoring"]["time_reference_s"],
            "round_reference": cfg_eff["scoring"]["round_reference"],
            "concentration_reference": cfg_eff["scoring"]["concentration_reference"],
            "ripple_order": cfg_eff.get("ripple_order", "by_hit_prob"),
            "seed": cfg_eff["solver"]["seed"],
        },
        "overridden_params": overridden,
        "ignored_params": ignored,
        "warnings": warnings,
        # --- 求解统计 ---
        "solver_stats": {
            "algorithm": "genetic_algorithm",
            "generations": result["stats"]["generations"],
            "evaluations": result["stats"]["evaluations"],
            "population": result["stats"]["population"],
            "seed": result["stats"]["seed"],
        },
    }
    return card


def _find_weapon(weapons, weapon_id):
    for i, w in enumerate(weapons):
        if w["weapon_id"] == weapon_id:
            return i
    raise ValueError("内部错误：weapon_id=%s 不在武器列表中" % weapon_id)


def _selected_source_records(weapons, counts):
    """Map each selected aggregated-model round back to its original input row."""
    selected, source_index = [], 0
    for group, count in zip(weapons, counts):
        remaining = int(count)
        for source in group["_source_records"]:
            take = min(remaining, int(source["available_count"]))
            for _ in range(take):
                selected.append({
                    "weapon_id": source["weapon_id"],
                    "hit_probability": source["hit_probability"],
                    "source_index": source_index,
                })
                source_index += 1
            remaining -= take
            if remaining <= 0:
                break
        if remaining:
            raise ValueError("聚合型号的库存无法映射回原始武器记录")
    return selected
