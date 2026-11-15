# Windows 原生 CPU 离线交付（第一版）

目标是把完整演示、算法管理前端、AlgoLib、智能体、模型、知识检索、Nacos 和
运行环境一起交付。甲方机器不需要 WSL、Docker、Conda、Node 或系统 Python。
当前目标为 **Windows 10/11 x64**，不承诺 Windows 7、32 位 Windows 或 ARM。

## 当前交付状态的含义

- `prepare`：源码、配置、前端和入口文件准备完成，**不是可交付运行包**。
- `assemble` / `build`：准备所有 Windows 运行文件、依赖和模型，再生成 SHA256 清单。
  缺少任何必需文件时构建失败，不给不完整目录标记为完整。
- `build-status.json` 中 `assembled=true`：文件已经组装并验证，仍需要 Windows 实机验收。
- `windows_acceptance=pending`：不能声称已在全新断网 Windows 上完成验收。

### 本次候选包的实测结果

已在本机 Windows 11 x64（系统构建 26200、32 GB 内存）的独立解压副本中完成：

- 原生安装、41 个服务启动、停止后重新启动，重复点击启动可复用现有服务。
- 47 项自检全部通过，包括两套页面 HTTP 检查、真实 Python／CPU ONNX 推理和编译后的
  C++ WinHTTP 示例调用。页面检查不等同于人工浏览器交互验收。
- 42 个算法条目注册激活；`llm_rule_explainer` 示例卡片没有随包服务，明确标为不可用。
- `coastal-joint-recon-strike` 六阶段完整仿真完成，用时约 167 秒，包含真实本地 Qwen
  业务调用、算法证据、模拟授权和人工复核。此耗时不含系统冷启动。

报告位于候选包的 `validation/`。测试时没有切断宿主机网络；虽然使用随包依赖、
本地模型和离线运行配置，仍需在干净且物理断网的甲方同配置电脑上正式试装。
Windows 10 尚未实测；Windows 7 不在本版支持范围。

当前 WSL 构建环境可交叉编译 Windows x64 的 AlgoLib，并通过 Windows 互操作调用随包
Windows Python 解析目标平台依赖。普通 Linux 可以交叉编译 C++，完整 Python 依赖组装
还需要可执行 Windows 程序的构建环境。甲方运行包本身不需要 WSL。
构建阶段验证主要 EXE/DLL 的 PE x64 标识，不会把 Linux Conda 环境或 ELF 当作 Windows 文件。

## 有网构建机

构建机需要 Git、Python 3.11、pip、PyYAML、huggingface-hub、CMake、Ninja、Node/npm。
这些是构建依赖，不需要装到甲方电脑。Windows 构建机可使用相同的 Python 构建程序，
自动下载 LLVM-MinGW 编译器，无需现场安装 Visual Studio。

```bash
python -m pip install PyYAML huggingface-hub cmake ninja tiktoken==0.7.0
python scripts/windows_native/build_bundle.py prepare \
  --output artifacts/windows-native/A2A-Windows-x64-CPU
```

构建使用固定的 Python 3.11.9、CPU PyTorch 2.6.0、ONNX Runtime 1.20.1、JRE 17、
Nacos 2.4.3 和 `scripts/windows_native/requirements.txt` 中的依赖版本。
完整依赖版本固定在 `scripts/windows_native/constraints.txt`，包括 NumPy 2.2.6。
模型 pickle 使用 NumPy 2 的内部模块，不能替换成 NumPy 1.26。
解析得到的全部 wheel 文件及 SHA256 写入 `config/python-wheels.json`，实际版本写入
`config/requirements-resolved.txt`；正式复现发行版时应保留完整 wheel 缓存。

`filterpy` 没有官方 wheel，构建阶段先生成纯 Python wheel，再解析 Windows 依赖。
所有依赖提前安装到随包 Python 的 `Lib/site-packages`。目标机器不运行 pip。

Ollama 模型必须提前下载到独立目录，不使用客户的已有模型服务。Windows 上运行：

```powershell
python scripts\windows_native\prefetch_models.py `
  --ollama 'C:\path\to\ollama.exe' `
  --models-dir 'C:\A2ABuild\ollama-models'
```

这个构建辅助程序启动临时端口 11439，只下载 `qwen3:1.7b` 和
`qwen3-embedding:0.6b`，结束后停止自己创建的服务。不会接管个人的 Ollama。

```bash
python scripts/windows_native/build_bundle.py assemble \
  --output artifacts/windows-native/A2A-Windows-x64-CPU \
  --ollama-models /path/to/ollama-models
```

