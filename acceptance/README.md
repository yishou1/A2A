# 通用算法公开数据验收

本目录补充通用数学软件的验收证据，不用于作战效能评估，也不把整个算法库标记为验收通过。

用户已将当前阶段要求调整为“只验收正常真实调用，暂不考核精度”。当前口径和全库已有证据分类见 [算法调用验收口径](../docs/算法调用验收口径-2026-10-18.md)。下述固定标准与历史报告保留用于追溯，质量指标不再作为当前调用可用性的通过条件。

## 数据与标准

- `public_data/` 保存 UCI Iris、Wine 的原始数据、来源说明、CC BY 4.0 署名和 SHA-256。
- `generic_criteria.json` 在首次运行前确定。当前版本为 1.0.0，原始 SHA-256 为 `6c3414db69693e3f12526fae3a6e2a70212e78abd1fe2254c4d5d69e64189eff`。
- 标准是本轮提出的工程测试标准，尚不是用户批准的生产 SLA。失败时保留结果，不根据结果降低阈值、改标注或偷偷更换数据。

## 如何重跑

启动项目后双击根目录 `运行通用算法验收.bat`，或运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/accept-generic.ps1
```

入口会把已存在的数据、标准和脚本送入当前核心容器。每轮独立保存输入、注册表、执行日志和报告。结果保存在 `.runtime/generic-acceptance/<run-id>/`，最新报告位置记录在 `.runtime/generic-acceptance/latest-report.txt`。

PowerShell 入口支持通过 `-OutputRoot` 指定主机上的报告目录，并从核心容器读取容器内的工作目录。直接运行 Python 脚本时，可以用 `--algolib` 指定自定义构建目录里的可执行文件，用 `--inputs` 指定包含 `generic_criteria.json` 和 `public_data` 的输入目录。

测试不自动下载数据。源码交付已包含数据；只有有意更新来源时才运行 `python scripts/fetch_generic_acceptance_data.py --refresh`。

## NFR-01 资源画像复核

[复测附录 A 基线](b0172a7_resource_profile_baseline.json)记录了附录列出的算法 ID 和当时缺失的字段。使用仓库根目录执行静态检查：

```powershell
python scripts/audit_algorithm_readiness.py --catalog-only --resource-baseline acceptance/b0172a7_resource_profile_baseline.json --output .runtime/acceptance-resource-baseline.json
```

用 `--active-registry-snapshot <文件>` 加入当前活动登记快照。快照应包含 `algorithms` 数组和各记录的算法 ID、版本、后端类型及资源画像字段。附录只列算法 ID，输出会保留当前每张候选卡片和每条登记记录的版本与后端。`baseline_field_gaps` 中的空数组表示该候选记录现有声明通过了对应字段的格式检查，仍需单独核对声明的测量依据。

### 原复测登记证据

`b0172a7` 复测报告引用了 `evidence/nfr_acceptance/NFR-01_model_catalog.csv` 和 `NFR-01_result.json`。补证时收集原目录中的这两份文件，并记录对应提交、环境和采集时间。有活动登记 JSON 时一并保留，使用算法 ID、版本和后端类型核对记录。附录 A 的 18 个算法 ID 和当前环境的 42 条活动登记分别保留，当前环境的记录只用于对照。确认 `codex_version_probe` 是否属于正式资产清单，以原登记或原测试执行记录为准。

### 通用样例带宽复测口径

测试说明要求记录模型所需的带宽，但提供的两份材料均未给出 NFR-01 的单资产最低带宽阈值。通信性能测试记录的是调用时延和实际吞吐量，作为独立证据保存。

对通用样例，正式复测前由验收方确认请求数据及其字节数、并发数、上下行限速方式、每档轮数、时延阈值和结果校验规则。复测记录每档的成功数、总调用数、最大时延和限速位置。最低通过档位按确认后的规则判断，记录单位、测量条件和证据文件。只有验收方确认该工作负载可用于对应资产声明后，才将其作为 `min_bandwidth_mbps` 的取值依据。

2026-12-08 的 Iris 样例使用同一份 12,910 字节的 K-Means 请求，每轮 5 个并发，每档 3 轮，单次时限 5 秒。应用层对 HTTP 请求体和响应体分别限速。64 kbit/s 通过 6/15 次，128 和 256 kbit/s 各通过 15/15 次。128 kbit/s 是这次测试的最低通过档位，结果适用于该样例和限速位置。

## 源码路径静态检查

在仓库根目录运行以下命令：

~~~powershell
python tests_nfr_acceptance/run_nfr_acceptance.py --path-audit .runtime/NFR-09-path-audit.csv
~~~

也可以从其他目录通过脚本的绝对路径调用。路径扫描以脚本所属仓库为根目录，输出参数中的相对路径以当前工作目录为准。CSV 保留文件及行号，并区分源码命中、Python 文档字符串、注释、测试夹具和生成证据。实际可移植性以相应入口的迁移测试为准。

## 通用服务契约审计

目录审计会比较 algorithmrepo 和 commander 中四个通用服务源文件的 LF 归一化摘要。结果写入 shared_contract_audit，只报告是否漂移，不自动覆盖任一份实现。当前通用聚类、FedAvg 和 HTTP 服务实现一致，service_predictors.py 仍需由对应模块负责人确认其差异是否有意。

通用公开数据报告还会记录成功调用的最小、中位数和最大应用层耗时。这些字段是本轮观测值，不是生产 SLA，也不会替代复杂 Agent 链路的正式性能复测。

当前映射审计结果为 algorithmrepo 28/28、commander 28/28。`algorithmrepo` 的缺失 18 个功能编号已按对应 `commander` 算法卡的声明补齐，并由静态映射测试校验功能 ID、代码和名称与规范目录一致。

NFR-06 的动态证据由 `commander/scripts/demo_real_heartbeat_failover.py` 生成：每轮启动并注册一个真实主 Agent 和一个同角色备用 Agent，暂停主 Agent 进程使其停止真实心跳，由 Nacos/Commander 发现失联并把同一任务重新派给备用 Agent。验收脚本默认按文档配置使用 10 秒真实心跳周期，连续执行 3 轮，记录心跳周期、发现周期、接管周期、Nacos 前后状态及 Commander trace；缺少 Nacos 或 Agent 运行依赖时保持 BLOCKED，不用内存夹具冒充生产证据。仓库中的中性心跳夹具仅作为离线单元规则测试，不计入 NFR-06 的通过证据。

## 验证内容

| 模块 | 实际检查 |
| --- | --- |
| K-Means | 两套公开数据；标准化；与 scikit-learn 的惯性值比较；外部标签 ARI；收敛、成员、中心与重放一致性 |
| DBSCAN | 两套公开数据；与 scikit-learn 的分区及噪声集合比较；成员/中心、非退化和重放检查 |
| FedAvg | 用公开植物/化学测量数据构建三个本地岭回归参数；对照独立 NumPy 加权平均；参与数、权重与张量形状检查 |
| 输入契约 | 正常、空、重复、形状不一致、布尔伪数值、缺必填字段等用例；同时检查 HTTP 与 AlgoLib |
| 调用链 | 两条路径均使用 `require_real=true`，检查 deterministic 模式、输出一致性和暂定单次耗时预算 |

报告保存输入请求、请求/响应哈希、依赖版本、实现源文件哈希、标准哈希及逐项结果。不要把大量测试用例数当成大量算法数。

## 必须保留的解释

DBSCAN 与参考实现完全一致，只能支持“相同参数下实现正确”的结论。Wine 上的类别标签不一定形成该参数下的密度簇；本轮观察到类别恢复很差，因此没有认证它适合 Wine 类别恢复任务，也没有为此调参。

FedAvg 的验收对象是加权参数聚合计算。所报告的留出集回归误差仅供观察，不是联邦训练收敛、隐私保护或生产模型精度认证。

K-Means 的公开小数据分数和单次耗时不代表任意业务数据、并发规模或其他设备的表现。模型文件结构检查、真实执行路径检查和应用精度验收分别记录，不能相互替代。
