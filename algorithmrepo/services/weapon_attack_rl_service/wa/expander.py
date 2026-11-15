# -*- coding: utf-8 -*-
"""
规则展开器：网络决策 → 完整攻击事件卡（输出的 3/4/5 在这里诞生）
====================================================================
分工原则：神经网络只负责"选"（弹型×数量×模式），
本文件负责"算"——确定性算术，把决策誊写成规范的攻击事件卡。

时序展开规则（Δt1/Δt2/K 均为 config 中的假设参数）：
  齐射        n 发同一时刻 t0 离管              时宽 = 0
              通道占用 1..n（n<=K，动作屏蔽已保证）
  连射        第 i 发(从0数)在 t0 + i*Δt1 离管   时宽 = (n-1)*Δt1
              通道按 1..K 轮转复用
  齐射+连射   按 K 发/波分波，第 w 波在 t0 + w*Δt2 同时离管
              时宽 = (波数-1)*Δt2，通道 = 波内序号 1..K

注：当前无射程包线数据，首发时刻 t0 = 当前时刻 + 反应时间（ASAP策略），
    因此窗口目前是"排程结果"而非物理可行性——文档/汇报时需说明。
    将来有了发射包线，只需在这里替换 t0 的计算方式，其余不动。
====================================================================
"""
from dataclasses import dataclass
from typing import List

import config
import judge
from data_types import AttackEvent


@dataclass
class Decision:
    """网络输出的决策核（对应输出1和输出2）"""
    weapon_index: int   # 弹型序号（平台资源列表里的下标）
    weapon_model: str   # 武器型号
    rounds: int         # 发数
    mode: int           # 攻击模式编号（0齐射/1连射/2齐射+连射）


def expand_decision(d, platform_id, target_id, t_now=0.0):
    """把决策核展开成完整的攻击事件卡。

    入参：
        d           Decision 决策核
        platform_id / target_id  归属信息
        t_now       当前时刻(s，任务时统)；单步环境当前恒为0
    """
    n, K = d.rounds, config.SIMUL_CHANNELS
    t0 = t_now + config.COMMAND_DELAY_S  # 首发离管时刻

    launch_times = []  # 每发弹的离管时刻
    channels = []      # 每发弹占用的通道号

    if d.mode == config.MODE_SALVO:
        # 齐射：全部同时离管，各占一个通道
        launch_times = [t0] * n
        channels = [i + 1 for i in range(n)]
    elif d.mode == config.MODE_RIPPLE:
        # 连射：一发接一发，通道轮转复用（打完一发腾出来给下一发）
        for i in range(n):
            launch_times.append(t0 + i * config.RIPPLE_INTERVAL_S)
            channels.append((i % K) + 1)
    else:
        # 齐射+连射：K 发一波，波内同时离管，波间隔再战间隔
        for i in range(n):
            wave, idx_in_wave = divmod(i, K)
            launch_times.append(t0 + wave * config.WAVE_INTERVAL_S)
            channels.append(idx_in_wave + 1)

    t_end = max(launch_times)
    return AttackEvent(
        platform_id=platform_id,
        target_id=target_id,
        weapon_model=d.weapon_model,
        rounds=n,
        mode=d.mode,
        t_start_s=t0,
        t_end_s=t_end,
        width_s=t_end - t0,
        channels=channels,
        launch_times_s=launch_times,
        expected_pk=judge.kill_assurance(d.weapon_model, n),
        reward=0.0,  # 由调用方（环境）填入考官评分
    )
