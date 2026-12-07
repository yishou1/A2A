# Agent 故障接管展示

## 起飞前机载 Agent 告警（2026-11-30 更新）

当前交互：旧“Agent 故障与恢复”面板已从任务执行检查器移除；起飞前弹窗复用现有授权弹窗样式。恢复完成不再自动放行，仿真时间、地图运动和导演推进保持暂停，只有操作员点击“继续”才解除锁定并关闭弹窗。

本轮 8 个文件已同步到 WSL 并重启 AMOS。备份位于 `/home/ham/release_bundle/merge-backups/onboard-continue-sync-20261130-152458`。95 项相关 Python 测试、15 项子测试和 9 项前端测试通过，浏览器已验证等待继续与点击后恢复流程。

主要演示入口改为地图上方的居中告警弹窗，复用原有授权弹窗的面板、标题栏、详情和按钮样式。原任务执行检查器中的“Agent 故障与恢复”面板已移除；后端事件能力保留。在本轮首次无人机待起飞阶段，由后端模拟机载任务 Agent 心跳失联，锁定起飞和导演流程推进。默认 4 秒后自动开始恢复，也可点“立即恢复”。随后依次隔离失联实例、将待起飞任务检查点恢复到备用实例，并复检两次心跳及检查点一致性。成功后持续显示弹窗并保持整个演示暂停，只有操作员点击“继续”才解除自检锁；原有操作员起飞授权仍保留。校验失败继续锁定，并提供“重试恢复”。

通过 AMOS 进程环境 `AMOS_ONBOARD_RECOVERY_DEMO=1` 开启，每轮仿真只演示一次；默认关闭。适用于有操作员无人机派遣任务或有明确待起飞运动窗口的 UAV。已在空中运行的平台不插入“起飞前”故障。

这里恢复的是场景中的仿真机载 Agent Actor，记录明确带有 `simulation_only=true`，不将它当作 Commander 服务器进程宕机或真实硬件心跳实验。此前的 Commander 远程 Agent 故障演练仍独立保留，两者不混用证据。

前端使用 `GET /api/v1/sim/onboard-recovery` 查询状态，时钟暂停时也持续同步。恢复操作使用同路径 POST，并校验当前 `run_id` 与恢复记录 ID；浏览器不能仅凭成功动画解除起飞锁。重置场景会取消旧恢复任务，避免上一轮结果进入新场景。完整记录保留在任务执行检查器中。

适用分支：`integration/win7-offline-20261115`。

## 原远程 Agent 面板（当前已移除展示）

原“Agent 故障与恢复”面板及其演练控制已从任务执行检查器移除。以下为原有能力说明，后端接口仍保留，当前以起飞前弹窗作为演示入口。

- 故障事件出现后自动展示故障实例、接管实例、活动和恢复时间线。
- 轻量 brief 查询随现有约 2 秒轮询同步恢复状态，不等待多兆字节活动详情刷新。
- 活动节点保留“曾发生接管”标记；切换任务时只使用该任务的恢复事件。
- 备用实例调用完成后继续显示“备用实例执行中”；只有其成功结果应用后，才显示“任务已恢复”。
- “接管耗时”从故障检测到接管实例开始调用；“任务恢复耗时”从故障检测到有效结果应用，均使用后端事件时间。
- 迟到结果按现有租约规则处理；若后端上报忽略事件，面板保留该证据。
- 故障实例显示的是历史故障记录，不能据此认定它现在已重启、重新上线或已修复。
- 上一轮结果标注为历史记录，不触发当前轮通知，也不允许故障注入。

此功能仅增加 Agent 接管展示，不新增 Commander 重启演示，也不修改评分规则或地图业务结果。

## 开启受控演练

在 Commander Workflow Manager 进程的环境中设置：

```bash
export A2A_AGENT_FAULT_DEMO=1
```

按项目既有方式启动或重启演练环境的 Manager、Gateway 和 AMOS，确保三者使用本次修改后的源码。Manager 必须使用 `--mode remote`，并启用租约心跳检查（`A2A_LEASE_HEARTBEAT_CHECK_INTERVAL` 大于 0）。无需为普通恢复记录展示开启这个开关。

1. 提前准备同角色、满足当前任务所需技能且有可用容量的主备 Agent。
2. 启动当前仿真的分析工作流，等待某个 Agent 获得执行租约。
3. 在“Agent 故障与恢复 → 演练控制”中选择正在执行的实例和活动。
4. 点击“注入一次心跳故障”。请求只针对选中的工作流、实例和活动，不自动选择其他任务。
5. 租约监测线程消耗一次注入标记，通过现有失败释放、重指派及迟到响应校验流程处理。
6. 观察备用实例开始执行、结果应用和活动继续推进。没有备用实例时会实际失败，不伪造恢复成功。

