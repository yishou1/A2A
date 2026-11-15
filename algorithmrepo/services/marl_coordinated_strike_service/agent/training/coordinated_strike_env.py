"""协同打击多智能体环境：MARL 选主打/助打/目标，规则层做时差齐射。

Layer A：各打击单位智能体输出 (target, role)
Layer B：以主打时间 t 为基准，tn>t 放弃，tn<=t 则 delay=t-tn 齐射
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

import numpy as np

MAX_TARGETS = 6
MAX_STRIKE = 10  # 更贴近实战多平台编组规模
TARGET_FEAT_DIM = 6
STRIKE_FEAT_DIM = 6
CONTEXT_FEAT_DIM = 4
# 自身专属特征：强化「我是谁」差异，避免参数共享下各 agent 策略概率几乎相同
SELF_FEAT_DIM = 10

# role_action: 0=idle, 1=primary, 2=support
ROLE_IDLE = 0
ROLE_PRIMARY = 1
ROLE_SUPPORT = 2
N_ROLES = 3

# phase2 应答：0=拒绝呼应，1=接受呼应（再经时差规则）
RESPOND_DECLINE = 0
RESPOND_ACCEPT = 1
N_RESPOND = 2


@dataclass
class StrikeTarget:
    target_id: str
    threat_score: float
    damage_score: float
    confidence: float
    lat: float
    lon: float
    class_name: str = "unknown"
    needs_reattack: bool = False


@dataclass
class StrikeUnit:
    asset_id: str
    asset_type: str
    strike_time: float
    available: bool = True
    remaining_ammo: float = 1.0
    lat: float = 0.0
    lon: float = 0.0


@dataclass
class CoordinatedStrikeState:
    targets: list[StrikeTarget] = field(default_factory=list)
    strike_assets: list[StrikeUnit] = field(default_factory=list)
    jamming_level: float = 0.0
    phase: str = "contact"
    base_lat: float = 30.512
    base_lon: float = 114.381


def apply_timing_sync_rules(
    *,
    primary_id: str,
    primary_time: float,
    target_id: str,
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    """时差协同规则：tn>t 放弃；tn<=t 延迟 t-tn 后在时刻 t 齐射。"""
    t = float(primary_time)
    joined: list[dict[str, Any]] = []
    aborted: list[dict[str, Any]] = []
    for c in candidates:
        aid = str(c["asset_id"])
        tn = float(c["strike_time"])
        marl_intent = str(c.get("marl_intent", "support"))
        if tn > t:
            aborted.append(
                {
                    "asset_id": aid,
                    "role": "support",
                    "strike_time": tn,
                    "decision": "abort",
                    "reason": "tn>t",
                    "marl_intent": marl_intent,
                }
            )
        else:
            delay = t - tn
            joined.append(
                {
                    "asset_id": aid,
                    "role": "support",
                    "strike_time": tn,
                    "delay": round(delay, 4),
                    "fire_at": t,
                    "decision": "join_delayed",
                    "marl_intent": marl_intent,
                }
            )

    timeline = [{"t": 0.0, "event": "decision_made", "assets": [primary_id] + [j["asset_id"] for j in joined]}]
    for j in sorted(joined, key=lambda x: x["strike_time"]):
        timeline.append(
            {
                "t": float(j["strike_time"]),
                "event": "ready_wait",
                "asset_id": j["asset_id"],
                "wait_until": t,
            }
        )
    if joined or primary_id:
        timeline.append(
            {
                "t": t,
                "event": "simultaneous_strike",
                "assets": [primary_id] + [j["asset_id"] for j in joined],
                "target_id": target_id,
            }
        )

    return {
        "target_id": target_id,
        "primary": {
            "asset_id": primary_id,
            "role": "primary",
            "strike_time": t,
            "delay": 0.0,
            "fire_at": t,
            "decision": "lead",
            "marl_intent": "primary",
        },
        "supports": joined,
        "aborted": aborted,
        "timeline": timeline,
        "sync_time": t,
    }


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, a)))


class CoordinatedStrikeEnv:
    """参数共享 MARL 环境：每个打击单位一个智能体。

    动作：
      target_action ∈ {0..max_targets}  （0=不分配）
      role_action   ∈ {idle, primary, support}
    """

    def __init__(self, max_targets: int = MAX_TARGETS, max_strike: int = MAX_STRIKE):
        self.max_targets = max_targets
        self.max_strike = max_strike
        self.n_agents = max_strike
        self.n_target_actions = max_targets + 1
        self.n_role_actions = N_ROLES
        self.state: CoordinatedStrikeState | None = None
        self._last_plan: dict[str, Any] | None = None

    @property
    def obs_dim(self) -> int:
        return (
            self.max_targets * TARGET_FEAT_DIM
            + self.max_strike * STRIKE_FEAT_DIM
            + CONTEXT_FEAT_DIM
            + self.max_strike  # self one-hot
            + SELF_FEAT_DIM
        )

    def reset(self, situation: CoordinatedStrikeState) -> None:
        self.state = situation
        self._last_plan = None

    def build_agent_obs(self, agent_idx: int) -> np.ndarray:
        assert self.state is not None
        feats: list[float] = []
        targets = self.state.targets[: self.max_targets]
        strikes = self.state.strike_assets[: self.max_strike]

        for i in range(self.max_targets):
            if i < len(targets):
                t = targets[i]
                feats.extend(
                    [
                        t.threat_score,
                        t.damage_score,
                        t.confidence,
                        (t.lat - self.state.base_lat) * 100.0,
                        (t.lon - self.state.base_lon) * 100.0,
                        float(t.needs_reattack),
                    ]
                )
            else:
                feats.extend([0.0] * TARGET_FEAT_DIM)

        # 全体打击单位摘要（含队友 tn）——协同观测关键
        max_t = max((a.strike_time for a in strikes), default=1.0) or 1.0
        for i in range(self.max_strike):
            if i < len(strikes):
                a = strikes[i]
                feats.extend(
                    [
                        float(a.available),
                        a.remaining_ammo,
                        min(1.0, a.strike_time / max(max_t, 1e-3)),
                        float(a.asset_type in ("missile", "atgm")),
                        float(a.asset_type in ("artillery", "mlrs")),
                        float(a.asset_type == "mlrs"),
                    ]
                )
            else:
                feats.extend([0.0] * STRIKE_FEAT_DIM)

        phase_enc = {"recon": 0.0, "contact": 0.33, "bda": 0.66, "jammed": 1.0}.get(self.state.phase, 0.5)
        feats.extend(
            [
                self.state.jamming_level,
                phase_enc,
                len(targets) / max(self.max_targets, 1),
                len(strikes) / max(self.max_strike, 1),
            ]
        )

        self_oh = [0.0] * self.max_strike
        if 0 <= agent_idx < self.max_strike:
            self_oh[agent_idx] = 1.0
        feats.extend(self_oh)

        # ---- 自身专属特征（拉开不同平台策略差异的关键）----
        if 0 <= agent_idx < len(strikes):
            me = strikes[agent_idx]
            avail_peers = [a for a in strikes if a.available and a.remaining_ammo > 0]
            peer_tns = sorted(a.strike_time for a in avail_peers) or [me.strike_time]
            # 自身 tn 在可用单位中的分位：0=最快，1=最慢
            slower = sum(1 for tn in peer_tns if tn < me.strike_time)
            tn_rank = slower / max(len(peer_tns) - 1, 1) if len(peer_tns) > 1 else 0.5
            median_tn = peer_tns[len(peer_tns) // 2]
            # 距最高威胁目标
            if targets:
                best = max(targets, key=lambda t: t.threat_score)
                dist = _haversine_km(me.lat, me.lon, best.lat, best.lon)
                best_threat = best.threat_score
            else:
                dist, best_threat = 0.0, 0.0
            unfit = float((not me.available) or me.remaining_ammo <= 0)
            feats.extend(
                [
                    float(me.available),
                    me.remaining_ammo,
                    min(1.0, me.strike_time / max(max_t, 1e-3)),
                    min(1.0, me.strike_time / 30.0),
                    tn_rank,
                    float(me.strike_time <= median_tn + 1e-6),  # 偏快 → 更宜助打齐射
                    float(me.strike_time >= max(peer_tns) - 1e-6),  # 最慢 → 更宜主打基准
                    min(1.0, dist / 25.0),  # 距高威胁目标（远近层次）
                    best_threat,
                    unfit,
                ]
            )
        else:
            feats.extend([0.0] * SELF_FEAT_DIM)

        return np.array(feats, dtype=np.float32)

    def step(
        self,
        target_actions: list[int],
        role_actions: list[int],
    ) -> tuple[list[float], bool, dict[str, Any]]:
        assert self.state is not None
        targets = self.state.targets[: self.max_targets]
        strikes = self.state.strike_assets[: self.max_strike]
        n = len(strikes)

        primary_idx, target_actions, role_actions, arbitration = self.resolve_primary(
            target_actions, role_actions
        )

        plan: dict[str, Any] | None = None
        invalid_support = 0
        joined_n = 0
        aborted_n = 0

        if primary_idx is not None:
            p_ta = target_actions[primary_idx]
            if 1 <= p_ta <= len(targets):
                target = targets[p_ta - 1]
                primary = strikes[primary_idx]
                t = float(primary.strike_time)
                candidates: list[dict[str, Any]] = []
                for i, (ta, ra) in enumerate(zip(target_actions, role_actions)):
                    if i == primary_idx:
                        continue
                    if ra != ROLE_SUPPORT:
                        continue
                    if ta != p_ta:
                        # 助打必须同目标，否则视为无效意图
                        invalid_support += 1
                        continue
                    candidates.append(
                        {
                            "asset_id": strikes[i].asset_id,
                            "strike_time": strikes[i].strike_time,
                            "marl_intent": "support",
                        }
                    )
                plan = apply_timing_sync_rules(
                    primary_id=primary.asset_id,
                    primary_time=t,
                    target_id=target.target_id,
                    candidates=candidates,
                )
                joined_n = len(plan["supports"])
                aborted_n = len(plan["aborted"])
                invalid_support += aborted_n  # 报了 support 但超时被踢，也算协同质量问题

        self._last_plan = plan

        rewards, reward_breakdown = self._compute_rewards(
            strikes=strikes,
            targets=targets,
            n=n,
            target_actions=target_actions,
            role_actions=role_actions,
            primary_idx=primary_idx,
            plan=plan,
            joined_n=joined_n,
            invalid_support=invalid_support,
        )

        info = {
            "plan": plan,
            "target_actions": target_actions,
            "role_actions": role_actions,
            "primary_idx": primary_idx,
            "joined": joined_n,
            "aborted": aborted_n,
            "invalid_support": invalid_support,
            "reward_breakdown": reward_breakdown,
            "primary_arbitration": arbitration,
            "algorithm": "MARL-PPO-Coordinated-Strike",
        }
        return rewards, True, info

    def _compute_rewards(
        self,
        *,
        strikes: list[StrikeUnit],
        targets: list[StrikeTarget],
        n: int,
        target_actions: list[int],
        role_actions: list[int],
        primary_idx: int | None,
        plan: dict[str, Any] | None,
        joined_n: int,
        invalid_support: int,
    ) -> tuple[list[float], list[dict[str, Any]]]:
        """计算奖励并给出可展示的分项公式。"""
        terms: list[list[dict[str, float | str]]] = [[] for _ in range(n)]

        def add(i: int, name: str, value: float) -> None:
            if abs(value) < 1e-12:
                return
            terms[i].append({"name": name, "value": round(float(value), 4)})

        avail = [a for a in strikes if a.available and a.remaining_ammo > 0]
        avail_tns = sorted(a.strike_time for a in avail)
        slowest_tn = max(avail_tns) if avail_tns else 0.0
        median_tn = avail_tns[len(avail_tns) // 2] if avail_tns else 0.0

        for i, (ta, ra) in enumerate(zip(target_actions, role_actions)):
            asset = strikes[i]
            unfit = (not asset.available) or asset.remaining_ammo <= 0
            if unfit:
                add(i, "不可用约束_idle奖励" if ra == ROLE_IDLE else "不可用约束_违规惩罚", 0.7 if ra == ROLE_IDLE else -0.8)
                continue
            if ta > 0 and ta <= len(targets):
                tgt = targets[ta - 1]
                if tgt.threat_score < 0.35 or not tgt.needs_reattack:
                    add(i, "低价值目标惩罚", -0.45)
                else:
                    add(i, "高威胁目标匹配", 0.12)
            elif ta == 0 and ra != ROLE_IDLE:
                add(i, "无目标却主动打击惩罚", -0.25)
            if ra == ROLE_PRIMARY:
                if asset.strike_time >= slowest_tn - 1e-6:
                    add(i, "主打_最慢基准匹配", 0.45)
                elif asset.strike_time <= median_tn:
                    add(i, "主打_过快不匹配", -0.3)
            elif ra == ROLE_SUPPORT:
                if asset.strike_time <= median_tn:
                    add(i, "助打_偏快可齐射", 0.2)
                else:
                    add(i, "助打_偏慢易超时", -0.15)
            elif ra == ROLE_IDLE and asset.strike_time > median_tn + 2.0:
                add(i, "idle_明显偏慢可接受", 0.15)

        global_r = 0.0
        if primary_idx is None:
            global_r -= 0.6
            for i in range(n):
                if strikes[i].available and strikes[i].remaining_ammo > 0:
                    add(i, "无人主打_有能力惩罚", -0.15)
        else:
            p_ta = target_actions[primary_idx]
            tgt = targets[p_ta - 1] if 1 <= p_ta <= len(targets) else None
            if tgt is not None:
                g = 0.5 + 0.4 * tgt.threat_score
                global_r += g
                add(primary_idx, "主打命中高威胁", 0.4 + 0.3 * tgt.threat_score)
            if joined_n >= 1:
                global_r += 0.8 + 0.15 * joined_n
                add(primary_idx, "主打呼应成功", 0.35)
            else:
                global_r -= 0.25
                add(primary_idx, "主打无人助打", -0.1)
            global_r -= 0.2 * invalid_support

            for i, (ta, ra) in enumerate(zip(target_actions, role_actions)):
                if i == primary_idx:
                    continue
                asset = strikes[i]
                if ra == ROLE_IDLE:
                    if plan and asset.strike_time > plan["sync_time"]:
                        add(i, "idle_跟不上齐射正确放弃", 0.45)
                    elif plan and joined_n == 0 and asset.strike_time <= plan["sync_time"]:
                        add(i, "idle_本可助打却空闲", -0.25)
                    else:
                        add(i, "idle_基线", 0.05)
                elif ra == ROLE_SUPPORT:
                    if plan is None:
                        add(i, "助打_无方案惩罚", -0.2)
                        continue
                    if asset.asset_id in {s["asset_id"] for s in plan["supports"]}:
                        add(i, "助打齐射成功", 0.65)
                    elif asset.asset_id in {s["asset_id"] for s in plan["aborted"]}:
                        add(i, "助打_tn超时惩罚", -0.55)
                    else:
                        add(i, "助打_目标不一致等", -0.25)

        share = global_r / max(n, 1)
        for i in range(n):
            add(i, "全局协同分摊", share)

        rewards: list[float] = []
        breakdown: list[dict[str, Any]] = []
        for i in range(n):
            total = sum(float(t["value"]) for t in terms[i])
            rewards.append(total)
            formula = "+".join(f"{t['name']}({t['value']:+.3f})" for t in terms[i]) or "0"
            breakdown.append(
                {
                    "asset_id": strikes[i].asset_id,
                    "reward": round(total, 4),
                    "terms": terms[i],
                    "formula": formula,
                }
            )
        return rewards, breakdown

    def compute_rewards_for(
        self,
        *,
        target_actions: list[int],
        role_actions: list[int],
        primary_idx: int | None,
        plan: dict[str, Any] | None,
        joined_n: int,
        invalid_support: int,
    ) -> tuple[list[float], list[dict[str, Any]]]:
        """按给定的协同结果（仲裁结论 + 齐射方案）计算奖励。

        供呼应协议路径使用：奖励口径与协议下发的 plan 同源；
        训练与 implicit 路径仍走 step() 内部的原始动作口径，行为不变。
        """
        assert self.state is not None
        strikes = self.state.strike_assets[: self.max_strike]
        targets = self.state.targets[: self.max_targets]
        return self._compute_rewards(
            strikes=strikes,
            targets=targets,
            n=len(strikes),
            target_actions=target_actions,
            role_actions=role_actions,
            primary_idx=primary_idx,
            plan=plan,
            joined_n=joined_n,
            invalid_support=invalid_support,
        )

    def resolve_primary(
        self,
        target_actions: list[int],
        role_actions: list[int],
        primary_probs: list[float] | None = None,
    ) -> tuple[int | None, list[int], list[int], dict[str, Any]]:
        """综合打分裁定唯一主打。

        S = 0.35*齐射覆盖 + 0.25*威胁匹配 + 0.20*时间适中 + 0.10*平台状态 + 0.10*π(primary)
        """
        assert self.state is not None
        strikes = self.state.strike_assets[: self.max_strike]
        targets = self.state.targets[: self.max_targets]
        n = len(strikes)
        target_actions = list(target_actions[:n]) + [0] * max(0, n - len(target_actions))
        role_actions = list(role_actions[:n]) + [ROLE_IDLE] * max(0, n - len(role_actions))
        primary_probs = list(primary_probs or [])
        while len(primary_probs) < n:
            primary_probs.append(0.0)

        weights = {
            "coverage": 0.35,
            "threat": 0.25,
            "timing": 0.20,
            "status": 0.10,
            "pi_primary": 0.10,
        }
        report: dict[str, Any] = {
            "rule": (
                "主打综合打分：S=0.35·齐射覆盖+0.25·威胁匹配+0.20·时间适中"
                "+0.10·平台状态+0.10·π(primary)；候选=可用且申报primary并选定有效目标"
            ),
            "weights": weights,
            "winner": None,
            "scores": [],
        }

        primary_candidates: list[int] = []
        for i, (ta, ra) in enumerate(zip(target_actions, role_actions)):
            asset = strikes[i]
            if not asset.available or asset.remaining_ammo <= 0:
                role_actions[i] = ROLE_IDLE
                target_actions[i] = 0
                continue
            if ra == ROLE_PRIMARY and ta <= 0:
                role_actions[i] = ROLE_IDLE
            if ra == ROLE_PRIMARY and ta > 0:
                primary_candidates.append(i)

        avail = [a for a in strikes if a.available and a.remaining_ammo > 0]
        avail_tns = sorted(a.strike_time for a in avail)
        median_tn = avail_tns[len(avail_tns) // 2] if avail_tns else 0.0
        min_tn = avail_tns[0] if avail_tns else 0.0
        max_tn = avail_tns[-1] if avail_tns else 1.0
        spread = max(max_tn - min_tn, 1e-3)
        ideal_tn = median_tn + 0.25 * max(0.0, max_tn - median_tn)

        def _score(i: int) -> dict[str, Any]:
            asset = strikes[i]
            ta = target_actions[i]
            tgt = targets[ta - 1] if 1 <= ta <= len(targets) else None
            # 齐射覆盖：以本机 tn 为 t，其他可用单位有多少 tn<=t
            peers = [a for j, a in enumerate(strikes) if j != i and a.available and a.remaining_ammo > 0]
            cover = (
                sum(1 for a in peers if a.strike_time <= asset.strike_time + 1e-9) / max(len(peers), 1)
                if peers
                else 0.0
            )
            threat = 0.0
            if tgt is not None:
                threat = float(tgt.threat_score) * (1.15 if tgt.needs_reattack else 0.6)
                threat = min(1.0, threat)
            timing = 1.0 - min(1.0, abs(asset.strike_time - ideal_tn) / spread)
            status = float(asset.available) * min(1.0, max(0.0, asset.remaining_ammo))
            pi_p = float(primary_probs[i])
            total = (
                weights["coverage"] * cover
                + weights["threat"] * threat
                + weights["timing"] * timing
                + weights["status"] * status
                + weights["pi_primary"] * pi_p
            )
            return {
                "asset_id": asset.asset_id,
                "strike_time": asset.strike_time,
                "target_id": tgt.target_id if tgt else None,
                "coverage": round(cover, 4),
                "threat": round(threat, 4),
                "timing": round(timing, 4),
                "status": round(status, 4),
                "pi_primary": round(pi_p, 4),
                "total": round(total, 4),
                "selected": False,
            }

        primary_idx: int | None = None
        scored = [_score(i) for i in primary_candidates]
        if primary_candidates:
            primary_idx = max(primary_candidates, key=lambda i: (_score(i)["total"], strikes[i].strike_time))
            for row in scored:
                if primary_idx is not None and row["asset_id"] == strikes[primary_idx].asset_id:
                    row["selected"] = True
            for i in primary_candidates:
                if i != primary_idx:
                    role_actions[i] = ROLE_SUPPORT
            report["winner"] = strikes[primary_idx].asset_id
            report["ideal_tn"] = round(ideal_tn, 3)
            report["median_tn"] = round(median_tn, 3)

        report["scores"] = sorted(scored, key=lambda r: r["total"], reverse=True)
        return primary_idx, target_actions, role_actions, report

    def run_call_and_response(
        self,
        target_actions: list[int],
        role_actions: list[int],
        respond_actions: dict[int, int] | None = None,
        primary_probs: list[float] | None = None,
        arbitration_report: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """两阶段沟通协议：主打锁定目标并发呼应 → 兄弟接收 → 应答 → 时差规则齐射。

        respond_actions: agent_idx -> RESPOND_ACCEPT/DECLINE；缺省时凡非主打均视为收到后进入规则评估
        （等价于自动 accept，再由 tn>t 过滤）。
        """
        assert self.state is not None
        strikes = self.state.strike_assets[: self.max_strike]
        targets = self.state.targets[: self.max_targets]
        n = len(strikes)
        if arbitration_report is not None:
            target_actions = list(target_actions[:n]) + [0] * max(0, n - len(target_actions))
            role_actions = list(role_actions[:n]) + [ROLE_IDLE] * max(0, n - len(role_actions))
            arbitration = arbitration_report
            primary_idx = next((i for i, r in enumerate(role_actions) if r == ROLE_PRIMARY), None)
        else:
            primary_idx, target_actions, role_actions, arbitration = self.resolve_primary(
                target_actions, role_actions, primary_probs=primary_probs
            )

        comm_events: list[dict[str, Any]] = []
        for i, asset in enumerate(strikes):
            comm_events.append(
                {
                    "step": 0,
                    "type": "observe",
                    "actor": asset.asset_id,
                    "text": f"{asset.asset_id} 观测态势（tn={asset.strike_time}s）",
                }
            )

        if primary_idx is None:
            comm_events.append(
                {
                    "step": 1,
                    "type": "no_primary",
                    "text": "无人申报主打，协同呼叫未发出",
                }
            )
            return {
                "plan": None,
                "comm_events": comm_events,
                "call": None,
                "responses": [],
                "primary_idx": None,
                "target_actions": target_actions,
                "role_actions": role_actions,
                "primary_arbitration": arbitration,
            }

        p_ta = target_actions[primary_idx]
        if not (1 <= p_ta <= len(targets)):
            comm_events.append({"step": 1, "type": "no_primary", "text": "主打未选定有效目标"})
            return {
                "plan": None,
                "comm_events": comm_events,
                "call": None,
                "responses": [],
                "primary_idx": primary_idx,
                "target_actions": target_actions,
                "role_actions": role_actions,
                "primary_arbitration": arbitration,
            }

        primary = strikes[primary_idx]
        target = targets[p_ta - 1]
        t = float(primary.strike_time)
        receivers = [a.asset_id for j, a in enumerate(strikes) if j != primary_idx]
        # 协同呼应「广播报文」——主打 → 全体兄弟实际传递的字段
        call_params = {
            "msg_type": "COORD_CALL",
            "from": primary.asset_id,
            "to": receivers,
            "target_id": target.target_id,
            "target_threat": round(float(target.threat_score), 4),
            "target_lat": round(float(target.lat), 5),
            "target_lon": round(float(target.lon), 5),
            "needs_reattack": bool(target.needs_reattack),
            "sync_time": t,
            "primary_tn": t,
            "class_name": target.class_name,
        }
        call = {
            **call_params,
            "params": call_params,
            "message": (
                f"主打 {primary.asset_id} → 广播 COORD_CALL｜"
                f"target_id={target.target_id}｜threat={target.threat_score:.2f}｜"
                f"sync_time/t={t}s｜primary_tn={t}s｜"
                f"to={receivers}"
            ),
        }
        comm_events.append(
            {
                "step": 1,
                "type": "primary_lock",
                "actor": primary.asset_id,
                "target_id": target.target_id,
                "sync_time": t,
                "params": {
                    "primary_id": primary.asset_id,
                    "target_id": target.target_id,
                    "sync_time": t,
                    "primary_tn": t,
                },
                "text": (
                    f"{primary.asset_id} 锁定威胁目标 {target.target_id}，"
                    f"自身打击时间 t={t}s，准备发起呼应"
                ),
            }
        )
        comm_events.append(
            {
                "step": 2,
                "type": "call_broadcast",
                "actor": primary.asset_id,
                "call": call,
                "params": call_params,
                "text": call["message"],
            }
        )

        if respond_actions is None:
            # 缺省由角色意图推导：idle / 不可用 → 拒绝；support/primary 落选 → 接受后再过时差规则
            respond_actions = {}
            for i, asset in enumerate(strikes):
                if i == primary_idx:
                    continue
                if (not asset.available) or asset.remaining_ammo <= 0:
                    respond_actions[i] = RESPOND_DECLINE
                elif role_actions[i] == ROLE_IDLE:
                    respond_actions[i] = RESPOND_DECLINE
                else:
                    respond_actions[i] = RESPOND_ACCEPT
        responses: list[dict[str, Any]] = []
        candidates: list[dict[str, Any]] = []

        for i, asset in enumerate(strikes):
            if i == primary_idx:
                continue
            unfit = (not asset.available) or asset.remaining_ammo <= 0
            # 兄弟侧「收到」的内容 = 主打广播报文关键字段 + 本机对照 tn
            recv_params = {
                "msg_type": "COORD_CALL_RECV",
                "from": primary.asset_id,
                "to": asset.asset_id,
                "target_id": target.target_id,
                "target_threat": round(float(target.threat_score), 4),
                "sync_time": t,
                "primary_tn": t,
                "local_tn": float(asset.strike_time),
                "available": bool(asset.available),
                "remaining_ammo": float(asset.remaining_ammo),
            }
            comm_events.append(
                {
                    "step": 3,
                    "type": "call_received",
                    "actor": asset.asset_id,
                    "from": primary.asset_id,
                    "params": recv_params,
                    "text": (
                        f"{asset.asset_id} 收到 COORD_CALL｜"
                        f"from={primary.asset_id}｜target_id={target.target_id}｜"
                        f"sync_time/t={t}s｜本机 tn={asset.strike_time}s"
                        + ("【本机不可用/无弹】" if unfit else "")
                    ),
                }
            )
            resp = int(respond_actions.get(i, RESPOND_ACCEPT))
            if unfit or resp == RESPOND_DECLINE:
                reason = "不可用/无弹，不适合打击" if unfit else "策略选择不参加"
                resp_params = {
                    "msg_type": "COORD_RESPOND",
                    "from": asset.asset_id,
                    "to": primary.asset_id,
                    "response": "decline",
                    "local_tn": float(asset.strike_time),
                    "ref_target_id": target.target_id,
                    "ref_sync_time": t,
                    "reason": reason,
                }
                responses.append(
                    {
                        "asset_id": asset.asset_id,
                        "response": "decline",
                        "strike_time": asset.strike_time,
                        "params": resp_params,
                        "text": (
                            f"{asset.asset_id} → {primary.asset_id} 回传 COORD_RESPOND｜"
                            f"response=decline｜tn={asset.strike_time}s｜reason={reason}"
                        ),
                    }
                )
                comm_events.append(
                    {
                        "step": 4,
                        "type": "respond_decline",
                        "actor": asset.asset_id,
                        "params": resp_params,
                        "text": (
                            f"{asset.asset_id} → {primary.asset_id} 应答拒绝｜"
                            f"response=decline｜tn={asset.strike_time}s｜"
                            f"ref_target={target.target_id}｜ref_t={t}s｜reason={reason}"
                        ),
                    }
                )
                continue

            resp_params = {
                "msg_type": "COORD_RESPOND",
                "from": asset.asset_id,
                "to": primary.asset_id,
                "response": "accept",
                "local_tn": float(asset.strike_time),
                "ref_target_id": target.target_id,
                "ref_sync_time": t,
                "reason": "愿意协同，进入时差规则",
            }
            responses.append(
                {
                    "asset_id": asset.asset_id,
                    "response": "accept",
                    "strike_time": asset.strike_time,
                    "params": resp_params,
                    "text": (
                        f"{asset.asset_id} → {primary.asset_id} 回传 COORD_RESPOND｜"
                        f"response=accept｜tn={asset.strike_time}s｜ref_t={t}s"
                    ),
                }
            )
            comm_events.append(
                {
                    "step": 4,
                    "type": "respond_accept",
                    "actor": asset.asset_id,
                    "params": resp_params,
                    "text": (
                        f"{asset.asset_id} → {primary.asset_id} 应答接受｜"
                        f"response=accept｜tn={asset.strike_time}s｜"
                        f"ref_target={target.target_id}｜ref_t={t}s"
                    ),
                }
            )
            candidates.append(
                {
                    "asset_id": asset.asset_id,
                    "strike_time": asset.strike_time,
                    "marl_intent": "support",
                }
            )

        plan = apply_timing_sync_rules(
            primary_id=primary.asset_id,
            primary_time=t,
            target_id=target.target_id,
            candidates=candidates,
        )

        for s in plan["supports"]:
            join_params = {
                "msg_type": "TIMING_JOIN",
                "asset_id": s["asset_id"],
                "local_tn": s["strike_time"],
                "sync_time": t,
                "delay": s["delay"],
                "fire_at": s["fire_at"],
                "decision": "join_delayed",
            }
            comm_events.append(
                {
                    "step": 5,
                    "type": "rule_join",
                    "actor": s["asset_id"],
                    "delay": s["delay"],
                    "fire_at": s["fire_at"],
                    "params": join_params,
                    "text": (
                        f"时差规则通过｜asset={s['asset_id']}｜tn={s['strike_time']}≤t={t}｜"
                        f"delay={s['delay']}s｜fire_at={s['fire_at']}s"
                    ),
                }
            )
        for a in plan["aborted"]:
            abort_params = {
                "msg_type": "TIMING_ABORT",
                "asset_id": a["asset_id"],
                "local_tn": a["strike_time"],
                "sync_time": t,
                "reason": a["reason"],
                "decision": "abort",
            }
            comm_events.append(
                {
                    "step": 5,
                    "type": "rule_abort",
                    "actor": a["asset_id"],
                    "reason": a["reason"],
                    "params": abort_params,
                    "text": (
                        f"时差规则否决｜asset={a['asset_id']}｜tn={a['strike_time']}>t={t}｜"
                        f"reason={a['reason']}｜放弃协同"
                    ),
                }
            )
        fire_actors = [primary.asset_id] + [s["asset_id"] for s in plan["supports"]]
        fire_params = {
            "msg_type": "SIMUL_STRIKE",
            "actors": fire_actors,
            "target_id": target.target_id,
            "fire_at": t,
            "primary_id": primary.asset_id,
        }
        comm_events.append(
            {
                "step": 6,
                "type": "simultaneous_strike",
                "actors": fire_actors,
                "target_id": target.target_id,
                "fire_at": t,
                "params": fire_params,
                "text": (
                    f"协同齐射｜actors={fire_actors}｜target_id={target.target_id}｜fire_at={t}s"
                ),
            }
        )

        self._last_plan = plan
        return {
            "plan": plan,
            "comm_events": comm_events,
            "call": call,
            "responses": responses,
            "primary_idx": primary_idx,
            "target_actions": target_actions,
            "role_actions": role_actions,
            "primary_arbitration": arbitration,
        }


def random_coordinated_situation(
    rng: random.Random | None = None,
    *,
    phase: str | None = None,
    n_targets: int | None = None,
    n_assets: int | None = None,
    mix_unsuitable: bool = True,
) -> CoordinatedStrikeState:
    """生成随机协同打击态势。

    默认混入：低价值/已毁伤目标、不可用/无弹单位、快慢 tn 差（便于学齐射与 tn>t 放弃）。
    """
    rng = rng or random.Random()
    phase = phase or rng.choice(["recon", "contact", "bda", "jammed"])
    n_targets = n_targets if n_targets is not None else rng.randint(1, 4)
    n_assets = n_assets if n_assets is not None else rng.randint(3, MAX_STRIKE)
    base_lat = 30.512 + rng.uniform(-0.05, 0.05)
    base_lon = 114.381 + rng.uniform(-0.05, 0.05)

    classes = ["tank", "vehicle", "artillery", "person", "ship", "building"]
    targets: list[StrikeTarget] = []
    for i in range(n_targets):
        # 约 35% 生成「不适合再打」的低威胁/高毁伤目标
        if mix_unsuitable and rng.random() < 0.35:
            damage = rng.uniform(0.65, 0.95)
            threat = rng.uniform(0.05, 0.35)
            needs = False
        else:
            damage = rng.uniform(0.0, 0.55)
            threat = rng.uniform(0.45, 1.0)
            needs = damage < 0.55 and threat > 0.4
        targets.append(
            StrikeTarget(
                target_id=f"T-{i+1:04d}",
                threat_score=round(threat, 3),
                damage_score=round(damage, 3),
                confidence=round(rng.uniform(0.5, 0.98), 3),
                lat=base_lat + rng.uniform(-0.03, 0.03),
                lon=base_lon + rng.uniform(-0.03, 0.03),
                class_name=rng.choice(classes),
                needs_reattack=needs,
            )
        )
    # 至少保证有一个高威胁可打目标（训练仍有正样本）
    if mix_unsuitable and targets and all(t.threat_score < 0.4 for t in targets):
        targets[0].threat_score = round(rng.uniform(0.7, 0.95), 3)
        targets[0].damage_score = round(rng.uniform(0.0, 0.35), 3)
        targets[0].needs_reattack = True

    types = ["missile", "artillery", "mlrs", "atgm"]
    # 故意制造快慢差：部分短、部分明显更长，便于出现 tn>t 放弃
    times = [rng.uniform(4.0, 12.0) for _ in range(n_assets)]
    if n_assets >= 3:
        slow_n = max(1, n_assets // 3)
        for j in range(slow_n):
            times[-(j + 1)] = rng.uniform(14.0, 22.0)
    times = sorted(times)

    assets: list[StrikeUnit] = []
    for i in range(n_assets):
        available = True
        ammo = round(rng.uniform(0.5, 1.0), 3)
        if mix_unsuitable and rng.random() < 0.18:
            # 不适合打击：不可用或弹药耗尽
            if rng.random() < 0.5:
                available = False
            else:
                ammo = 0.0
        assets.append(
            StrikeUnit(
                asset_id=f"A-{i+1}",
                asset_type=rng.choice(types),
                strike_time=round(float(times[i]), 2),
                available=available,
                remaining_ammo=ammo,
                lat=base_lat + rng.uniform(-0.04, 0.04),
                lon=base_lon + rng.uniform(-0.04, 0.04),
            )
        )

    return CoordinatedStrikeState(
        targets=targets,
        strike_assets=assets,
        jamming_level=round(rng.uniform(0.0, 0.6), 3),
        phase=phase,
        base_lat=base_lat,
        base_lon=base_lon,
    )


def situation_to_dict(state: CoordinatedStrikeState) -> dict[str, Any]:
    return {
        "phase": state.phase,
        "jamming_level": state.jamming_level,
        "base_lat": state.base_lat,
        "base_lon": state.base_lon,
        "targets": [asdict(t) for t in state.targets],
        "strike_assets": [asdict(a) for a in state.strike_assets],
    }


def _filter_dataclass_fields(cls: type, raw: dict[str, Any]) -> dict[str, Any]:
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in raw.items() if k in names}


def situation_from_dict(data: dict[str, Any]) -> CoordinatedStrikeState:
    targets = [StrikeTarget(**_filter_dataclass_fields(StrikeTarget, t)) for t in data.get("targets") or []]
    assets = [StrikeUnit(**_filter_dataclass_fields(StrikeUnit, a)) for a in data.get("strike_assets") or []]
    return CoordinatedStrikeState(
        targets=targets,
        strike_assets=assets,
        jamming_level=float(data.get("jamming_level", 0.0)),
        phase=str(data.get("phase", "contact")),
        base_lat=float(data.get("base_lat", 30.512)),
        base_lon=float(data.get("base_lon", 114.381)),
    )


def _place_asset_by_toa(
    *,
    target_lat: float,
    target_lon: float,
    strike_time: float,
    bearing_deg: float,
    km_per_second: float = 0.85,
) -> tuple[float, float]:
    """按打击时间层次布站：tn 越大 → 距威胁目标越远（近似匀速到达）。"""
    dist_km = max(0.5, float(strike_time) * km_per_second)
    br = math.radians(bearing_deg)
    dlat = (dist_km / 111.0) * math.cos(br)
    dlon = (dist_km / (111.0 * max(0.2, math.cos(math.radians(target_lat))))) * math.sin(br)
    return round(target_lat - dlat, 5), round(target_lon - dlon, 5)


def build_showcase_situation() -> CoordinatedStrikeState:
    """方案演示态势（8 平台，上限仍为 10）：高威胁/低价值目标、齐射、tn>t 放弃、不可用。

    平台相对威胁目标 T-0003 的距离按 strike_time 分层：时间越长越远。
    """
    tgt_lat, tgt_lon = 30.52, 114.39
    # (id, type, tn, available, ammo, bearing°)
    specs = [
        ("A-1", "missile", 7.0, True, 1.0, 200.0),  # 近距齐射
        ("A-2", "missile", 10.0, True, 1.0, 225.0),  # 主打
        ("A-3", "artillery", 14.0, True, 0.9, 250.0),  # 较远 → 放弃
        ("A-4", "mlrs", 18.0, True, 1.0, 270.0),  # 最远 → 放弃
        ("A-5", "atgm", 9.0, False, 0.0, 180.0),  # 不可用
        ("A-6", "missile", 8.0, True, 1.0, 160.0),  # 近距齐射
        ("A-7", "atgm", 9.5, True, 0.3, 140.0),  # 主动不参加
        ("A-8", "missile", 9.0, True, 1.0, 120.0),  # 近距齐射
    ]
    assets = []
    for aid, atype, tn, avail, ammo, bearing in specs:
        lat, lon = _place_asset_by_toa(
            target_lat=tgt_lat, target_lon=tgt_lon, strike_time=tn, bearing_deg=bearing
        )
        assets.append(
            {
                "asset_id": aid,
                "asset_type": atype,
                "strike_time": tn,
                "available": avail,
                "remaining_ammo": ammo,
                "lat": lat,
                "lon": lon,
            }
        )
    return situation_from_dict(
        {
            "phase": "contact",
            "jamming_level": 0.25,
            "base_lat": 30.512,
            "base_lon": 114.381,
            "targets": [
                {
                    "target_id": "T-0003",
                    "threat_score": 0.91,
                    "damage_score": 0.12,
                    "confidence": 0.94,
                    "lat": tgt_lat,
                    "lon": tgt_lon,
                    "class_name": "tank",
                    "needs_reattack": True,
                },
                {
                    "target_id": "T-0007",
                    "threat_score": 0.22,
                    "damage_score": 0.78,
                    "confidence": 0.88,
                    "lat": 30.515,
                    "lon": 114.385,
                    "class_name": "vehicle",
                    "needs_reattack": False,
                },
            ],
            "strike_assets": assets,
        }
    )


def showcase_scripted_actions(n_agents: int = 10) -> tuple[list[int], list[int]]:
    """方案编排（演示 8 平台）：主打 A-2(t=10)；A-1/A-6/A-8 齐射；
    A-3/A-4 接受后因 tn>t 放弃；A-5 不可用 idle；A-7 主动不参加。

    目标索引：1=T-0003（高威胁），2=T-0007（低价值，故意不选）。
    """
    # A-1 .. A-8（其余槽位 idle 填充到 n_agents）
    target_actions = [1, 1, 1, 1, 0, 1, 0, 1]
    role_actions = [
        ROLE_SUPPORT,  # A-1 join
        ROLE_PRIMARY,  # A-2 primary
        ROLE_SUPPORT,  # A-3 abort
        ROLE_SUPPORT,  # A-4 abort
        ROLE_IDLE,  # A-5 unavailable
        ROLE_SUPPORT,  # A-6 join
        ROLE_IDLE,  # A-7 decline
        ROLE_SUPPORT,  # A-8 join
    ]
    while len(target_actions) < n_agents:
        target_actions.append(0)
        role_actions.append(ROLE_IDLE)
    return target_actions[:n_agents], role_actions[:n_agents]


def write_situation_json(state: CoordinatedStrikeState, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(situation_to_dict(state), ensure_ascii=False, indent=2), encoding="utf-8")
