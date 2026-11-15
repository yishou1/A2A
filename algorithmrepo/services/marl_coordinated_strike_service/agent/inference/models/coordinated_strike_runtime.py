"""协同打击推理运行时：环境/呼应/规则固定，仅策略网络可替换（PPO / A3C / DQN）。"""

from __future__ import annotations

from typing import Any, Protocol

import numpy as np

from agent.training.coordinated_strike_env import (
    RESPOND_ACCEPT,
    RESPOND_DECLINE,
    ROLE_IDLE,
    ROLE_PRIMARY,
    ROLE_SUPPORT,
    CoordinatedStrikeEnv,
    CoordinatedStrikeState,
)


class StrikePolicy(Protocol):
    def act_detail(self, obs: np.ndarray, *, deterministic: bool = False) -> dict[str, Any]: ...


REWARD_FN_SPEC: dict[str, Any] = {
    "name": "协同打击回合奖励",
    "formula": (
        "r_i = 态势塑形项 + 角色结果项 + 全局协同分摊；"
        "其中塑形含：不可用约束 / 高威胁目标匹配(+0.12)或低价值惩罚(-0.45) / "
        "主打_最慢基准(+0.45)或过快(-0.3) / 助打_偏快(+0.2)或偏慢(-0.15) / idle相关；"
        "结果项含：主打命中高威胁 / 主打呼应成功(+0.35) / 助打齐射成功(+0.65) / "
        "助打_tn超时(-0.55) / idle_跟不上齐射正确放弃(+0.45) 等；"
        "全局协同分摊 = (威胁命中+齐射编组质量-无效support惩罚) / N"
    ),
    "terms_catalog": [
        "不可用约束_idle奖励(+0.7) / 不可用约束_违规惩罚(-0.8)",
        "高威胁目标匹配(+0.12) / 低价值目标惩罚(-0.45)",
        "主打_最慢基准匹配(+0.45) / 主打_过快不匹配(-0.3)",
        "助打_偏快可齐射(+0.2) / 助打_偏慢易超时(-0.15)",
        "主打命中高威胁(0.4+0.3*threat) / 主打呼应成功(+0.35)",
        "助打齐射成功(+0.65) / 助打_tn超时惩罚(-0.55)",
        "idle_跟不上齐射正确放弃(+0.45) / 全局协同分摊(global/N)",
    ],
}


