# -*- coding: utf-8 -*-
"""
遗传算法决策核（提案第四节）
====================================================================
问题形态：静态组合选优——在"每型几发 + 攻击模式"的组合空间里，
用智能优化算法搜索评分最高的方案。

编码（染色体）：
    [x₁, x₂, …, x_N, m]
    xᵢ ∈ [0, 该型可用数量] 整数，表示第 i 型武器选用的发数；
    m ∈ {1 齐射, 2 连射, 3 混合}。
合法性由编码边界天然保证（不会超出任何一型的可用数量）。

适应度：内部评分（scoring.score_plan）——总命中概率（过杀截断）、
时间效率 1/(1+T)、资源效率（平均单发当量/参考当量）加权合成。
n=0（一发都不选）不是合法方案，适应度记 -1e9。

进化算子：
    选择     锦标赛（k=3）
    交叉     数量向量逐基因均匀交叉 + 模式基因随机继承
    变异     以变异率触发：随机挑一个数量基因 ±1（边界内），模式基因 30% 概率翻转
    精英保留 每代最优 2 个个体直接进入下一代

确定性：固定 random_seed 后结果可复现（同一输入同一输出）。
====================================================================
"""
import random

from . import expander
from . import scoring

# 模式编号（沿用 expander 的定义：1 齐射 / 2 连射 / 3 混合）
MODE_SALVO = expander.MODE_SALVO
MODE_RIPPLE = expander.MODE_RIPPLE
MODE_MIXED = expander.MODE_MIXED

INVALID_SCORE = -1e9  # 非法个体（一发都不选）的适应度


