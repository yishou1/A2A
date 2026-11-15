# Win7 离线版本合并交接（2026-11-15）

新分支：`integration/win7-offline-20261115`。源码位于本离线包的 app/。未推送远端。

## 合并来源

- 基础仓库：integration/maritime-algolib，cb2b6f4。
- 离线基础：原 A2A-Windows7-x64-CPU-20261027/app，保存为独立提交与标签 baseline/win7-offline-20261027。同名文件使用离线版本，离线包未包含的仓库文件保留。
- 周思龙：zsl_new，2894618e8abe5d8895edd70cf2630582e0060500。
- 王冲：PR #4，wc/track-threat-maritime-latency-fix，777b61edb203cdaea72a4a095044d95733417ef0。
- 沐书：cmax/algorithmrepo，13c8090aa5e3d7a8af9a3df0172e38c1cd124a53。独立历史的根目录映射到 algorithmrepo/；映射提交保留原分支为父提交，保留主项目额外文件。

## 冲突处理与部署

保留离线版 97 类检测权重、可选 ODConv、RGB/BGR 转换、NMS、原生攻击算法、本地 ONNX SDK 和下载接口；合入 single-flight 模型缓存与执行锁、C++ Registry/HTTP 并发优化、零 fallback 航迹推理、M16 分类和 M20 2.0.0 时序 GRU 专家模型。

Track Threat 使用 9038，避免与已有 9022 服务冲突。注册清单 graph_relation_reasoner 切换到 2.0.0。旧版 1.0.0 源码仍保留。

release/win7-overlay/ 保存包级配置和启动工具。Python、模型、JRE、浏览器、原 Win7 二进制与补丁 DLL 沿用离线包，不包含在普通源码 Git bundle 中。构建后的 web/dist 随本离线包保留；源码克隆后可重新构建。

## 验证结果与限制

使用离线 Python 3.11.9、ONNX Runtime 1.20.1、torch 2.6.0+cpu：模型和接口 32 passed；Track Agent 35 passed、1 skipped；部署控制 15 tests OK。合计 82 passed、1 skipped。Python 语法编译通过。详见 validation/merge-20261115.json。

测试工具放在包外临时目录，未升级运行环境。模型测试将 algorithmrepo/scripts 加入 scripts 包搜索路径，避免主项目同名包遮蔽。

本机没有现代 C++ 构建工具链，因此新增 C++ 源码尚未重新编译进 algolib.exe/algolib_server.exe，原 Win7 二进制保留。需要开发人员用兼容 Win7 的工具链重新构建和验证。未执行 Win7 实机验收，也未完成全服务及游戏场景端到端验收。历史全链路通过记录属于合并前版本；当前是源码合并候选版。

## 继续开发、独立交接与回退

app 当前为本地 Git worktree，依赖 D:/AI/A2A-maritime-algolib 的 Git 元数据。迁移给其他开发者时，使用包根目录 A2A-win7-merged-20261115.bundle 独立克隆：

```powershell
git clone -b integration/win7-offline-20261115 A2A-win7-merged-20261115.bundle A2A-source
cd A2A-source
git switch -c yourname/feature
```

完整离线运行仍需同时交付整个离线包，Git bundle 只交付源码、历史及启动配置。

原 app 完整备份为 app.backup-20261115，包级旧配置与 manifest 保存在 merge-backup-20261115。回退前停止服务，保留当前 app 到另一个目录，恢复旧 app 和包级配置/manifest；不要直接删除备份。