def run_coordinated_strike(
    policy: StrikePolicy,
    situation: CoordinatedStrikeState,
    *,
    algorithm: str,
    deterministic: bool = True,
    call_and_response: bool = True,
    forced_target_actions: list[int] | None = None,
    forced_role_actions: list[int] | None = None,
    policy_tag: str = "shared_policy",
) -> dict[str, Any]:
    """统一协同打击流程：策略输出 (target, role) → 主打仲裁 → 呼应 → 时差规则 → 奖励。"""
    env = CoordinatedStrikeEnv()
    env.reset(situation)
    n = min(len(situation.strike_assets), env.max_strike)
    role_names = ["idle", "primary", "support"]
    target_actions: list[int] = []
    role_actions: list[int] = []
    intents: list[dict[str, Any]] = []
    rl_events: list[dict[str, Any]] = []
    scripted = forced_target_actions is not None and forced_role_actions is not None

    for i in range(n):
        obs = env.build_agent_obs(i)
        detail = policy.act_detail(obs, deterministic=deterministic)
        policy_ta, policy_ra = detail["target_action"], detail["role_action"]
        if scripted:
            ta = int(forced_target_actions[i]) if i < len(forced_target_actions) else 0
            ra = int(forced_role_actions[i]) if i < len(forced_role_actions) else ROLE_IDLE
        else:
            ta, ra = policy_ta, policy_ra
        asset = situation.strike_assets[i]
        if (not asset.available) or asset.remaining_ammo <= 0:
            ta, ra = 0, ROLE_IDLE
        target_actions.append(ta)
        role_actions.append(ra)
        intent = {
            "asset_id": asset.asset_id,
            "target_action": ta,
            "role_action": ra,
            "role_name": role_names[ra] if 0 <= ra < 3 else "idle",
            "policy_target_action": policy_ta,
            "policy_role_action": policy_ra,
            "policy_role_name": detail["role_name"],
            "strike_time": asset.strike_time,
            "available": asset.available,
            "remaining_ammo": asset.remaining_ammo,
            "value": round(float(detail["value"]), 4),
            "log_prob": round(float(detail.get("log_prob_scalar", 0.0)), 4),
            "entropy": round(float(detail.get("entropy", 0.0)), 4),
            "target_probs": [round(p, 4) for p in detail["target_probs"]],
            "role_probs": [round(p, 4) for p in detail["role_probs"]],
            "policy": policy_tag,
            "algorithm": algorithm,
            "action_source": "showcase_script" if scripted else "policy",
        }
        intents.append(intent)
        role_p = detail["role_probs"]
        role_pi = f"idle={role_p[0]:.0%}, primary={role_p[1]:.0%}, support={role_p[2]:.0%}"
        exec_note = ""
        if scripted and (ta != policy_ta or ra != policy_ra):
            exec_note = (
                f"；本演示编排执行 {intent['role_name']}/目标{ta}"
                f"（对照策略倾向 {detail['role_name']}/目标{policy_ta}）"
            )
        suitability = ""
        if not asset.available or asset.remaining_ammo <= 0:
            suitability = "【不适合打击：不可用/无弹】"
        value_label = detail.get("value_label", "V(s)")
        rl_events.append(
            {
                "step": 0,
                "type": "policy_act",
                "layer": "rl",
                "actor": asset.asset_id,
                "text": (
                    f"[{algorithm}] {asset.asset_id} 策略输出：角色 π=[{role_pi}]"
                    f" → 倾向 {detail['role_name']}；目标 action={policy_ta}；"
                    f"{value_label}={detail['value']:.3f}"
                    f"{exec_note}{suitability}"
                ),
                "value": intent["value"],
                "role_probs": intent["role_probs"],
                "target_probs": intent["target_probs"],
            }
        )

    while len(target_actions) < env.n_agents:
        target_actions.append(0)
        role_actions.append(ROLE_IDLE)

    primary_probs = [float((it.get("role_probs") or [0.0, 0.0, 0.0])[1]) for it in intents]

    if not call_and_response:
        rewards, done, info = env.step(target_actions, role_actions)
        plan = info.get("plan")
        reward_rows = info.get("reward_breakdown") or []
        return {
            "algorithm": algorithm,
            "protocol": "implicit",
            "action_source": "showcase_script" if scripted else "policy",
            "layers": ["rl_policy", "timing_rules"],
            "marl_intents": intents,
            "rl_events": rl_events,
            "plan": plan,
            "comm_events": rl_events,
            "call": None,
            "responses": [],
            "rewards": rewards[:n],
            "reward_breakdown": reward_rows,
            "primary_arbitration": info.get("primary_arbitration"),
            "info": {
                "primary_idx": info.get("primary_idx"),
                "joined": info.get("joined"),
                "aborted": info.get("aborted"),
                "invalid_support": info.get("invalid_support"),
            },
            "done": done,
        }

    primary_idx, ta_fixed, ra_fixed, arbitration = env.resolve_primary(
        target_actions, role_actions, primary_probs=primary_probs
    )
    for i, intent in enumerate(intents):
        if i < len(ra_fixed):
            intent["role_action"] = ra_fixed[i]
            intent["role_name"] = role_names[ra_fixed[i]] if 0 <= ra_fixed[i] < 3 else "idle"
            intent["target_action"] = ta_fixed[i]
    if primary_idx is not None:
        pid = situation.strike_assets[primary_idx].asset_id
        score_txt = ", ".join(
            f"{s['asset_id']}={s['total']:.3f}" for s in (arbitration.get("scores") or [])[:5]
        )
        rl_events.append(
            {
                "step": 0,
                "type": "primary_arbitration",
                "layer": "rl",
                "actor": pid,
                "arbitration": arbitration,
                "text": (
                    f"[主打仲裁] 综合打分选定 {pid}｜"
                    f"S=0.35覆盖+0.25威胁+0.20时间+0.10状态+0.10π(primary)"
                    + (f"｜候选分 {score_txt}" if score_txt else "")
                ),
            }
        )

    respond_actions: dict[int, int] = {}
    for i in range(n):
        if primary_idx is not None and i == primary_idx:
            continue
        asset = situation.strike_assets[i]
        if (not asset.available) or asset.remaining_ammo <= 0:
            respond_actions[i] = RESPOND_DECLINE
        elif ra_fixed[i] in (ROLE_PRIMARY, ROLE_SUPPORT):
            respond_actions[i] = RESPOND_ACCEPT
        else:
            respond_actions[i] = RESPOND_DECLINE

    protocol = env.run_call_and_response(
        ta_fixed,
        ra_fixed,
        respond_actions=respond_actions,
        arbitration_report=arbitration,
    )
    plan = protocol.get("plan")
    joined = len(plan["supports"]) if plan else 0
    aborted = len(plan["aborted"]) if plan else 0
    # 奖励与协议同源（修复 20261017）：按仲裁固定动作 + 呼应 plan 计奖。
    # 此前走 env.step(原始动作) 的第二次仲裁（无 π(primary)），plan 与 rewards 口径可能不一致。
    # 接受呼应即承诺主打目标，"助打_目标不一致等"分项在本路径不再触发（训练路径不受影响）。
    rewards, reward_rows = env.compute_rewards_for(
        target_actions=ta_fixed,
        role_actions=ra_fixed,
        primary_idx=protocol.get("primary_idx"),
        plan=plan,
        joined_n=joined,
        invalid_support=aborted,
    )
    reward_fn_event = {
        "step": 6.5,
        "type": "reward_function",
        "layer": "rl",
        "text": (
            f"[奖励函数] {REWARD_FN_SPEC['name']}：{REWARD_FN_SPEC['formula']}；"
            f"分项目录：{' | '.join(REWARD_FN_SPEC['terms_catalog'])}"
        ),
        "formula": REWARD_FN_SPEC["formula"],
        "terms_catalog": REWARD_FN_SPEC["terms_catalog"],
    }
    reward_events: list[dict[str, Any]] = [
        {
            "step": 7,
            "type": "reward",
            "layer": "rl",
            "actor": row["asset_id"],
            "text": f"[{algorithm}] {row['asset_id']} 本回合奖励 r={row['reward']:.3f}",
            "reward": row["reward"],
            "terms": row.get("terms") or [],
        }
        for row in reward_rows
    ]
    policy_events = [e for e in rl_events if e.get("type") not in ("reward", "reward_function")]
    reward_block = [reward_fn_event] + reward_events
    comm = policy_events + list(protocol.get("comm_events") or []) + reward_block
    return {
        "algorithm": algorithm,
        "protocol": "call_and_response",
        "action_source": "showcase_script" if scripted else "policy",
        "layers": ["rl_policy", "call_and_response", "timing_rules"],
        "marl_intents": intents,
        "rl_events": policy_events + reward_block,
        "plan": plan,
        "comm_events": comm,
        "call": protocol.get("call"),
        "responses": protocol.get("responses", []),
        "rewards": rewards[:n],
        "reward_breakdown": reward_rows,
        "reward_function": REWARD_FN_SPEC,
        "primary_arbitration": arbitration,
        "info": {
            "primary_idx": protocol.get("primary_idx"),
            "joined": joined,
            "aborted": aborted,
            "invalid_support": aborted,
        },
        "done": True,
    }
