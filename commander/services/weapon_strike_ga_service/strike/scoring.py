# -*- coding: utf-8 -*-
"""
评分（当前遗传算法四项评分）
====================================================================
对方案（每发的引用列表 + 总时间）计算量化指标与加权得分：

  总命中概率  P = 1 − ∏(1 − pᵢ)   逐发合成（标准口径）
              另附甲方口径对照值 ∏pᵢ（累乘，随发数增大而减小——见提案 4.3，
              该口径数学反向，仅作对照输出，不参与评分）
  总时间      T（expander 给出）
  命中收益    w_p × min(P, P_sat) / P_sat
  时间收益    w_t × 1 / (1 + T / T_ref)
  发数惩罚    −w_n × n / N_ref
  集中惩罚    −w_k × K_peak / K_ref
  总评分      四项直接相加；权重不再归一化
====================================================================
"""


def reference_tnt(weapons, cfg):
    """保留兼容输出所需的归一化参考当量。

    reference_tnt_kg = "max_single" → 取全部可用型号中最大的单发当量；
    数值 → 直接使用配置值。返回 (参考值, 参考来源说明)。
    """
    ref = cfg["scoring"]["reference_tnt_kg"]
    if ref == "max_single":
        values = [float(w["tnt_kg"]) for w in weapons] or [0.0]
        return max(values), "max_single"
    return float(ref), "configured"


def evaluate_metrics(rounds, total_time_s, ref_tnt, cfg):
    """计算方案的全部量化指标（不含加权得分，得分见 score_plan）。"""
    n = len(rounds)
    if n == 0:
        raise ValueError("空方案无法评估")

    # ---- 总命中概率（标准口径：未命中概率连乘后取补） ----
    miss = 1.0
    product = 1.0  # 甲方口径对照：命中概率直接累乘
    total_tnt = 0.0
    for r in rounds:
        p = float(r["hit_probability"])
        miss *= (1.0 - p)
        product *= p
        total_tnt += float(r["tnt_kg"])
    p_hit = 1.0 - miss

    # ---- 资源效率：平均单发当量 / 参考当量，截断到 [0,1] ----
    avg_tnt = total_tnt / n
    if ref_tnt and ref_tnt > 0:
        resource = min(1.0, max(0.0, avg_tnt / float(ref_tnt)))
    else:
        resource = 0.0

    return {
        "n": n,
        "p_hit": p_hit,                          # 标准口径总命中概率
        "p_hit_client": product,                 # 甲方累乘口径（对照列）
        "total_time_s": round(float(total_time_s), 6),
        "total_tnt_kg": round(total_tnt, 6),
        "avg_tnt_kg": round(avg_tnt, 6),
        "resource_efficiency": round(resource, 6),
    }


def score_plan(metrics, cfg, mode=1):
    """按四项定稿公式计算总评分；权重直接使用，不进行归一化。"""
    w = cfg["scoring"]["weights"]
    weights = {key: float(w[key]) for key in ("hit_prob", "time", "resource", "concentration")}
    if any(value < 0 for value in weights.values()) or sum(weights.values()) <= 0:
        raise ValueError("评分权重之和必须 > 0")

    p_sat = float(cfg["scoring"]["p_saturation"])
    p_capped = min(metrics["p_hit"], p_sat)
    hit_reward = p_capped / p_sat
    n = int(metrics["n"])
    salvo_ratio = float(cfg["mode"]["salvo_ratio"])
    if mode == 1:
        k_peak = n
    elif mode == 2:
        k_peak = 1
    elif mode == 3:
        salvo_count = max(0, min(n, int(n * salvo_ratio + 0.5)))
        ripple_count = n - salvo_count
        k_peak = 1 if salvo_count == 0 else (n if ripple_count == 0 else salvo_count)
    else:
        raise ValueError("攻击模式必须为 1、2 或 3")

    time_ref = float(cfg["scoring"]["time_reference_s"])
    round_ref = float(cfg["scoring"]["round_reference"])
    concentration_ref = float(cfg["scoring"]["concentration_reference"])
    hit_term = weights["hit_prob"] * hit_reward
    time_term = weights["time"] / (1.0 + float(metrics["total_time_s"]) / time_ref)
    round_penalty = -weights["resource"] * n / round_ref
    concentration_penalty = -weights["concentration"] * k_peak / concentration_ref
    res_term = round_penalty + concentration_penalty
    score = hit_term + time_term + res_term

    return score, {
        "hit_term": round(hit_term, 6),
        "time_term": round(time_term, 6),
        "resource_term": round(res_term, 6),
        "round_penalty": round(round_penalty, 6),
        "concentration_penalty": round(concentration_penalty, 6),
        "k_peak": k_peak,
        "weights_effective": {
            **{key: round(value, 6) for key, value in weights.items()},
        },
        "p_capped": round(p_capped, 6),
        "hit_reward": round(hit_reward, 6),
    }
