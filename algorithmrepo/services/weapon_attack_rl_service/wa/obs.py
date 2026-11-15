# -*- coding: utf-8 -*-
"""
观测与动作的共享实现 —— 训练端(env.py)和调用端(planner.py)共用的唯一真源
====================================================================
本文件故意不依赖任何训练框架（torch-free，只用 numpy + 本项目模块），
因此推理部署端不需要安装 gymnasium / stable-baselines3。

包含三部分：
  1. 动作编解码（动作编号 <-> 弹型×数量×模式）
  2. 动作合法性判定（动作屏蔽）
  3. 观测向量构建（10 维，含义见 build_obs 注释）
====================================================================
"""
import numpy as np

import config
from data_types import Scenario

OBS_DIM = 10  # 观测向量维数


# ------------------------------------------------------------------
# Scenario 的取值小工具
# ------------------------------------------------------------------

def platform_id_of(scenario):
    return scenario.assignments[0].platform_id


def target_id_of(scenario):
    return scenario.assignments[0].target_id


def weapons_of(scenario):
    """当前平台携带的武器列表"""
    return scenario.platforms_resource[platform_id_of(scenario)].weapons


def weapon_models_of(scenario):
    return [w.weapon_model for w in weapons_of(scenario)]


# ------------------------------------------------------------------
# 1. 动作编解码（全项目唯一的编解码处，改动作定义只改这里）
# ------------------------------------------------------------------

def raw_action_parts(action):
    """动作编号 -> (弹型下标, 数量, 模式编号) 的裸拆包。

    编码规则：action = w * (档数*模式数) + q档下标 * 模式数 + m
    以 2 弹型为例：0~11 号动作属于弹型0，12~23 号属于弹型1。
    """
    per_model = len(config.QUANTITY_TIERS) * 3
    w, rest = divmod(action, per_model)
    q_idx, m = divmod(rest, 3)
    return w, config.QUANTITY_TIERS[q_idx], m


def decode_action(action, weapon_models):
    """动作编号 -> Decision 决策核（带弹型号名）。Decision 定义见 expander.py"""
    from expander import Decision
    w, rounds, mode = raw_action_parts(action)
    w = min(w, len(weapon_models) - 1)  # 越界保护（正常被动作屏蔽挡住）
    return Decision(weapon_index=w, weapon_model=weapon_models[w],
                    rounds=rounds, mode=mode)


# ------------------------------------------------------------------
# 2. 动作合法性判定（动作屏蔽，训练与推理用同一份逻辑）
# ------------------------------------------------------------------

def legal_mask(scenario, n_actions):
    """默认取第一个 assignment 的平台做屏蔽（单目标场景入口）"""
    return legal_mask_for(scenario, platform_id_of(scenario), n_actions)


def legal_mask_for(scenario, platform_id, n_actions):
    """逐格检查各动作是否合法，返回 bool 数组（True=可选）。

    非法条件：
      1) 弹型下标超出平台实际带有的弹型数；
      2) 选的发数 > 该弹型库存；
      3) 齐射要求发数 <= 同时发射通道数 K（K 发都同时出不去就是假齐射）。
    连射 / 齐射+连射 各发错峰离管，单目标场景下恒可行。
    """
    weapons = scenario.platforms_resource[platform_id].weapons
    mask = np.zeros(n_actions, dtype=bool)
    for a in range(n_actions):
        w, q, m = raw_action_parts(a)
        if w >= len(weapons):
            continue
        if q > weapons[w].inventory:
            continue
        if m == config.MODE_SALVO and q > config.SIMUL_CHANNELS:
            continue
        mask[a] = True
    return mask


# ------------------------------------------------------------------
# 3. 观测向量构建
# ------------------------------------------------------------------

def build_obs(scenario, assessment):
    """默认取第一个 assignment 的平台-目标对构建观测（单目标场景入口）"""
    return build_obs_for(scenario, platform_id_of(scenario), assessment)


def build_obs_for(scenario, platform_id, assessment):
    """10 维归一化观测（网络好消化），各维含义：
       [0] 距离 / DIST_REF
       [1] 接近速度 / SPEED_REF
       [2] 目标速度 / SPEED_REF
       [3] 目标价值（0~1，judge.assess_pair 算出）
       [4] 紧迫度 / URGENCY_REF（封顶3）
       [5] 弹型0 库存 / INVENTORY_REF（平台没带该弹型则为0）
       [6] 弹型1 库存 / INVENTORY_REF
       [7] 实际弹型数 / MAX_WEAPON_MODELS
       [8] 未处理目标数 - 1   ← 多目标预留槽，当前恒为0
       [9] 下一目标紧迫度      ← 多目标预留槽，当前恒为0
    """
    weapons = scenario.platforms_resource[platform_id].weapons
    inv = [0.0] * config.MAX_WEAPON_MODELS
    for i, w in enumerate(weapons[:config.MAX_WEAPON_MODELS]):
        inv[i] = w.inventory / config.INVENTORY_REF

    return np.array([
        assessment.distance_m / config.DIST_REF,
        max(assessment.closing_mps, 0.0) / config.SPEED_REF,
        assessment.target_speed_mps / config.SPEED_REF,
        assessment.value,
        min(assessment.urgency_s / config.URGENCY_REF, 3.0),
        inv[0],
        inv[1],
        len(weapons) / config.MAX_WEAPON_MODELS,
        0.0,  # [8] 多目标预留槽
        0.0,  # [9] 多目标预留槽
    ], dtype=np.float32)
