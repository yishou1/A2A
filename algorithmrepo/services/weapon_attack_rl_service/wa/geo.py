# -*- coding: utf-8 -*-
"""
几何解算工具：经纬高 → 本地平面坐标、三维距离、接近速度
====================================================================
当前用"局部平面近似"（把地球当平地，适合几十~几百公里范围），
仿真想定场景下足够用。

若甲方要求大地坐标系精确解算：只需替换本文件的实现，
函数名和入参出参不变，其余代码不用动。
====================================================================
"""
import math

import config
from data_types import PlatformMotion, TargetInfo

EARTH_RADIUS_M = 6371000.0


def llh_to_local_enu(lat, lon, alt, ref_lat, ref_lon):
    """经纬高 → 以参考点(ref_lat, ref_lon)为原点的本地平面坐标。

    返回 (东x, 北y, 天z)，单位米。天z直接用海拔（忽略参考点海拔差，
    因为后续只用到相对向量，参考点海拔会被减掉）。
    """
    x = math.radians(lon - ref_lon) * EARTH_RADIUS_M * math.cos(math.radians(ref_lat))
    y = math.radians(lat - ref_lat) * EARTH_RADIUS_M
    return x, y, alt


def motion_vector_enu(motion):
    """PPLI 平台速度 → 本地平面速度分量 (东, 北)，单位 m/s。

    航向角约定：正北起算顺时针（航空/航海惯例）。
    """
    east = motion.speed_mps * math.sin(math.radians(motion.heading_deg))
    north = motion.speed_mps * math.cos(math.radians(motion.heading_deg))
    return east, north


def relative_vector_enu(own, tgt):
    """我方 → 目标 的三维相对位置向量 (东, 北, 天)，单位米。"""
    ox, oy, oz = llh_to_local_enu(own.lat, own.lon, own.alt, own.lat, own.lon)
    tx, ty, tz = llh_to_local_enu(tgt.lat, tgt.lon, tgt.alt, own.lat, own.lon)
    return tx - ox, ty - oy, tz - oz


def distance_m(own, tgt):
    """我方与目标的三维斜距（米）"""
    dx, dy, dz = relative_vector_enu(own, tgt)
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def closing_speed_mps(own, tgt):
    """接近速度：我方与目标距离每秒缩短多少米。

    正值 = 在接近，负值 = 在远离。
      接近速度 = (我方速度在视线方向上的投影) + (目标朝我方飞的速度)
    目标航向未知时，按 config.ASSUME_TARGET_APPROACHING 的假设处理。
    """
    dx, dy, dz = relative_vector_enu(own, tgt)
    d = math.sqrt(dx * dx + dy * dy + dz * dz)
    if d < 1e-6:
        return float(tgt.speed_mps)
    ux, uy, uz = dx / d, dy / d, dz / d

    ve, vn = motion_vector_enu(own)
    # 我方速度在"我方→目标"方向上的投影（>0 表示我方在逼近目标）
    own_along = ve * ux + vn * uy

    if config.ASSUME_TARGET_APPROACHING:
        # 无航向数据：按"目标正对我方飞来"，它在视线方向的速度分量 = 目标速度
        tgt_along = float(tgt.speed_mps)
    else:
        tgt_along = 0.0  # 拿到真实航向后在这里做真实投影

    return own_along + tgt_along
