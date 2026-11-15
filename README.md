> 当前分支：`integration/win7-offline-20261115`。离线包从包根目录 `Start.cmd` 启动。请先阅读 [合并交接说明](docs/WIN7_MERGE_HANDOFF_20261115.md)。

# A2A + AMOS 一体化演示

本项目联通了 AMOS 仿真平台与 A2A Commander。Docker Desktop 一键入口以
`coastal-joint-recon-strike`（剧本二）为主要验收场景：首次启动自动下载
`qwen3:1.7b`，CUE 和 PLAN 等阶段通过 Ollama 进行真实业务规划。
模拟攻击必须由操作员明确授权。

源仓库、分支和提交版本见 [config/SOURCES.md](config/SOURCES.md)。

## Windows 原生离线交付（CPU，候选版本）

不依赖 WSL/Docker 的完整离线打包工具位于 `scripts/windows_native/`，包括统一安装、
启动、停止、自检，以及 Windows C++ 算法调用示例。支持目标为 Windows 10/11 x64；
当前 Win7 合并版本的验证状态见下方交接说明。制作流程、文件完整性和实机验收边界见
[Windows 原生离线部署说明](docs/windows-native-offline.md)。
本次候选包已在本机 Windows 11 原生环境通过 47 项自检和完整六阶段仿真；
干净、物理断网电脑上的正式验收仍待完成。
Windows 通用完整启动入口：先双击 `检查部署环境.bat`，再双击 `启动项目.bat`；停止使用 `停止项目.bat`，查看健康状态使用 `查看项目状态.bat`。入口自动定位当前仓库，使用 Docker 构建完整运行环境，不需要宿主 Conda、Python 或 C++ 环境。迁移条件、运行模式和参数见 [通用部署与启动](docs/通用部署与启动.md)。

## Docker Desktop 一键启动（独立入口）

根目录 `启动项目.bat`、`停止项目.bat` 已统一使用 Docker 完整链路；`docker-tools` 中的入口仍然兼容。
原生 `启动融合界面.bat` 用于只调试 AMOS、AlgoLib 和本机检测服务。
同一时间只选择一种启动方式，避免占用相同端口。

准备 Windows x64、Docker Desktop（Linux 容器）和首次下载所需网络。建议宿主机至少
16 GB 内存、Docker Desktop 分配 12 GB 内存并预留 40 GB 磁盘空间。克隆
`integration/maritime-algolib` 分支后，
有 NVIDIA GPU 且 Docker Desktop 已启用 GPU 支持时运行 GPU 入口；否则运行 CPU 入口：

```powershell
git clone --branch integration/maritime-algolib --single-branch https://github.com/yishou1/A2A.git 613
cd 613
# NVIDIA GPU（推荐）
.\docker-tools\启动Docker环境-GPU.bat

# 无可用 GPU 时使用 CPU
.\docker-tools\启动Docker环境.bat
```

启动器会构建应用，下载 `qwen3:1.7b`、`qwen3-embedding:0.6b` 和 TIA 检索模型，
等待健康检查，然后打开 AMOS 页面（默认 <http://127.0.0.1:5000/>）。仓库已包含
SynapseRAG 的 Newport ROE Handbook 索引，新电脑无需先手工建索引。首次下载可能需要较长时间。
停止时运行 `.\docker-tools\停止Docker环境.bat`；模型、索引卷和运行记录保留在 Docker 命名卷中。

如需验收剧本二，可在服务运行时执行以下命令；它会创建新的剧本运行，并显式授权一次模拟攻击。
命令在容器内使用 Python，宿主机无需安装 Python：

```powershell
powershell -File .\scripts\docker-compose.ps1 exec -e AMOS_BASE_URL=http://amos:5000 a2a-core python scripts/verify_coastal.py
```