这是一种明确标注的**心跳失效演练注入**：不会停止 Agent 进程，不宣称完成了物理进程宕机实验。原实例可能继续计算；结果能否应用仍由现有租约校验决定。故障计数、实例状态和熔断状态沿用现有实现，注入不会修改后台故障判定阈值。

快速任务可能在点击前已释放租约，此时会拒绝注入并提示刷新。建议选取执行窗口足够长的演练任务。关闭开关并重启 Manager 后，演练按钮与注入能力关闭。

## 接口与数据链路

- AMOS `GET /api/v1/a2a/workflows/{id}/brief`：包含 `agent_recovery` 与 `fault_demo`。
- AMOS `GET /api/v1/a2a/workflows/{id}/view`：完整视图同样包含恢复摘要。
- AMOS `POST /api/v1/a2a/workflows/{id}/agent-fault`：请求体为 `instance_key`、`work_item`，仅允许当前轮且正在执行的目标。
- Gateway 通过原有 control 权限边界转发到 Manager；Manager 再检查环境开关、remote 模式、活动租约和重复请求。
- Commander 将受影响活动的精简事件放入 `context.recovery_events`，不受普通 trace 最近 500 条、前端普通 trace 最近 30 条的截断影响；随现有检查点保存。
- 运行时观察器将精简事件同步到 Manager brief；归档查询按检查点版本缓存，避免每次轮询重读完整检查点。
- 前端发出 `amos:agent-recovery` 状态变化事件，供其他演示组件订阅，同一工作流同一故障同一状态只通知一次。

## 验证

在具备项目依赖的 Python 3.10+ 环境运行：

```bash
PYTHONPATH=amos-platform/src:commander python -m pytest \
  amos-platform/tests/test_agent_recovery.py \
  amos-platform/tests/test_workflow_view.py \
  amos-platform/tests/test_workflow_latency.py \
  commander/tests/test_agent_fault_demo.py \
  commander/tests/test_workflow_manager.py \
  commander/tests/test_commander_gateway.py -q

node --test amos-platform/tests/agent-recovery-ui.test.cjs \
  amos-platform/tests/commander-workflow-history.test.cjs
```

覆盖受控注入、备用实例接管、迟到响应拒绝、事件持久化与截断、并发任务隔离、有效结果判定、历史轮次隔离、接口目标校验和浏览器渲染逻辑。

测试使用受控注册表和 Agent 调用替身，不等于对实际部署的全部真实 Agent 完成了宕机演练。另行运行的 `commander/tests/test_gateway_latency.py` 有 4 项失败，已在未修改的 HEAD Gateway 代码中复现同样失败，属于本次改动前已有问题。

## 本机运行目录提醒

桌面 `release_bundle/repo` 是本次修改目录。上层 `restart_project.ps1` 当前使用 WSL 的 `/home/ham/release_bundle/repo` 启动服务，不能假定桌面源码已自动部署到该目录。本文档不建议直接覆盖那份目录；正式演示前应确认它的分支、未提交改动和主备 Agent 配置，再同步本次变更。

### 2026-11-30 本机同步记录

本次功能的 22 个文件已合并到上述 WSL 运行目录，保留该目录原有分支和未提交改动，仅解决了模板中两个资源版本号冲突。同步前的文件、工作区补丁及启动配置保存在 `/home/ham/release_bundle/merge-backups/agent-recovery-sync-20261130-132335`。

已重启 Commander Manager、AMOS 与 Gateway，原地址 `http://127.0.0.1:5000/` 已提供新增模板、JavaScript 和 CSS。Manager 的受控演练开关已启用，并写入运行目录的 `config/local-qwen.env`，供既有一键启动脚本继承。

合并后验证：88 项 Python 测试、15 项子测试以及 7 项运行版本前端测试通过，三个服务健康检查通过。尚未对真实业务 Agent 注入故障。

浏览器需强制刷新；启动本轮分析工作流后，在任务执行检查器摘要下方查看演练控制。仅有历史记录或尚未启动工作流时，面板可能隐藏。

### 起飞前弹窗版本同步记录

起飞前告警版本的 11 个文件已增量合并到同一 WSL 运行目录，备份位于 `/home/ham/release_bundle/merge-backups/onboard-preflight-sync-20261130-135538`。合并保留了运行目录导演服务的已有修复；已开启 `AMOS_ONBOARD_RECOVERY_DEMO=1` 并重启 AMOS。Manager 与 Gateway 沿用正常运行的实例。

运行目录验证：95 项相关 Python 测试、15 项子测试、8 项前端测试通过。隔离浏览器预览已检查居中告警、立即恢复和返回正常页面。额外全场景测试有一项未通过：模型清单已有 `M21`，而旧断言仍预期仅 `M01` 至 `M20`（排除 `M08`）；该模型目录与断言均不在本次修改范围。其余 76 项全场景检查通过。
