# -*- coding: utf-8 -*-
"""
攻击事件信封构造（torch-free）—— planner 与库内 Python 服务共用的唯一实现
====================================================================
plan_envelope(scenario, logits_provider) 输出 attack_event_v1 信封：
    {"attack_events": [每张事件卡...]}

logits_provider(obs, mask) -> 序列[float]
    由调用方注入策略核：planner 用 PyTorch 前向，
    库内服务用 onnxruntime 会话。屏蔽与 argmax 在本模块统一做，
    保证"训练侧 / C++ 管线 / Python 服务"三条链路同源。
====================================================================
"""
import numpy as np

import config
import judge
from expander import expand_decision
from obs import build_obs_for, decode_action, legal_mask_for

# 模式编号 -> 输出契约里的 ASCII 模式名（中文名另给 mode_name）
MODE_KEYS = {config.MODE_SALVO: "salvo",
             config.MODE_RIPPLE: "ripple",
             config.MODE_SALVO_RIPPLE: "salvo_ripple"}


def n_actions():
    """动作空间大小 = 弹型上限 × 数量档数 × 模式数"""
    return config.MAX_WEAPON_MODELS * len(config.QUANTITY_TIERS) * 3


def plan_envelope(scenario, logits_provider):
    """逐"目标分配对"独立决策，产出 attack_event_v1 信封（JSON 可序列化）。

    logits_provider(obs, mask) 返回该分配对的原始 logits（屏蔽前，
    长度 = n_actions）。本函数统一做 屏蔽 -> argmax（首见并列取先，
    与 np.argmax 一致）-> 解码 -> 展开 -> 评分。
    """
    events = []
    for asg in scenario.assignments:
        pid, tid = asg.platform_id, asg.target_id
        own = scenario.platforms_motion[pid]
        tgt = scenario.targets[tid]

        assessment = judge.assess_pair(own, tgt)
        obs = build_obs_for(scenario, pid, assessment)
        mask = legal_mask_for(scenario, pid, n_actions())
        logits = np.asarray(logits_provider(obs, mask), dtype=np.float64)

        masked = np.where(mask, logits, -np.inf)
        action = int(np.argmax(masked))
        models = [w.weapon_model
                  for w in scenario.platforms_resource[pid].weapons]
        decision = decode_action(action, models)

        events.append(_event_dict(decision, pid, tid, assessment, action))
    return {"attack_events": events}


def _event_dict(decision, platform_id, target_id, assessment, action):
    """内部事件对象 -> attack_event_v1 事件卡 dict。"""
    event = expand_decision(decision, platform_id, target_id, t_now=0.0)
    event.reward = judge.compute_reward(
        assessment, decision.weapon_model, decision.rounds, decision.mode)
    return {
        "platform_id": event.platform_id,
        "target_id": event.target_id,
        "weapon_model": event.weapon_model,
        "rounds": event.rounds,
        "mode": MODE_KEYS[event.mode],
        "mode_name": config.MODE_NAMES[event.mode],
        "t_start_s": event.t_start_s,
        "t_end_s": event.t_end_s,
        "width_s": event.width_s,
        "channels": event.channels,
        "launch_times_s": event.launch_times_s,
        "action": action,
        "weapon_index": decision.weapon_index,
        "mode_id": decision.mode,
        "expected_pk": event.expected_pk,
        "score": event.reward,
        "assessment": {
            "distance_m": assessment.distance_m,
            "closing_mps": assessment.closing_mps,
            "urgency_s": assessment.urgency_s,
            "target_speed_mps": assessment.target_speed_mps,
            "value": assessment.value,
        },
    }