命令行可执行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\docker-start.ps1`
及 `powershell -File .\scripts\docker-compose.ps1 logs -f`。普通使用不需要 Conda、Python、Node、本机 Ollama 或 `.env`。
完整说明见 [docs/docker.md](docs/docker.md)。

## 原生开发运行结构（可选）

根目录的 `启动项目.bat` 和 `停止项目.bat` 保留原有本机启动逻辑，不作为 Docker 入口。它们调用原机器上的 `D:\A2A-jzz-integrated-clean\.runtime` 脚本；该个人运行目录未随仓库提供。新克隆后使用 Docker 时，请运行 `docker-tools` 目录下的专用入口。

| 组件 | 运行方式 | 地址 |
| --- | --- | --- |
| AMOS 仿真与前端 | Windows 原生 Python 进程 | <http://127.0.0.1:5000/> |
| Commander | Windows 原生 Python 进程 | <http://127.0.0.1:8021/supervisor> |
| AMOS/Commander Gateway | Windows 原生 Python 进程 | <http://127.0.0.1:8030/gateway/v1/health> |
| AlgoLib | Windows 原生 C++ HTTP 进程 | <http://127.0.0.1:8088/health> |
| 7 个 Agent | 7 个独立 Windows HTTP 进程 | 8102、10200–10205 |
| Nacos | Windows 原生 Java 进程（v2.4.3，JRE 17） | <http://127.0.0.1:8848/nacos/> |
| 认证 mock | Windows 原生 Python 进程 | <http://127.0.0.1:8080/get> |

下列原生运行方式供已有开发环境使用；新克隆的完整剧本二链路请使用上面的 Docker 入口。
历史机器上的 `.runtime\start-windows-current.ps1`、`.runtime\stop-windows-current.ps1` 和
`D:\A2A\jre-17` 不随仓库提供，也不是一键启动的前提。

## 原生环境首次安装（可选）

推荐在 Windows 11 + WSL2 环境中运行。新电脑需要预先安装：

- Git 和 Miniforge/Anaconda；
- Docker Desktop，并为当前 WSL 发行版启用 WSL Integration；
- 可访问 PyPI、Conda Forge、Docker Hub 和 Azure OpenAI 的网络。

Nacos 自带 Java 运行时的 Docker 镜像，因此宿主机不需要单独安装 Java。克隆整合分支：

```bash
git clone --branch integration/maritime-algolib --single-branch \
  https://github.com/yishou1/A2A.git a2a-integrated
cd a2a-integrated
```

运行统一初始化脚本。脚本会创建或更新 Python 3.11 Conda 环境 `a2a`、安装完整的
Commander/算法服务/AMOS 依赖、安装 PyTorch，并编译 AlgoLib。默认安装 CPU 版 PyTorch；
需要本地 GPU 跑 Qwen 时，先指定 CUDA wheel 源：

```bash
./scripts/bootstrap.sh
# 或：
A2A_TORCH_INDEX_URL=https://download.pytorch.org/whl/cu121 ./scripts/bootstrap.sh
```

环境入口文件分别是：

- `environment.yml`：Python、CMake、Ninja 和 C++ 编译器；
- `requirements.txt`：Commander、算法 HTTP 服务和 AMOS 的完整 Python 依赖；
- `scripts/bootstrap.sh`：按正确顺序安装依赖并编译 AlgoLib。

需要手动安装时，执行与脚本等价的命令：

```bash
conda env create -f environment.yml
conda run -n a2a python -m pip install torch torchvision \
  --index-url https://download.pytorch.org/whl/cu121
conda run -n a2a python -m pip install -r requirements.txt
conda run -n a2a cmake -S commander -B commander/build -G Ninja \
  -DALGOLIB_BUILD_TESTS=ON -DALGOLIB_WITH_ONNXRUNTIME=OFF
