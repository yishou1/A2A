# C++ 下载模型并在本地运行

SDK v1.0.0，Windows 10/11 x64 CPU，C ABI 1，ONNX Runtime 1.20.1。

## 甲方集成一次

下载并解压 `algolib-local-windows-x64.zip`。C++ 项目包含 `algolib_local.hpp`，链接
`algolib_local.lib`；将包中的全部 DLL 放到甲方 EXE 同目录。SDK 已包含 ONNX Runtime
和 Microsoft VC 运行库的 app-local DLL，无需部署 Python、Java、Nacos 或算法库服务。
包中的 `licenses/` 应随运行组件保留。只复制模型文件不足以运行。

下载地址：

```text
GET http://127.0.0.1:8088/sdk/local/windows-x64.zip
GET http://127.0.0.1:8088/algorithms/{algorithm_id}/{version}/onnx/download
GET http://127.0.0.1:8088/algorithms/{algorithm_id}/{version}/onnx/package-manifest
```

也可在算法详情页选择“下载 ONNX 模型包”和“下载 C++ 本地 SDK”。首个地址依赖服务器
设置 `ALGOLIB_LOCAL_SDK_ZIP`；整合 Windows 包已经配置此项。

## 甲方 C++ 代码

```cpp
#include "algolib_local.hpp"
#include <filesystem>
#include <iostream>

int main() {
    try {
        const std::string directory = "D:/ClientModels/my-model/1.0.0";
        if (!std::filesystem::exists(directory)) {
            // algorithm_id 换为算法目录中的真实 ONNX 算法 ID。
            algolib_local::DownloadModelPackage(
                "http://127.0.0.1:8088", "algorithm_id", "1.0.0", directory);
        }
        // 从这里开始完全本地运行，可以断开算法库与网络。
        algolib_local::LocalModel model(directory);
        // 输入是该算法 /run 请求的 inputs 字段，而不是整个请求信封。
        const std::string inputs = R"({"features":[1,2,3]})"; // 替换为该模型的合法输入
        std::cout << model.Predict(inputs) << '\n';
        // 可继续 model.Predict(next_inputs)，复用已加载的会话。
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
```

上面的模型 ID 和输入是集成位置示意，真实模型需遵守下载包的 `input.schema.json`。
`Predict()` 返回 JSON 字符串，其中 `ok`、`outputs`、`usage` 与算法库结果形式一致；
失败抛出异常。`usage.execution_location=local_process`，`network_required=false`。
不携带服务器端执行审计、调度、部署记录和 KC 功能执行注记。

`DownloadModelPackage` 自动下载、检查 ZIP/清单/文件 SHA-256、写入临时目录后发布到新目录。
目标目录已存在时拒绝覆盖。更新模型使用新的版本目录，加载成功后再由甲方程序切换。
已有缓存加载失败时会报错，不会悄悄联网重新下载。文件哈希用于完整性检查，不等同于发布者签名。

## 已编译的命令行工具

进入 SDK 解压目录：

```bat
local_model.exe download http://127.0.0.1:8088 algorithm_id 1.0.0 D:\ClientModels\model-v1
local_model.exe run D:\ClientModels\model-v1 inputs.json
```

第二条命令只读本地模型，算法库可以关闭。另提供完全离线的 ZIP 安装：

```bat
local_model.exe install downloaded-model.zip D:\ClientModels\model-v1
```

SDK 自带透明的数值直通示例，不需要服务器：

```bat
local_model.exe install numeric-identity-demo.zip D:\ClientModels\identity-demo
local_model.exe run D:\ClientModels\identity-demo inputs.json
```

该示例仅计算恒等映射：输入 `[1,2,3]` 的 `outputs.result` 应为 `[[1,2,3]]`（保留批次维）。
它是接口教学样例，不是训练所得的业务模型，也没有预注册到服务端算法目录。

## 编译与 ABI

MSVC x64 命令行可编译包中的示例，或运行 `BuildLocalExample.cmd`：

```bat
cl /nologo /EHsc /std:c++17 /O2 /MT /utf-8 local_example.cpp algolib_local.lib /Felocal_example.exe
```

`algolib_local.h` 提供 C ABI；`algolib_local.hpp` 为仅头文件的 C++ RAII 封装，不跨 DLL
传递 STL 对象。C API 返回的字符串只能用 `alm_free_string` 释放。路径和 JSON 为 UTF-8；
命令行演示推荐使用 ASCII 路径。SDK 对同一模型的推理加锁，多个调用可复用模型；销毁模型前
必须等待所有调用结束。不同模型句柄可以分别管理。

## v1 边界

- 只导出已注册且非 draft/deleted 的 ONNX CPU 包；Python HTTP 服务不能直接导出成本地模型。
- 单包最大 512 MiB、最多 4096 个文件，使用不压缩的标准 ZIP；SDK 安装器只接受本格式。
- 模型、外部权重、词表和配置需在包内；必需引用使用相对路径，拒绝目录穿越和符号链接。
- 本地执行复用项目的 ONNX JSON 前后处理实现；SDK 不会执行模型包附带的 Python、DLL 或脚本。
- 模型需要的自定义算子或尚不支持的前后处理会明确失败，不会退回模拟推理。
- SDK 下载器当前使用 HTTP，与现有本地算法库一致；不支持 HTTPS、鉴权头、断点续传或代理。
- DLL、命令行和前端已经构建；本次没有运行自动化测试或断网运行验收。
