# -*- coding: utf-8 -*-
"""
攻击模式展开：决策（每型几发 + 模式）→ 发射序列与时间轴（提案 2.2）
====================================================================
三种模式与总时间公式：
  1 齐射   全部同时离管                                  T = 0
  2 连射   一发接一发                                    T = (n−1) × 连射间隔
  3 混合   先齐射 n₁ = round(n×占比) 发（同时离管），
           切换延迟后连射剩余 n₂ = n−n₁ 发                T = 切换延迟 + (n₂−1) × 连射间隔

取整规则（本方定稿）：n₁ = int(n×占比 + 0.5)（四舍五入）；
  退化保护：混合模式下若 n₂ == 0（如 n=1），按全齐射处理（T=0）。

打击顺序（纯策略项，不影响任何指标——连射时长只取决于发数）：
  默认 命中概率降序（同概率按输入顺序），可配置 by_input_order。
  依据"好弹先打"：若中途任务中止，前面花费的是效果最好的弹。
====================================================================
"""

# 模式编号（与甲方定义一致：1 齐射 / 2 连射 / 3 混合）
MODE_SALVO = 1
MODE_RIPPLE = 2
MODE_MIXED = 3

MODE_NAMES = {MODE_SALVO: "齐射", MODE_RIPPLE: "连射", MODE_MIXED: "混合"}


def sort_rounds(rounds, ripple_order):
    """打击顺序排序（连射序列的先后）。

    rounds: 每发的引用列表（dict，含 hit_probability 与输入下标 _idx）
    ripple_order: by_hit_prob（默认，命中概率降序）| by_input_order（输入顺序）
    """
    if ripple_order == "by_input_order":
        return sorted(rounds, key=lambda r: r["_idx"])
    # 默认：命中概率降序；同概率保持输入顺序（稳定排序）
    return sorted(rounds, key=lambda r: (-r["hit_probability"], r["_idx"]))


def expand(weapons, counts, mode, cfg):
    """把决策展开成发射序列与时间轴。

    入参：
        weapons 规范化武器列表（models.parse_weapons 的输出）
        counts  与 weapons 对齐的"每型选用发数"列表（GA 染色体数量部分）
        mode    模式编号（1/2/3）
        cfg     生效配置（含 mode 段与 ripple_order）
    返回展开结果 dict：
        n / n1 / n2、total_time_s、rounds（逐发行：序号/编号/型号/相位/发射时刻）
    """
    interval = float(cfg["mode"]["ripple_interval_s"])
    switch_delay = float(cfg["mode"]["mode_switch_delay_s"])
    ratio = float(cfg["mode"]["salvo_ratio"])
    ripple_order = cfg.get("ripple_order", "by_hit_prob")

    # ---- 1) 按每型数量铺开成"发"的引用列表，并按策略排序 ----
    rounds = []
    for w, c in zip(weapons, counts):
        for _ in range(int(c)):
            row = dict(w)
            row["_idx"] = len(rounds)  # 输入稳定序（排序并列时的次序依据）
            rounds.append(row)
    n = len(rounds)
    rounds = sort_rounds(rounds, ripple_order)

    # ---- 2) 拆分齐射/连射两段，并计算总时间 ----
    # 退化归一：混合模式拆出 n₂=0 → 等效全齐射；n₁=0 → 等效纯连射（无切换延迟）
    effective = mode
    if mode == MODE_SALVO:
        n1, n2 = n, 0
        total_time = 0.0
    elif mode == MODE_RIPPLE:
        n1, n2 = 0, n
        total_time = (n - 1) * interval if n >= 1 else 0.0
    else:  # 混合
        n1 = int(n * ratio + 0.5)          # 四舍五入（half-up）
        n1 = max(0, min(n, n1))
        n2 = n - n1
        if n2 == 0:
            effective = MODE_SALVO         # 退化：连射段为空 → 等效全齐射
            total_time = 0.0
        elif n1 == 0:
            effective = MODE_RIPPLE        # 退化：齐射段为空 → 等效纯连射
            total_time = (n - 1) * interval
        else:
            total_time = switch_delay + (n2 - 1) * interval

    # ---- 3) 逐发行：赋予相位与发射时刻（按等效模式） ----
    rows = []
    for seq, r in enumerate(rounds, start=1):
        if effective == MODE_SALVO:
            launch, phase = 0.0, "salvo"
        elif effective == MODE_RIPPLE:
            launch, phase = (seq - 1) * interval, "ripple"
        else:
            if seq <= n1:
                launch, phase = 0.0, "salvo"
            else:
                j = seq - n1 - 1           # 连射段内的序号（0 起）
                launch, phase = switch_delay + j * interval, "ripple"
        rows.append({
            "seq": seq,
            "weapon_id": r["weapon_id"],
            "weapon_model": r.get("weapon_model"),
            "phase": phase,
            "launch_time_s": round(launch, 6),
        })

    return {
        "n": n,
        "requested_mode": mode,            # GA 选择的模式基因
        "effective_mode": effective,       # 退化归一后的实际模式（对外输出用）
        "n1": n1 if effective == MODE_MIXED else None,
        "n2": n2 if effective == MODE_MIXED else None,
        "total_time_s": round(total_time, 6),
        "rounds": rows,
    }


def total_time_only(n, mode, cfg):
    """仅计算总时间（GA 适应度热路径用，不做逐行展开，开销最小）。

    n 为总发数。数值口径与 expand() 完全一致（含退化归一：
    混合模式 n₂=0 → 全齐射 T=0；n₁=0 → 纯连射且无切换延迟）。
    """
    interval = float(cfg["mode"]["ripple_interval_s"])
    switch_delay = float(cfg["mode"]["mode_switch_delay_s"])
    if mode == MODE_SALVO or n <= 1:
        return 0.0
    if mode == MODE_RIPPLE:
        return (n - 1) * interval
    # 混合
    ratio = float(cfg["mode"]["salvo_ratio"])
    n1 = max(0, min(n, int(n * ratio + 0.5)))
    n2 = n - n1
    if n2 == 0:
        return 0.0
    if n1 == 0:
        return (n - 1) * interval
    return switch_delay + (n2 - 1) * interval