def solve(weapons, cfg):
    """GA 主流程。

    weapons: 规范化武器列表（models.parse_weapons 输出）
    cfg:     生效配置
    返回 dict：
        best_counts / best_mode  最优决策
        best_score / best_metrics
        stats                    求解统计（代数/评估次数/种子/收敛曲线）
    """
    solver_cfg = cfg["solver"]
    pop_size = int(solver_cfg["population"])
    generations = int(solver_cfg["generations"])
    mutation = float(solver_cfg["mutation"])
    seed = solver_cfg.get("seed")
    rng = random.Random(seed)  # 固定种子 → 可复现

    n_types = len(weapons)
    avail = [int(w["available_count"]) for w in weapons]
    if sum(avail) == 0:
        raise ValueError("所有武器的 available_count 均为 0，无可用武器")
    ref_tnt, _ = scoring.reference_tnt(weapons, cfg)

    # ---- 适应度（带记忆化：同一 (数量向量, 模式) 只评估一次） ----
    memo = {}
    eval_counter = [0]

    def fitness(counts, mode):
        key = (tuple(counts), mode)
        if key in memo:
            return memo[key]
        n = sum(counts)
        if n == 0:
            result = (INVALID_SCORE, None)   # 一发都不打不是合法方案
        else:
            # 适应度只依赖"选了哪些发"，与发射顺序无关（P/TNT 与顺序无关，
            # T 只取决于发数与模式）——因此这里直接按数量构造，不排序
            rounds = []
            for w, c in zip(weapons, counts):
                rounds.extend([w] * c)
            t = expander.total_time_only(n, mode, cfg)
            metrics = scoring.evaluate_metrics(rounds, t, ref_tnt, cfg)
            score, _ = scoring.score_plan(metrics, cfg, mode)
            result = (score, metrics)
        memo[key] = result
        eval_counter[0] += 1
        return result

    # ---- 初始种群：随机个体 + 启发式个体（加速收敛） ----
    def random_counts():
        return [rng.randint(0, a) for a in avail]

    population = []  # 每个个体 = [counts(list), mode(int)]

    def push(counts, mode):
        population.append([list(counts), mode])

    # 启发式个体：把搜索先带到"好弹多打"的有望区域
    best_p_idx = max(range(n_types), key=lambda i: weapons[i]["hit_probability"])
    best_tnt_idx = max(range(n_types), key=lambda i: weapons[i]["tnt_kg"])
    push(_clip_onehot(avail, best_p_idx, min(avail[best_p_idx], 6)), MODE_MIXED)
    push(_clip_onehot(avail, best_p_idx, min(avail[best_p_idx], 6)), MODE_SALVO)
    push(_clip_onehot(avail, best_p_idx, 1), MODE_SALVO)
    push(_clip_onehot(avail, best_tnt_idx, min(avail[best_tnt_idx], 6)), MODE_RIPPLE)

    while len(population) < pop_size:
        counts = random_counts()
        if sum(counts) == 0:                    # 空方案无意义，随机补一发
            idx = rng.randrange(n_types)
            counts[idx] = 1
        push(counts, rng.randint(1, 3))

    # ---- 进化主循环 ----
    best = None          # (score, counts, mode, metrics)
    history = []         # 每代最优得分（收敛曲线）

    for _gen in range(generations):
        scored = []
        for counts, mode in population:
            score, metrics = fitness(counts, mode)
            scored.append((score, counts, mode, metrics))
        scored.sort(key=lambda item: item[0], reverse=True)

        gen_best = scored[0]
        history.append(round(gen_best[0], 6))
        if best is None or gen_best[0] > best[0]:
            best = (gen_best[0], list(gen_best[1]), gen_best[2], gen_best[3])

        # ---- 下一代：精英保留 + 遗传算子 ----
        next_pop = [[list(best[1]), best[2]],
                    [list(scored[1][1]), scored[1][2]]]     # 精英 2 名
        while len(next_pop) < pop_size:
            p1 = _tournament(scored, rng)   # (counts, mode)
            p2 = _tournament(scored, rng)
            child_counts, child_mode = _crossover(p1[0], p1[1], p2[0], p2[1], rng)
            child_counts, child_mode = _mutate(child_counts, child_mode,
                                               avail, mutation, rng)
            if sum(child_counts) == 0:                      # 防退化：补一发
                child_counts[rng.randrange(n_types)] = 1
            next_pop.append([child_counts, child_mode])
        population = next_pop

    return {
        "best_counts": best[1],
        "best_mode": best[2],
        "best_score": best[0],
        "best_metrics": best[3],
        "stats": {
            "generations": generations,
            "evaluations": eval_counter[0],
            "seed": seed,
            "population": pop_size,
            "score_history": history,
        },
    }


# ------------------------------------------------------------------
# 遗传算子（内部工具）
# ------------------------------------------------------------------

def _clip_onehot(avail, idx, count):
    """构造"只在第 idx 型上放 count 发、其余为 0"的数量向量（边界内）"""
    v = [0] * len(avail)
    v[idx] = max(1, min(count, avail[idx]))
    return v


def _tournament(scored, rng, k=3):
    """锦标赛选择：随机取 k 个个体，返回适应度最高者的 (counts, mode)"""
    contenders = [scored[rng.randrange(len(scored))] for _ in range(k)]
    winner = max(contenders, key=lambda item: item[0])
    return winner[1], winner[2]


def _crossover(c1, m1, c2, m2, rng):
    """均匀交叉：数量向量逐基因 50% 概率取自任一父代；模式基因随机继承"""
    child = [rng.choice((a, b)) for a, b in zip(c1, c2)]
    mode = m1 if rng.random() < 0.5 else m2
    return child, mode


def _mutate(counts, mode, avail, mutation, rng):
    """变异：以变异率触发一次数量基因 ±1（边界内），模式基因 30% 概率翻转。

    返回变异后的 (counts, mode)。
    """
    if rng.random() >= mutation:
        return counts, mode
    idx = rng.randrange(len(counts))
    step = rng.choice((-1, 1))
    counts[idx] = max(0, min(avail[idx], counts[idx] + step))
    if rng.random() < 0.3:
        mode = rng.randint(1, 3)
    return counts, mode
