# ONNX 独立离线交付方案

日期：2026-10-16。状态：设计已落实为模型 ZIP 下载接口和 Windows CPU 本地 SDK v1；使用说明见 [onnx-local-sdk.md](onnx-local-sdk.md)。二进制和前端已构建，运行验收尚未执行。下文保留设计背景。

## 后续版本基准

用户指定的基准为 `D:\a2a\A2A-Windows-x64-CPU-fixed-20261015`，在当前 Linux 环境中对应 `/mnt/d/a2a/A2A-Windows-x64-CPU-fixed-20261015`。

与最初 Windows 发布目录的 manifest 文件清单对比，修复版有 18 个修改文件、16 个新增文件。两个清单的 source_commit 都是 `cb2b6f402b43c4d346cbd16143e8fea1e5a697bd`，所以仅凭提交号无法区分版本；还需保留修复版 manifest 与 local_repairs 记录。

应用目录中有多项改动与当前原项目不同，涉及前端错误反馈、工作流相关源码及测试、Windows 构建与启动入口、外部 C++ HTTP 示例。原项目需要逐项归并这些差异后，才能作为下一次发布的构建来源。当前工作区还有此前的本地改动，归并需保留双方改动。

本次只读取修复目录，未启动其服务，也未重跑修复说明中记载的验收项目。

## 已确认的能力

- `sdk/external_cpp_client.cpp` 仍通过 HTTP 调用 `POST /run`，需要算法库服务在线。
- `app/algorithmrepo/src/server/http_server.cpp` 已提供 `GET /algorithms/{id}/{version}/{backend}/files/{relative_path}` 单文件下载。尚缺完整依赖清单、便携包交付与独立客户端运行入口。
- `app/algorithmrepo/src/runtime/onnx_runner.cpp` 的现有本地运行链路包括前处理、ONNX Runtime 推理、后处理；仅传输权重不能保留整个 JSON 输入输出约定。
- 修复版 `examples` 下有 12 个 ONNX 算法卡，其中 11 个标记为 validated，1 个为 draft 测试样例；模型文件及所引用的前后处理配置均存在。这些元数据不代表本次进行了独立运行或数值一致性验证。
- 发布包已携带 Windows ONNX Runtime 动态库，可作为独立运行包的依赖来源，但交付前仍需检查完整 DLL 依赖、版本和许可文件。

## 方案比较

| 交付方式 | 调用方负责 | 适用情况 |
| --- | --- | --- |
| 标准 ONNX 模型包 | 使用自己的 ONNX Runtime，完成前后处理和张量输入输出 | 已有模型推理集成能力 |
| 模型包 + 本地 SDK | 调用本地 DLL，传入并接收约定的 JSON | 希望保持业务输入输出格式 |
| 模型包 + 命令行程序 | 启动本地进程，交换文件或标准输入输出 | 快速演示与离线批处理 |

建议将前两种作为正式交付方式，命令行程序作为 SDK 附带工具。下载可以通过算法库、文件复制或离线介质完成；运行阶段只读取本地文件。

## 模型包约定

每个版本独立打包，所有引用使用包内相对路径：

```text
model-package/
  manifest.json              # 算法、模型与包版本，文件 SHA-256，运行要求
  model.onnx
  weights.data               # 模型引用外部权重时提供
  tensor_contract.json       # 张量名称、数据类型、形状和动态维约束
  input.schema.json
  output.schema.json
  preprocess.yaml
  postprocess.yaml
  assets/                    # 模型需要的标签、词表、归一化参数等
  examples/                  # 固定输入与预期输出、误差容限
  README.md
  LICENSES/
```

配置必须有对应的可执行实现。SDK 需要识别前后处理类型及版本；对于无法识别的配置，应明确报告不支持，不能只忽略配置后运行模型。

清单需声明 ONNX opset、IR 版本、支持的 ONNX Runtime 范围、执行设备、自定义算子依赖，以及输入单位、特征顺序、归一化约定、输出含义。外部权重文件同样纳入包清单和校验。

## 本地 SDK 设计边界

- 默认目标沿用 Windows x64 CPU，提供 C ABI 和轻量 C++ 封装，减少调用方编译器 ABI 耦合。
- 提供加载模型包、查询输入输出、执行推理、释放模型及释放输出内存的接口；内存由分配方提供对应释放函数。
- 封装包校验、JSON 校验、前后处理与 ONNX Runtime Session；Session 可复用。
- SDK 与运行时按平台单独发布，模型包按模型版本发布；多个模型共享同一份兼容运行时。
- 纯 ONNX 独立运行路径不需要算法库 HTTP 服务、注册中心、Java 或 Python 环境。存在额外依赖的模型必须在清单中明确声明。
- 仅有 Python 服务实现的算法，不能因存在算法卡就视为可导出 ONNX；需要另行评估模型计算图、前后处理、状态及服务依赖。

## 建议实施顺序与验收

1. 固化修复版 manifest，整理与源码的差异，确定后续构建来源。
2. 增加通用 ONNX 包导出能力，先覆盖现有已具备完整文件的 ONNX 包。
3. 提供 Windows CPU 本地 SDK、命令行工具及通用数值模型示例。
4. 在算法目录提供“下载模型包”“下载本地 SDK”和能力说明；不满足导出条件时说明原因。
5. 用复制到独立目录的交付文件验收：停止算法库服务、禁止网络、移除原安装目录依赖后运行；核对数值误差、错误输入、缺文件、路径迁移及批量输入。

应区分“文件存在”“ORT 能加载”“独立推理通过”“业务输出一致”四种状态。只有完成相应检查，才宣称具备对应能力。

## 官方参考

- ONNX Runtime C++ CPU 构建与 API：https://onnxruntime.ai/docs/get-started/with-cpp.html
- ONNX 外部权重格式：https://onnx.ai/onnx/repo-docs/ExternalData.html
- ONNX Runtime / ONNX 版本兼容：https://onnxruntime.ai/docs/reference/compatibility.html
