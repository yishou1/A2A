"""协同打击精简 I/O 适配：前端少数字段 ↔ 内部全量态势/结果。

- 不影响现有 demo / coordinate() 全量链路
- 精简入参经 expand_slim_situation 补全默认值后，仍走 situation_from_dict
- 精简出参经 compact_result 从 coordinate() 全量结果抽取关键字段
"""

from __future__ import annotations

from typing import Any


# ---------------------------------------------------------------------------
# 精简输入：前端态势感知最少必填 + 可选关键字段
# ---------------------------------------------------------------------------
# targets[] 必填: target_id, threat_score, lat, lon
# targets[] 建议: damage_score, needs_reattack
# strike_assets[] 必填: asset_id, strike_time
# strike_assets[] 建议: available, remaining_ammo, lat, lon


def _infer_needs_reattack(threat: float, damage: float, explicit: Any) -> bool:
    if explicit is not None:
        return bool(explicit)
    return float(threat) >= 0.4 and float(damage) < 0.55


def expand_slim_target(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    threat = float(raw.get("threat_score", 0.5))
    damage = float(raw.get("damage_score", 0.2))
    return {
        "target_id": str(raw.get("target_id") or f"T-{idx+1:04d}"),
        "threat_score": threat,
        "damage_score": damage,
        "confidence": float(raw.get("confidence", 0.9)),
        "lat": float(raw["lat"]) if "lat" in raw else 0.0,
        "lon": float(raw["lon"]) if "lon" in raw else 0.0,
        "class_name": str(raw.get("class_name") or "unknown"),
        "needs_reattack": _infer_needs_reattack(threat, damage, raw.get("needs_reattack")),
    }


def expand_slim_asset(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    return {
        "asset_id": str(raw.get("asset_id") or f"A-{idx+1}"),
        "asset_type": str(raw.get("asset_type") or "missile"),
        "strike_time": float(raw.get("strike_time", 10.0)),
        "available": bool(raw.get("available", True)),
        "remaining_ammo": float(raw.get("remaining_ammo", 1.0)),
        "lat": float(raw.get("lat", 0.0)),
        "lon": float(raw.get("lon", 0.0)),
    }


def expand_slim_situation(slim: dict[str, Any]) -> dict[str, Any]:
    """精简态势 → 全量 situation（供 situation_from_dict 使用）。"""
    targets_in = list(slim.get("targets") or [])
    assets_in = list(slim.get("strike_assets") or [])
    if not targets_in:
        raise ValueError("situation.targets 不能为空")
    if not assets_in:
        raise ValueError("situation.strike_assets 不能为空")

    targets = [expand_slim_target(t, i) for i, t in enumerate(targets_in[:6])]
    assets = [expand_slim_asset(a, i) for i, a in enumerate(assets_in[:10])]

    base_lat = slim.get("base_lat")
    base_lon = slim.get("base_lon")
    if base_lat is None:
        base_lat = targets[0]["lat"]
    if base_lon is None:
        base_lon = targets[0]["lon"]

    return {
        "phase": str(slim.get("phase") or "contact"),
        "jamming_level": float(slim.get("jamming_level", 0.0)),
        "base_lat": float(base_lat),
        "base_lon": float(base_lon),
        "targets": targets,
        "strike_assets": assets,
    }


def expand_slim_request(req: dict[str, Any]) -> dict[str, Any]:
    """精简请求 → 全量请求字段。"""
    situation = req.get("situation")
    if situation is None:
        raise ValueError("缺少 situation")
    return {
        "algo": str(req.get("algo") or "ppo"),
        "deterministic": bool(req.get("deterministic", True)),
        "call_and_response": bool(req.get("call_and_response", True)),
        "situation": expand_slim_situation(situation),
    }


# ---------------------------------------------------------------------------
# 精简输出：保留联调/下发关键字段，去掉演示日志与冗余副本
# ---------------------------------------------------------------------------


def _compact_plan_member(m: dict[str, Any] | None) -> dict[str, Any] | None:
    if not m:
        return None
    out: dict[str, Any] = {
        "asset_id": m.get("asset_id"),
        "strike_time": m.get("strike_time"),
        "fire_at": m.get("fire_at"),
        "delay": m.get("delay", 0.0),
        "decision": m.get("decision"),
    }
    if m.get("role") is not None:
        out["role"] = m["role"]
    if m.get("reason") is not None:
        out["reason"] = m["reason"]
    return out


def _compact_plan(plan: dict[str, Any] | None) -> dict[str, Any] | None:
    if not plan:
        return None
    return {
        "target_id": plan.get("target_id"),
        "sync_time": plan.get("sync_time"),
        "primary": _compact_plan_member(plan.get("primary")),
        "supports": [_compact_plan_member(s) for s in (plan.get("supports") or [])],
        "aborted": [_compact_plan_member(a) for a in (plan.get("aborted") or [])],
    }


def _compact_call(call: dict[str, Any] | None) -> dict[str, Any] | None:
    if not call:
        return None
    return {
        "msg_type": call.get("msg_type") or "COORD_CALL",
        "from": call.get("from"),
        "to": list(call.get("to") or []),
        "target_id": call.get("target_id"),
        "sync_time": call.get("sync_time"),
        "primary_tn": call.get("primary_tn", call.get("sync_time")),
        "target_threat": call.get("target_threat"),
    }


def _compact_response(r: dict[str, Any]) -> dict[str, Any]:
    params = r.get("params") or {}
    return {
        "asset_id": r.get("asset_id"),
        "response": r.get("response"),
        "strike_time": r.get("strike_time"),
        "local_tn": params.get("local_tn", r.get("strike_time")),
        "ref_sync_time": params.get("ref_sync_time"),
        "reason": params.get("reason"),
    }


def _compact_intent(it: dict[str, Any]) -> dict[str, Any]:
    return {
        "asset_id": it.get("asset_id"),
        "target_action": it.get("target_action"),
        "role_action": it.get("role_action"),
        "role_name": it.get("role_name"),
        "role_probs": it.get("role_probs"),
        "target_probs": it.get("target_probs"),
        "value": it.get("value"),
        "strike_time": it.get("strike_time"),
        "available": it.get("available"),
        "remaining_ammo": it.get("remaining_ammo"),
    }


def _compact_arbitration(arb: dict[str, Any] | None) -> dict[str, Any] | None:
    if not arb:
        return None
    scores = []
    for s in arb.get("scores") or []:
        scores.append(
            {
                "asset_id": s.get("asset_id"),
                "total": s.get("total"),
                "coverage": s.get("coverage"),
                "threat": s.get("threat"),
                "timing": s.get("timing"),
                "pi_primary": s.get("pi_primary"),
                "selected": s.get("selected"),
            }
        )
    return {
        "winner": arb.get("winner"),
        "ideal_tn": arb.get("ideal_tn"),
        "median_tn": arb.get("median_tn"),
        "scores": scores,
    }


def compact_result(full: dict[str, Any]) -> dict[str, Any]:
    """全量 coordinate() 结果 → 精简出参（前端/联调）。"""
    return {
        "algorithm": full.get("algorithm"),
        "protocol": full.get("protocol"),
        "plan": _compact_plan(full.get("plan")),
        "call": _compact_call(full.get("call")),
        "responses": [_compact_response(r) for r in (full.get("responses") or [])],
        "marl_intents": [_compact_intent(it) for it in (full.get("marl_intents") or [])],
        "primary_arbitration": _compact_arbitration(full.get("primary_arbitration")),
        "rewards": full.get("rewards") or [],
        "info": {
            "primary_idx": (full.get("info") or {}).get("primary_idx"),
            "joined": (full.get("info") or {}).get("joined"),
            "aborted": (full.get("info") or {}).get("aborted"),
        },
        "done": bool(full.get("done", True)),
    }