`--ollama-runtime` 可指定已有的 Windows Ollama 程序目录，只复制 CPU 运行文件，
排除 CUDA、ROCm、Vulkan 和 GUI。未指定时下载固定版本的官方 Windows 压缩包。
本次实测候选包使用已安装的 Ollama 0.32.14；默认下载版本不代表经过本次相同实测。
`--hf-hub-cache` 可指定已有 Hugging Face hub 缓存，构建只复制 MiniLM 的模型目录，
不复制访问令牌；不指定时在线下载。缓存目录可通过 `--cache` 指定。

`assemble` 可以在 `prepare` 后执行。下载有缓存，但第一版的 Python 组装步骤会再次运行；
失败时应先修复明确报告的依赖问题。构建输出拒绝覆盖既有目录，旧交付物不会被删除。
不要手动删除甲方正在使用的安装目录来重建。

## 离线运行

完整目录拷贝到本地 SSD 上可写的位置，例如 `D:\A2A`。第一版要求安装路径为 ASCII
（允许空格），以避免原生 C++ 路径编码和第三方组件的不同处理方式：

1. 双击 `Install.cmd`：检查 Windows x64、内存、磁盘、必需文件、模型 blob 和文件校验和。
   必要时使用随包 VC++ Redistributable 安装程序，需要提升权限或重启时明确提示。
2. 双击 `Start.cmd`：依次启动基础组件、探测本地模型、启动算法、注册激活、启动七个
   Agent、Commander、AMOS 和内部网关，最后检查页面及真实 ONNX 推理。
3. 演示页面：`http://127.0.0.1:5000/`。
4. 算法前端：`http://127.0.0.1:5000/algolib/`。
5. C++ 算法接口：`POST http://127.0.0.1:8088/run`。
6. `SelfTest.cmd` 输出健康检查和真实 ONNX 的推理结果；`Stop.cmd` 统一停止。

不加载开发者的 `.env`，不继承云模型密钥和代理，HF/Transformers 强制离线，
Ollama 探测明确禁止拉取缺失模型。不会静默关闭 Qwen 来伪装完整演示成功。

所需端口由 `config/deployment.json` 列出。发现无关进程占用时中止；不会终止它或
误认为它是自己管理的服务。停止时校验 PID、创建时间、可执行文件三者一致。
安装/启动/停止通过文件锁串行执行。失败回滚仅停止本次新建的进程。

## 算法与验收边界

AlgoLib 使用真正的 ONNX Runtime 编译，自检要求 `usage.session_backend=onnxruntime`。
模拟 ONNX 后端不能通过验收。最低必需算法包括朴素贝叶斯 Python／ONNX、条件 GAN、
FedAvg、图关系推理和任务完成度评分，注册时必须通过各自的校验。
算法 HTTP 服务优先从 `algorithmrepo/services` 启动，读取同一算法库目录的模型与数据，
避免 Commander 副本缺少部分二进制权重。FedAvg 的两个文本参考文件按训练元数据记录的
SHA256 恢复为原始换行表示；只修改打包副本，不更改元数据或放宽校验，记录在
`config/reference-assets.json`。

其他算法的注册/校验/激活结果写入 `data/algorithm-status.json`，缺失实现的卡片不会被
冒充成可用服务，用户禁用/删除的算法也不会被重启自动恢复。

完整演示沿用现有 `TIA_USE_MOCK=1`。Qwen 规划、向量模型是真实推理；缺少权重的部分
感知能力仍为模拟。自检通过不代表所有算法、真实业务精度或完整场景均已验收。

在没有其他操作者时，可用随包 Python 手动运行：

```powershell
.\runtime\python\python.exe .\app\scripts\verify_coastal.py
```

它会创建新的仿真运行，并显式授权一次**模拟**攻击和人工复核，改变演示状态，
所以不会作为安装时默认动作。应在独立测试副本上运行并保存结果。

## 封装与交付

```bash
python scripts/windows_native/build_bundle.py seal --output /path/to/package
python scripts/windows_native/build_bundle.py zip --output /path/to/package
```

清单覆盖程序、配置、模型和静态资源；运行目录 `data/` 不参与发布压缩。
验收应使用单独副本，发布目录保持干净，不能把实测日志、检索记录或场景状态打包进去。
发布包使用 ZIP64，较大包建议用支持 ZIP64 的解压工具解压到本地 SSD。

必须在无项目缓存、无系统 Python/Node 的干净 Windows 上断网试装，再验证：
安装、启动、两套前端、C++ 调用、真实算法推理、完整演示、停止、重启和数据保留。
CPU 完整演示的速度依机器而异，应以实测记录作为交付说明。

第一版没有自动升级/卸载系统软件功能。升级前停止并备份整套目录，保留运行数据；
不修改机器级 PATH，不重置原有算法注册表或删除客户知识库。
初始化后保持安装目录位置；第一版会拒绝直接迁移已初始化的绝对路径。