conda run -n a2a cmake --build commander/build -j2
```

`ALGOLIB_WITH_ONNXRUNTIME=OFF` 只关闭 C++ 进程内 ONNX Runtime；本演示的 Python 算法服务
仍使用 `onnxruntime`，足以完成实际演示，并减少额外 C++ SDK 依赖。

复制环境模板并只在本机填写密钥：

```bash
cp .env.example .env
```

关键配置如下。`.env` 已被 `.gitignore` 排除，脚本不会打印密钥。

```dotenv
LLM_PROFILE=azure
ENABLE_LLM=true
AZURE_OPENAI_ENDPOINT=https://wysengine.openai.azure.com/
AZURE_OPENAI_DEPLOYMENT=4o-mini
AZURE_OPENAI_API_VERSION=2024-12-01-preview
AZURE_OPENAI_API_KEY=<在本机填写>
```

`text-embedding-3-small` 配置仅为后续接入预留，当前代码不会调用 Azure embedding。
Decision/Compliance RAG 默认使用 SQLite 索引和关键词排序；ONNX RAG 开关默认关闭，仓库也
没有提供 `models/rag/embedding.onnx`。TIA 的 SynapseRAG 在收到知识文档时使用
Sentence Transformers 的 `paraphrase-MiniLM-L6-v2`，首次使用可能需要下载模型。

## 启停

### Windows：只启动融合界面和算法库

完成 AMOS Python 环境、AlgoLib 编译和前端 `npm ci` 后，可以双击
`启动融合界面.bat`，或者执行：

```powershell
.\scripts\start_integrated_ui.ps1
```

脚本自动构建 React 前端，以隐藏进程启动 AlgoLib 8088 和 AMOS 5000，并等待健康检查。
算法管理台由 AMOS 同源提供，因此不需要另外启动 5173。停止时双击
`停止融合界面.bat`，或者执行：

```powershell
.\scripts\stop_integrated_ui.ps1
```

运行日志和 PID 记录位于 `.runtime/integrated-ui/`。这个入口只启动融合界面与算法库；
需要 Commander、Gateway、Agent 和 Nacos 的完整任务链路时，仍使用下面的全栈脚本。

### 完整 A2A 任务链路

不调用 Azure、使用确定性算法规划启动：

```bash
./scripts/start.sh --offline
```

推荐给大多数开发者：使用 Azure/API-hosted GPT-4o-mini 动态选择算法，不需要本地部署大模型。
密钥缺失时启动会直接失败：

```bash
./scripts/start.sh --llm-profile azure --require-llm
```

可选：使用本地 Qwen3-1.7B 动态选择算法，并优先使用 CUDA/GPU；如果 `127.0.0.1:11435`
没有现成 OpenAI-compatible 服务，启动脚本会自动拉起 `scripts/local_qwen_openai_server.py`：

```bash
./scripts/start.sh --llm-profile local-qwen-gpu --require-llm
```

快速切换方式：

- `./scripts/start.sh --llm-profile azure --require-llm`：Azure OpenAI，使用 `.env` 中的 `AZURE_OPENAI_*`；
- `./scripts/start.sh --llm-profile local-qwen-gpu --require-llm`：本地 OpenAI-compatible Qwen，默认 `http://127.0.0.1:11435/v1`；
- `./scripts/start.sh --llm-profile offline` 或 `./scripts/start.sh --offline`：不调用 LLM，使用固定/确定性算法规划。

也可以继续使用环境变量 `LLM_PROFILE=azure|local-qwen-gpu|offline`；命令行
`--llm-profile` 优先级更高。切换 profile 时先执行 `./scripts/stop.sh`，再重新
`./scripts/start.sh`，否则已经运行的 Agent 进程不会重新加载新环境。

Act 阶段是否也使用 LLM 选算法由 `A2A_ACT_AGENT_LLM` 控制。默认跟随全局 LLM 开关；
如需演示速度优先，可在 `.env` 中设为 `false`。

查看状态、停止应用但保留 Nacos，或全部停止：

```bash
./scripts/status.sh
./scripts/stop.sh --keep-nacos
./scripts/stop.sh
```

日志位于 `.runtime/logs/`。启动脚本会先验证并激活算法包，再启动各个独立 Agent。
LLM 模式默认允许单个 Agent 请求执行 180 秒，以覆盖 Azure 调用和首次模型冷启动；可用
`A2A_REQUEST_TIMEOUT` 自行覆盖。

## 原生剧本一：OODA / F2T2EA 与四检查点

界面中的两套阶段不是两条独立流程，而是同一个任务闭环的两种视图：

| OODA | F2T2EA | 本系统中的工作 |
| --- | --- | --- |
| Observe | FIND + FIX | 汇集当前传感器资料、检测接触、关联身份并固定目标位置 |
| Orient | TRACK | 维持航迹、融合新观测、评估和排序威胁 |
| Decide | TARGET | 分配任务与资源、生成方案、检查交战规则并请求人工授权 |
| Act | ENGAGE + ASSESS | 执行已授权的模拟攻击、监控执行状态并评估效果 |

`FIND` 与 `FIX` 的边界是“发现接触”与“形成可持续引用的目标实体”：只有观测到接触属于
FIND；完成多源关联、定位和身份候选固定后才进入 FIX。OODA 的 Observe 必须等 FIND 和 FIX
都完成才显示完成。

仿真与分析由 Director 同步推进。到达检查点后，Director 冻结一份因果快照并启动当前
OODA 阶段的 BPEL；在后端分析期间，仿真可以继续播放当前阶段的剩余过程，但最多推进到
下一 F2T2EA 阶段边界前。工作流没有真实完成或活动校验失败时绝不会进入下一阶段，等待过久
则在边界前暂停。前端在等待期间保持状态流连接并平滑插值地图标记，不提供独立的“提交分析”
动作，也不会在后端没有结果时显示完成。

打开 AMOS，选择“海上编队护航与要地防空”。正式链路按以下因果检查点运行：

1. `MAR-CP-PERCEPTION`：海空观测融合输入就绪。
2. `MAR-CP-ASSESS`：敌方高速艇与民用渔船识别输入就绪。
3. `MAR-CP-PLAN`：攻击方案、禁射规则和人工复核请求就绪。
4. `MAR-CP-CLOSE`：模拟攻击后的毁伤评估与渔船安全复核就绪。

