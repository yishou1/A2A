# -*- coding: utf-8 -*-
"""
武器列表解析与合法性校验（提案 2.1）
====================================================================
输入是"可用武器列表"，每型一条记录。字段分三类：
  * 参与决策/评分的字段：weapon_id / hit_probability / tnt_kg / available_count
  * v1 不参与决策的字段：precision_m / min_range_m / max_range_m
    （仍做格式校验并原样保留，将来扩展评分或射程校验时直接可用）
  * 展示类附加字段：weapon_model / type / name 等——原样保留，方案输出时带回

可用数量规则（提案 2.4，逐型独立）：
  * 每型可携带 available_count（int ≥0）；
  * 未携带的型号回退到配置 default_available_count；
  * 将来升级为"逐发 ID 列表"时，只换这里的解析，决策核不动。
====================================================================
"""


def parse_weapons(raw_weapons, default_available_count):
    """解析并校验武器列表。

    raw_weapons: 甲方输入的 weapons 数组（list[dict]）
    default_available_count: 未携带 available_count 时的兜底数量
    返回（规范化武器列表, 警告列表）；非法输入抛 ValueError（含第几条+字段名）。
    """
    if not isinstance(raw_weapons, list) or not raw_weapons:
        raise ValueError("inputs.weapons 必须是非空数组")

    warnings = []
    out, seen_ids = [], set()

    for idx, w in enumerate(raw_weapons, start=1):
        if not isinstance(w, dict):
            raise ValueError("weapons 第 %d 条必须是对象" % idx)

        # ---- weapon_id：unsigned int，唯一 ----
        wid = w.get("weapon_id")
        if isinstance(wid, bool) or not isinstance(wid, int) or wid < 0:
            raise ValueError("weapons 第 %d 条: weapon_id 必须是非负整数（unsigned int）" % idx)
        if wid in seen_ids:
            raise ValueError("weapons 第 %d 条: weapon_id=%d 重复" % (idx, wid))
        seen_ids.add(wid)

        # ---- 参与评分的三个数值字段 ----
        p = _require_number(w, "hit_probability", idx, 0.0, 1.0)
        tnt = _require_number(w, "tnt_kg", idx, 0.0, None)

        # ---- v1 不参与决策，但校验格式并保留 ----
        prec = _require_number(w, "precision_m", idx, 0.0, 1000.0)
        rmin = w.get("min_range_m", 0)
        _check_number(rmin, "min_range_m", idx, 0.0, None)
        rmax = w.get("max_range_m", None)
        if rmax is not None:
            _check_number(rmax, "max_range_m", idx, 0.0, None)
            if float(rmax) < float(rmin):
                raise ValueError("weapons 第 %d 条: max_range_m 不得小于 min_range_m" % idx)

        # ---- 每型可用数量（逐型独立；缺省走配置兜底） ----
        avail = w.get("available_count", None)
        if avail is None:
            avail = default_available_count
            warnings.append("weapons 第 %d 条 (weapon_id=%d) 未携带 available_count，"
                            "使用默认值 %d" % (idx, wid, default_available_count))
        if isinstance(avail, bool) or not isinstance(avail, int) or avail < 0:
            raise ValueError("weapons 第 %d 条: available_count 必须是 ≥0 的整数" % idx)

        item = {
            "weapon_id": wid,
            "hit_probability": float(p),
            "tnt_kg": float(tnt),
            "precision_m": float(prec),
            "min_range_m": float(rmin),
            "max_range_m": (float(rmax) if rmax is not None else None),
            "available_count": int(avail),
        }
        # 展示类附加字段原样保留（如 weapon_model / type / name），输出时带回
        for extra in ("weapon_model", "type", "name"):
            if extra in w:
                item[extra] = w[extra]
        out.append(item)

    # ---- 同型号记录聚合库存，并保留结果映射所需的原始记录 ----
    if sum(item["available_count"] for item in out) == 0:
        raise ValueError("所有武器的 available_count 均为 0，无可用武器")
    grouped, group_by_model = [], {}
    for row_index, item in enumerate(out):
        model = str(item.get("weapon_model") or "")
        if not model:
            group_index = len(grouped)
        else:
            group_index = group_by_model.get(model, -1)
        if group_index < 0 or group_index == len(grouped):
            grouped.append(dict(item, _source_records=[dict(item)]))
            if model:
                group_by_model[model] = len(grouped) - 1
            continue

        group = grouped[group_index]
        decision_fields = (
            "hit_probability", "tnt_kg", "precision_m", "min_range_m", "max_range_m"
        )
        if any(group[field] != item[field] for field in decision_fields):
            raise ValueError(
                "同一 weapon_model 的记录必须具有相同的命中率、当量、精度和射程"
            )
        group["available_count"] += item["available_count"]
        group["_source_records"].append(dict(item))

    return grouped, warnings


def _require_number(obj, field, idx, lo, hi):
    """必填数值字段校验：存在、是数字、在 [lo, hi]（hi=None 表示无上界）"""
    v = obj.get(field)
    _check_number(v, field, idx, lo, hi)
    return float(v)


def _check_number(v, field, idx, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("weapons 第 %d 条: %s 必须是数字" % (idx, field))
    if float(v) < lo or (hi is not None and float(v) > hi):
        bracket = "[%s, %s]" % (lo, hi if hi is not None else "+∞")
        raise ValueError("weapons 第 %d 条: %s 必须在 %s，收到 %r" % (idx, field, bracket, v))
