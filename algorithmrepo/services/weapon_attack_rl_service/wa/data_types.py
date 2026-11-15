# -*- coding: utf-8 -*-
"""
输入 / 输出数据结构 —— 【甲方接口对接层】
====================================================================
本文件定义甲方四项输入和一项输出的数据结构。

★ 甲方字段与本项目不同时，只需要改这里，推荐改法：
  1. 保留本文件的类不动（下游代码零冲击）；
  2. 给每个类补充 `from_dict()` / `to_dict()` 方法做字段映射，
     在映射里完成"甲方字段名 -> 本项目字段名"的翻译。

数据流（甲方输入与本文件结构的对应关系）：
  ----------------------------------------------------------------
  ① 目标分配结果(目标编号, 平台编号)        ->  TargetAssignment
  ② 攻击目标列表(编号, 速度, 经纬高)         ->  TargetInfo
  ③ 信息PPLI(我方平台位置运动信息)           ->  PlatformMotion
  ④ 平台资源表征(带了什么武器/什么型号/几发) ->  WeaponLoad + PlatformResource
  ----------------------------------------------------------------
  算法输出：攻击事件（5项输出全部在这）       ->  AttackEvent
====================================================================
"""
from dataclasses import dataclass, field
from typing import Dict, List

from config import MODE_NAMES


# ------------------------------------------------------------------
# 甲 方 输 入
# ------------------------------------------------------------------

@dataclass
class TargetAssignment:
    """① 目标分配结果：哪个平台负责打哪个目标（当前一对一，后续一对多）"""
    platform_id: str   # 平台编号
    target_id: str     # 目标编号


@dataclass
class TargetInfo:
    """② 攻击目标：目标编号 + 速度 + 经纬高"""
    target_id: str
    speed_mps: float   # 目标速度 m/s
    lon: float         # 经度(°)
    lat: float         # 纬度(°)
    alt: float         # 高度(m)
    # 注：甲方若提供目标航向角/速度分量，在此加字段，
    #     并到 geo.closing_speed_mps 里接入真实航向；
    #     当前无航向数据，按 config.ASSUME_TARGET_APPROACHING 处理。


@dataclass
class PlatformMotion:
    """③ 信息PPLI：我方平台的位置和运动信息"""
    platform_id: str
    lon: float          # 经度(°)
    lat: float          # 纬度(°)
    alt: float          # 高度(m)
    speed_mps: float    # 平台速度 m/s
    heading_deg: float  # 航向角(°)，正北起算顺时针
    # 注：甲方若给速度分量(vx,vy)，在 from_dict 映射里换算成 speed+heading。


@dataclass
class WeaponLoad:
    """④ 平台资源：某种武器带了多少发（库存）"""
    weapon_model: str  # 武器型号（字符串，如"长矛"）
    inventory: int     # 该型号剩余库存(发)


@dataclass
class PlatformResource:
    """④ 平台资源表征：平台带了哪些武器"""
    platform_id: str
    weapons: List[WeaponLoad] = field(default_factory=list)


@dataclass
class Scenario:
    """一轮任务（一个想定）的完整输入 = 甲方四项输入的集合。

    接甲方真实数据流时：把真实数据包成 Scenario，
    下游（环境/展开器/考官）全部原样复用。
    """
    assignments: List[TargetAssignment]              # 目标分配（一对一：每平台1条）
    targets: Dict[str, TargetInfo]                   # target_id -> 目标信息
    platforms_motion: Dict[str, PlatformMotion]      # platform_id -> PPLI
    platforms_resource: Dict[str, PlatformResource]  # platform_id -> 资源


# ------------------------------------------------------------------
# 算 法 输 出
# ------------------------------------------------------------------

@dataclass
class AttackEvent:
    """算法输出：一张"攻击事件卡"（题目要求的 5 项输出全部在这）"""
    platform_id: str
    target_id: str
    # --- 输出1：武器型号和数量的选择（网络决策） ---
    weapon_model: str
    rounds: int
    # --- 输出2：攻击模式（网络决策） ---
    mode: int                # 0齐射 / 1连射 / 2齐射+连射
    # --- 输出3：攻击事件窗口（开始攻击~结束攻击，规则展开器计算） ---
    t_start_s: float         # 首发离管时刻(s，任务时统)
    t_end_s: float           # 末发离管时刻(s)
    # --- 输出4：时间宽度（规则展开器计算：模式结构×间隔） ---
    width_s: float           # = t_end_s - t_start_s
    # --- 输出5：导弹通道（规则展开器分配，当前为虚拟通道） ---
    channels: List[int]      # 每发弹占用的通道号
    # --- 附加信息（便于下游核对，不属于5项输出） ---
    launch_times_s: List[float]  # 每发弹的离管时刻
    expected_pk: float           # 预期毁伤把握 1-(1-p)^n
    reward: float                # 考官给该决策的评分

    def summary(self):
        """中文卡片文本（用于打印/日志/甲方展示）"""
        lines = [
            "=" * 46,
            "                攻 击 事 件 卡",
            "-" * 46,
            "  平台 %s  ──→  目标 %s" % (self.platform_id, self.target_id),
            "  武器型号 : %s     数量 : %d 发" % (self.weapon_model, self.rounds),
            "  攻击模式 : %s" % MODE_NAMES.get(self.mode, "?"),
            "  事件窗口 : t = %.1fs ~ %.1fs   (时宽 %.1fs)"
            % (self.t_start_s, self.t_end_s, self.width_s),
            "  导弹通道 : %s" % self.channels,
            "  各发时刻 : %s" % [round(t, 1) for t in self.launch_times_s],
            "  预期毁伤 : %.2f    决策评分 : %+.3f" % (self.expected_pk, self.reward),
            "=" * 46,
        ]
        return "\n".join(lines)
