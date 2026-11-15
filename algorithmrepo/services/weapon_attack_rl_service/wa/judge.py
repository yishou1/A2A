# -*- coding: utf-8 -*-
"""
考官：目标价值评估 + 决策打分（RL 的奖励函数所在地）
====================================================================
考官回答两个问题：
  1. 这个目标"值多少分"（目标价值）—— 用甲方输入里已有的运动数据加权算出；
  2. 这个决策"得多少分"（奖励）—— 毁伤收益 - 弹药成本 + 模式条令加分。

奖励公式里的 p 来自 config 的假设参数（只在训练时用，运行时不需要）。
将来接仿真环境：把 compute_reward 换成"跑一次仿真取结果"，接口不变。
====================================================================
"""
from dataclasses import dataclass

import config
import geo
from data_types import PlatformMotion, TargetInfo


@dataclass
class Assessment:
    """对某"平台-目标"对的几何/价值评估结果（观测向量和奖励都要用）"""
    distance_m: float      # 三维斜距
    closing_mps: float     # 接近速度
    urgency_s: float       # 紧迫度 = 距离/接近速度（越小越急）
    target_speed_mps: float
    value: float           # 目标价值 0~1


# ------------------------------------------------------------------
# 目标价值（回答"值多少分"）
# ------------------------------------------------------------------

def assess_pair(own, tgt):
    """几何解算 + 目标价值计算。

    价值构成（各项构造上不超过1，加权后天然落在0~1）：
      速度分 = 目标速度/速度参考（封顶1）
      距离分 = DIST_REF/(DIST_REF+距离)   —— 半衰式：越近分越高
      接近分 = 接近速度/速度参考（封顶1） —— 迎面越快越危险
    """
    dist = geo.distance_m(own, tgt)
    closing = geo.closing_speed_mps(own, tgt)

    # 紧迫度 = 距离 / 接近速度（除零保护：几乎不接近时给个极大值）
    urgency = dist / max(closing, 1e-3)

    v_speed = min(tgt.speed_mps / config.SPEED_REF, 1.0)
    v_dist = config.DIST_REF / (config.DIST_REF + dist)
    v_closing = min(max(closing, 0.0) / config.SPEED_REF, 1.0)
    raw = (config.W_SPEED * v_speed
           + config.W_DIST * v_dist
           + config.W_CLOSING * v_closing)
    value = max(0.05, min(raw, 1.0))

    return Assessment(
        distance_m=dist,
        closing_mps=closing,
        urgency_s=urgency,
        target_speed_mps=tgt.speed_mps,
        value=value,
    )


# ------------------------------------------------------------------
# 毁伤把握（奖励里的"收益"项）
# ------------------------------------------------------------------

def kill_assurance(weapon_model, rounds):
    """n 发弹的毁伤把握：1-(1-p)^n。

    单发 p 越高、发数越多把握越大，但边际收益递减——
    这正是网络能自己学会"够了就停"的数学基础。
    p 来自 config 的假设效能表（训练用，运行时不需要）。
    """
    p = config.get_single_pk(weapon_model)
    return 1.0 - (1.0 - p) ** rounds


# ------------------------------------------------------------------
# 攻击模式条令（奖励里的小额"引导"项）
# ------------------------------------------------------------------

def doctrine_mode(urgency_s):
    """按紧迫度查条令偏好的攻击模式。

    因果链（与 config 中条令参数对应）：
      很急（近/快，时间窗口被压缩） → 齐射（一口气全出去）
      一般                          → 齐射+连射
      从容（远/慢）                 → 连射（打了看、看了打，省弹）
    """
    if urgency_s < config.URGENCY_TIGHT_S:
        return config.MODE_SALVO
    if urgency_s > config.URGENCY_RELAXED_S:
        return config.MODE_RIPPLE
    return config.MODE_SALVO_RIPPLE


# ------------------------------------------------------------------
# 考官打分（= RL 奖励）
# ------------------------------------------------------------------

def compute_reward(assessment, weapon_model, rounds, mode, illegal=False):
    """一张决策卡的最终得分。

    得分 = 价值 × 毁伤把握  -  弹药成本  +  条令模式加分
         （收益让网络追求把握；成本让网络学会"够了就停"；
           条令加分只引导"齐射/连射"的模式偏好，量级刻意很小）
    """
    if illegal:
        # 双保险：动作屏蔽正常工作时不会走到这里
        return -config.REWARD_ILLEGAL_PENALTY

    gain = config.REWARD_VALUE_GAIN * assessment.value * kill_assurance(weapon_model, rounds)
    cost = config.REWARD_AMMO_COST * rounds
    bonus = config.REWARD_MODE_BONUS if mode == doctrine_mode(assessment.urgency_s) else 0.0
    return gain - cost + bonus
