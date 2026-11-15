# 外部 C++ 调用算法库

接口是 `POST http://127.0.0.1:8088/run`，请求和响应均为 JSON。调用方无需链接 AlgoLib、Python 或 ONNX Runtime，只需能发送 HTTP 请求。

## 直接运行

1. 在软件根目录运行 `Start.cmd`，等待 Ready。
2. 双击本目录的 `TestExternalCpp.cmd`，依次调用 ONNX 和 Python 算法，查看 HTTP 状态与 JSON 结果；按任意键关闭窗口。

也可以在命令行运行：

```powershell
.\sdk\external_cpp_client.exe
.\sdk\external_cpp_client.exe 127.0.0.1 8088 .\sdk\request_onnx.json .\data\cpp-onnx-response.json
.\sdk\external_cpp_client.exe 127.0.0.1 8088 .\sdk\request_python.json .\data\cpp-python-response.json
```

参数依次为主机、端口、UTF-8 JSON 请求文件、响应保存路径。省略所有参数时使用内置的一条 ONNX 输入；提供的两个 JSON 示例均包含两条输入。保存路径的父目录需要已存在。

`external_cpp_client.exe` 可以单独复制到其他目录运行，不需要复制项目 DLL。服务端仍需处于运行状态。

当前发行版的服务只监听 `127.0.0.1`，本次验证的是**同一台电脑上的独立外部 C++ 进程**。跨电脑访问还需要另行配置服务监听地址和网络访问。

## 修改调用内容

复制一个请求 JSON，修改 `algorithm_id`、`version`、`backend_type` 和 `inputs`，再将文件路径传给客户端。各算法输入格式参见对应的 `app/algorithmrepo/examples/<算法>/1.0.0/input.schema.json`。

ONNX 示例的每行特征顺序为：`radar_activity`、`communication_intensity`、`movement_consistency`、`weapon_signature`、`proximity_score`，每个值在 0 到 1 之间。

响应需要同时检查 HTTP 状态、顶层 `ok` 和 `outputs`。失败时查看 `error`。`request_id` 和 `trace_id` 可用于关联服务端记录。

客户端退出码：`0` 表示 HTTP 2xx；`2` 表示 HTTP 错误；`1` 表示参数、文件或连接失败。示例客户端打印原始 JSON，业务程序应使用自己的 JSON 库解析 `ok` 和输出字段。

## 编译

源码为 `external_cpp_client.cpp`。本机安装 MSVC C++ 编译工具后，双击 `BuildExternalCpp.cmd`，脚本会寻找 Visual Studio 并使用 x64 环境。

也可以在 x64 Native Tools Command Prompt 中进入 sdk 目录执行：

```bat
cl /nologo /EHsc /std:c++17 /O2 /MT /utf-8 external_cpp_client.cpp /Feexternal_cpp_client.exe winhttp.lib
```

编译结果静态链接 C++ 运行库，动态依赖仅为 Windows 自带的 `WINHTTP.dll`、`KERNEL32.dll`。

## 自动复测

在根目录执行：

```powershell
.\runtime\python\python.exe -X utf8 -B .\sdk\verify_external_cpp.py
```

此脚本将 EXE 单独复制到项目目录外的临时文件夹，再验证 ONNX CPU 实际推理、Python 模型实际推理、404、422 和连接错误。它使用 Python 校验返回的 JSON；真正发送 HTTP 请求的是编译后的 C++ EXE。

报告保存在 `data/external-cpp-test.json`。示例算法使用合成参考数据训练的分类模型，本次验证用于确认外部调用链路。