前三个检查点不会自动开火。前三阶段工作流分别包含 3、3、4 个 BPEL 活动（含外层
`sequence`），最后的 Act 工作流包含 3 个活动。后端返回 `pending_review/review_required`
后，Director 会在 ENGAGE 入口暂停并等待操作员授权。AMOS 服务端仍会
执行三层校验：目标必须被后端确认为敌方、不得属于民用禁射类别、请求必须携带操作员的
明确批准。即使请求标记为批准，渔船仍会被拒绝。

## 原生剧本一验收

只检查服务、7 个不同 PID 和 Nacos 注册：

```bash
conda run -n a2a python scripts/verify.py
```

创建一个全新 run，执行四个工作流，并由当前命令的操作员显式批准一次模拟发射：

```bash
conda run -n a2a python scripts/verify.py \
  --run-scenario --authorize-fire --workflow-timeout 240
```

验收默认使用因果检查点快进：仿真引擎仍真实计算并生成各检查点的数据，但不等待检查点之间
的墙钟时间；每到一个检查点仍会等待 Commander、独立 Agent、AlgoLib 和 Azure 的真实调用
完成后才进入下一阶段。它检查四个阶段各自的 3/3/4/3 个 BPEL 活动、两类目标识别、
ENGAGE 人工授权门、武器终态和第四检查点。报告写入 `.runtime/verification-last.json`。
省略 `--authorize-fire` 时，验收会停在授权门并确认系统不会自行进入 ENGAGE；带该参数才会
完成整个剧本。

需要按界面演示相同的 32 倍速逐秒播放时，增加 `--wall-clock`：

```bash
conda run -n a2a python scripts/verify.py \
  --run-scenario --authorize-fire --workflow-timeout 240 --wall-clock
```

默认快速验收的耗时主要取决于真实 Agent 和 Azure 请求，不再包含约 175 秒的检查点间等待。
在 `--require-llm` 模式启动后，可额外传入 `--require-llm-evidence`，强制检查 TIA 的原始
LLM 规划、AlgoLib 活跃目录来源、Track Threat 的 Azure planner 模式以及零 fallback。

## 开发与提交

运行当前整合链路相关测试：

```bash
conda run -n a2a python -m pytest -q amos-platform/tests
conda run -n a2a --cwd commander python -m pytest -q \
  tests/test_commander_gateway.py \
  tests/test_bpel_workflow.py \
  -k 'not test_demo_script_runs_both_workflows'
conda run -n a2a ctest --test-dir commander/build --output-on-failure
```

上述 Commander 命令排除了原仓库的旧沙滩突击 Demo；该用例依赖当前分支未包含的
`artillery_agent`，与海上编队整合链路无关。

日常开发从整合分支创建个人分支，避免直接向共享分支强推：

```bash
git switch integration/maritime-algolib
git pull --ff-only
git switch -c <姓名>/<功能名>
```

`.env`、`.runtime/`、数据库、日志、PID、构建目录和本地模型权重已被忽略。提交前仍应运行
`git status --ignored`，确认没有使用 `git add -f` 把密钥或运行产物加入暂存区。

## 离线交付包

如果要把整套系统搬到没有网络的甲方机器上，推荐在有网的开发机上生成离线包：

```bash
python scripts/package_release_bundle.py
```

它会生成：

- 仓库源码快照
- 本地 Qwen 模型 `local_models/qwen3-1.7b`
- `a2a` Conda 环境的离线包
- Nacos / httpbin 的 Docker 镜像包
- 目标机可直接执行的 `install/` 脚本

目标机上按 `release_bundle/install/README.md` 操作即可。若只想跑本地大模型，不需要 Azure key。

## 常见问题

- Windows 一键启动时 `docker info` 失败：启动 Docker Desktop 并切换到 Linux 容器；仅在 WSL 终端运行 Docker CLI 时，还需为该发行版启用 WSL Integration。
- Docker 模式宿主端口被占用：启动前设置 `AMOS_HOST_PORT` 或 `A2A_GATEWAY_HOST_PORT`；默认分别为 `5000`、`8030`，详见 [Docker 使用说明](docs/docker.md)。
- 原生模式下 Nacos 已启动但发现不到 Agent：查看 `.runtime/logs/agent-*.log`，然后运行原生验收脚本检查角色集合。
- 原生 Azure 模式的 `--require-llm` 报密钥为空：确认 `.env` 中 `AZURE_OPENAI_API_KEY` 非空，且没有给值加错误的空格。
