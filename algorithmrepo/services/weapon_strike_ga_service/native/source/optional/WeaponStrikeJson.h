#ifndef WEAPON_STRIKE_JSON_H_  // 仅在相关宏尚未定义时启用后续声明。
#define WEAPON_STRIKE_JSON_H_  // 定义头文件保护或当前平台的编译开关。
// ============================================================================
// 【可选层】JSON 适配（依赖 nlohmann/json 单头，3.11.3，支持 VS2017）
// ============================================================================
// 职责：
//   1) LoadRequestFile：读"信封"请求文件（与 Python 版测试用例同格式）
//      {"inputs": {"target_id":..., "weapons":[...]}, "params": {...}}
//      → 武器列表 + 任务参数；params 白名单外的键忽略并记入 ignored。
//   2) LoadConfigFile：部署配置文件（config.default.json 同格式）→ StrikeConfig。
//   3) PlanToJson：方案卡 → JSON 文本（七项输出 + 参数回显 + 统计）。
//
// 甲方可整体删除本文件与 third_party/nlohmann/，核心层照常编译；
// 甲方若惯用其它 JSON 库，只需按同样的字段约定重写本文件的三个函数。
//
// 编码约定：本适配层按 UTF-8 处理字符串（nlohmann 要求合法 UTF-8）；
// 若甲方现场传 GBK 字节，在此层的 weapons 解析处加一次 GBK→UTF-8 转换即可，
// 求解核心不受影响。
// ============================================================================

#include <fstream>  // 引入文件读写。
#include <cmath>  // 引入浮点合法性与数学运算。
#include <limits>  // 引入数值范围和非法得分哨兵。
#include <stdexcept>  // 引入标准异常。
#include <map>  // 引入型号查找和适应度缓存。
#include <sstream>  // 引入文本缓冲。
#include <string>  // 引入型号及错误文本。
#include <vector>  // 引入弹药列表和数量向量。

#include <nlohmann/json.hpp>  // 引入可选 JSON 解析与序列化依赖。

#include "WeaponStrikeSolver.h"  // 引入求解器公开声明。
#include "WeaponStrikeTypes.h"  // 引入输入、参数和结果数据类。

namespace weapon_strike_native {  // 声明隔离实现或测试辅助代码的命名空间。
namespace jsonio {  // 声明隔离实现或测试辅助代码的命名空间。

// ---- 内部工具：JSON → 结构体（含字段校验，非法抛 std::invalid_argument） ----
inline StrikeWeapon ParseWeapon(const nlohmann::json& w, int index) {  // 声明或实现接口：校验并解析一条弹药输入记录。
    const std::string no = std::to_string(index);  // 声明或计算校验并解析一条弹药输入记录所需的当前数据。
    if (!w.is_object())  // 检查校验并解析一条弹药输入记录对应的分支条件。
        throw std::invalid_argument("weapons 第 " + no + " 条必须是对象");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!w.contains("weapon_id") || !w["weapon_id"].is_number_integer() ||  // 检查校验并解析一条弹药输入记录对应的分支条件。
        (!w["weapon_id"].is_number_unsigned() && w["weapon_id"].get<long long>() < 0) ||  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
        w["weapon_id"].get<unsigned long long>() > (std::numeric_limits<unsigned int>::max)())  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
        throw std::invalid_argument("weapons 第 " + no + " 条: weapon_id 必须是非负整数");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    auto need01 = [&](const char* f) -> double {  // 更新校验并解析一条弹药输入记录所使用的当前值。
        if (!w.contains(f) || !w[f].is_number())  // 检查校验并解析一条弹药输入记录对应的分支条件。
            throw std::invalid_argument("weapons 第 " + no + " 条: 缺少数字字段 " + f);  // 以明确的异常原因拒绝非法输入或无效内部状态。
        const double v = w[f].get<double>();  // 声明或计算校验并解析一条弹药输入记录所需的当前数据。
        if (!std::isfinite(v))  // 检查数值是否有限并排除非法范围。
            throw std::invalid_argument("weapons 第 " + no + " 条: 数字字段必须为有限数 " + f);  // 以明确的异常原因拒绝非法输入或无效内部状态。
        return v;  // 数值已经处在有效区间，原样返回。
    };  // 结束当前代码块或初始化列表。
    const double p = need01("hit_probability");  // 声明或计算校验并解析一条弹药输入记录所需的当前数据。
    if (p < 0.0 || p > 1.0)  // 检查校验并解析一条弹药输入记录对应的分支条件。
        throw std::invalid_argument("weapons 第 " + no + " 条: hit_probability 必须在 [0,1]");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!w.contains("tnt_kg") || !w["tnt_kg"].is_number() ||  // 检查校验并解析一条弹药输入记录对应的分支条件。
        !std::isfinite(w["tnt_kg"].get<double>()) || w["tnt_kg"].get<double>() < 0)  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
        throw std::invalid_argument("weapons 第 " + no + " 条: tnt_kg 必须 ≥ 0 的数字");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!w.contains("precision_m") || !w["precision_m"].is_number())  // 检查校验并解析一条弹药输入记录对应的分支条件。
        throw std::invalid_argument("weapons 第 " + no + " 条: 缺少 precision_m");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    const double prec = w["precision_m"].get<double>();  // 声明或计算校验并解析一条弹药输入记录所需的当前数据。
    if (!std::isfinite(prec) || prec < 0.0 || prec > 1000.0)  // 检查数值是否有限并排除非法范围。
        throw std::invalid_argument("weapons 第 " + no + " 条: precision_m 必须在 [0,1000]");  // 以明确的异常原因拒绝非法输入或无效内部状态。

    int avail = 1;  // 逐发记录省略数量时固定贡献一发库存。
    if (w.contains("available_count")) {  // 检查校验并解析一条弹药输入记录对应的分支条件。
        if (!w["available_count"].is_number_integer() ||  // 检查校验并解析一条弹药输入记录对应的分支条件。
            (!w["available_count"].is_number_unsigned() && w["available_count"].get<long long>() < 0) ||  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
            w["available_count"].get<unsigned long long>() >= (std::numeric_limits<int>::max)())  // 更新校验并解析一条弹药输入记录所使用的当前值。
            throw std::invalid_argument("weapons 第 " + no + " 条: available_count 必须 ≥0 整数");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        avail = w["available_count"].get<int>();  // 更新各型号可用库存。
    }  // 结束当前代码块或初始化列表。
    if ((w.contains("min_range_m") && !w["min_range_m"].is_number()) ||  // 检查校验并解析一条弹药输入记录对应的分支条件。
        (w.contains("max_range_m") && !w["max_range_m"].is_number()) ||  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
        (w.contains("weapon_model") && !w["weapon_model"].is_string()))  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
        throw std::invalid_argument("射程字段必须为数字，weapon_model 必须为字符串");  // 以明确的异常原因拒绝非法输入或无效内部状态。

    StrikeWeapon weapon(  // 声明或实现接口：校验并解析一条弹药输入记录。
        static_cast<unsigned int>(w["weapon_id"].get<unsigned long long>()),  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
        p, w["tnt_kg"].get<double>(), prec,  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
        w.contains("min_range_m") && w["min_range_m"].is_number()  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
            ? w["min_range_m"].get<double>() : 0.0,  // 续接当前构造初始化或条件取值表达式。
        w.contains("max_range_m") && w["max_range_m"].is_number()  // 续接校验并解析一条弹药输入记录的参数、表达式或声明。
            ? w["max_range_m"].get<double>() : 0.0,  // 续接当前构造初始化或条件取值表达式。
        avail);  // 完成校验并解析一条弹药输入记录中的当前函数调用。
    if (w.contains("weapon_model") && w["weapon_model"].is_string())  // 检查校验并解析一条弹药输入记录对应的分支条件。
        weapon.SetWeaponModel(w["weapon_model"].get<std::string>());  // 完成校验并解析一条弹药输入记录中的当前函数调用。
    if (w.contains("weapon_type")) {  // 类型字段可选；省略时保持旧输入的基准资源惩罚。
        const nlohmann::json& type = w["weapon_type"];  // 在转为无符号整数前检查原始 JSON 类型及范围。
        if (!type.is_number_integer() ||  // 拒绝字符串、布尔值、小数及空值，避免发生隐式类型转换。
            (!type.is_number_unsigned() && type.get<long long>() < 0) ||  // 负数不能转换成合法的无符号类型编号。
            type.get<unsigned long long>() > 4u)  // 在缩窄整数之前拒绝四以上或超大编号。
            throw std::invalid_argument("weapons 第 " + no + " 条: weapon_type 必须为零至四的整数");  // 与核心的类型校验范围保持一致。
        weapon.SetWeaponType(type.get<unsigned int>());  // 解析完成后保存系统约定的无符号类型编号。
    }  // 结束可选武器类型解析。
    return weapon;  // 返回校验并解析一条弹药输入记录的处理结果。
}  // 结束当前代码块或初始化列表。

// ---- 1) 请求文件 → 武器列表 + 任务参数 ----
inline bool LoadRequestFile(const std::string& path,  // 续接读取请求并在校验成功后提交输出的参数、表达式或声明。
                            std::vector<StrikeWeapon>* weapons,  // 声明或计算武器输入列表。
                            StrikeParams* params, std::string* targetId,  // 续接读取请求并在校验成功后提交输出的参数、表达式或声明。
                            std::map<std::string, std::string>* ignored,  // 声明或计算未识别的参数项。
                            int defaultAvailableCount, std::string* error) {  // 声明或计算调用方错误消息。
    if (error) error->clear();  // 清除调用方保留的旧错误，避免成功时残留失败信息。
    (void)defaultAvailableCount;  // 保留旧签名；省略数量时不再用默认库存放大记录。
    if (!weapons) {  // 检查武器输入列表对应的分支条件。
        if (error) *error = "武器列表输出指针不能为空";  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
    std::ifstream in(path.c_str(), std::ios::binary);  // 声明或实现接口：读取请求并在校验成功后提交输出。
    if (!in) {  // 检查读取请求并在校验成功后提交输出对应的分支条件。
        if (error) *error = "无法读取请求文件: " + path;  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
    std::ostringstream buf;  // 声明或计算读取请求并在校验成功后提交输出所需的当前数据。
    buf << in.rdbuf();  // 完成读取请求并在校验成功后提交输出中的当前函数调用。
    nlohmann::json root;  // 续接读取请求并在校验成功后提交输出的参数、表达式或声明。
    try {  // 进入需要统一处理异常的操作区域。
        root = nlohmann::json::parse(buf.str());  // 更新JSON 根对象。
    } catch (const std::exception& exc) {  // 捕获校验或解析异常并交给当前错误处理分支。
        if (error) *error = std::string("请求 JSON 解析失败: ") + exc.what();  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
    try {  // 进入需要统一处理异常的操作区域。
        if (!root.is_object() || !root.contains("inputs") || !root["inputs"].is_object()) {  // 检查JSON 根对象对应的分支条件。
            if (error) *error = "请求缺少 inputs 对象";  // 调用方提供错误输出指针时，写入具体失败原因。
            return false;  // 当前操作未成功，返回失败状态。
        }  // 结束当前代码块或初始化列表。
        const nlohmann::json& inputs = root["inputs"];  // 声明或计算JSON 根对象。
        if (!inputs.contains("weapons") || !inputs["weapons"].is_array() ||  // 检查武器输入列表对应的分支条件。
            inputs["weapons"].empty()) {  // 续接读取请求并在校验成功后提交输出的参数、表达式或声明。
            if (error) *error = "inputs.weapons 必须是非空数组";  // 调用方提供错误输出指针时，写入具体失败原因。
            return false;  // 当前操作未成功，返回失败状态。
        }  // 结束当前代码块或初始化列表。

        std::vector<StrikeWeapon> parsedWeapons;  // 创建请求解析的局部武器列表，防止失败时污染上一次有效输入。
        std::vector<StrikeWeapon>* weaponsOutput = weapons;  // 保留调用方武器列表的输出位置。
        weapons = &parsedWeapons;  // 让后续解析只写入尚未提交的局部列表。
        StrikeParams parsedParams;  // 按正式默认值创建局部任务参数，再读取请求覆盖项。
        StrikeParams* paramsOutput = params;  // 保留调用方可选的任务参数输出位置。
        params = &parsedParams;  // 即使调用方不接收参数，也必须校验请求中的参数内容。
        std::string parsedTarget;  // 声明或计算读取请求并在校验成功后提交输出所需的当前数据。
        std::string* targetOutput = targetId;  // 声明或计算读取请求并在校验成功后提交输出所需的当前数据。
        if (targetId) targetId = &parsedTarget;  // 检查读取请求并在校验成功后提交输出对应的分支条件。
        std::map<std::string, std::string> parsedIgnored;  // 声明或计算读取请求并在校验成功后提交输出所需的当前数据。
        std::map<std::string, std::string>* ignoredOutput = ignored;  // 声明或计算未识别的参数项。
        if (ignored) ignored = &parsedIgnored;  // 检查未识别的参数项对应的分支条件。
        if (inputs["weapons"].size() >= static_cast<std::size_t>((std::numeric_limits<int>::max)()))  // 检查武器输入列表对应的分支条件。
            throw std::invalid_argument("输入弹药记录数量超出范围");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        for (std::size_t i = 0; i < inputs["weapons"].size(); ++i) {  // 遍历武器输入列表。
            try {  // 进入需要统一处理异常的操作区域。
                StrikeWeapon w = ParseWeapon(inputs["weapons"][i],  // 更新武器输入列表。
                                             static_cast<int>(i) + 1);  // 完成读取请求并在校验成功后提交输出中的当前函数调用。
                weapons->push_back(w);  // 把当前记录加入武器输入列表。
            } catch (const std::invalid_argument& exc) {  // 捕获校验或解析异常并交给当前错误处理分支。
                if (error) *error = exc.what();  // 调用方提供错误输出指针时，写入具体失败原因。
                return false;  // 当前操作未成功，返回失败状态。
            }  // 结束当前代码块或初始化列表。
        }  // 结束当前代码块或初始化列表。
        if (inputs.contains("target_id") && !inputs["target_id"].is_string())  // 检查读取请求并在校验成功后提交输出对应的分支条件。
            throw std::invalid_argument("target_id 必须为字符串");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (targetId && inputs.contains("target_id") && inputs["target_id"].is_string())  // 检查读取请求并在校验成功后提交输出对应的分支条件。
            *targetId = inputs["target_id"].get<std::string>();  // 更新读取请求并在校验成功后提交输出所使用的当前值。

        if (root.contains("params") && !root["params"].is_object())  // 检查任务参数、JSON 根对象对应的分支条件。
            throw std::invalid_argument("params 必须为对象");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (params) *params = StrikeParams();  // 先取默认，再应用白名单覆盖
        if (root.contains("params") && root["params"].is_object()) {  // 检查任务参数、JSON 根对象对应的分支条件。
            const nlohmann::json& pm = root["params"];  // 声明或计算任务参数、JSON 根对象。
            if (pm.contains("weights") && !pm["weights"].is_object())  // 检查四项权重对应的分支条件。
                throw std::invalid_argument("params.weights 必须为对象");  // 以明确的异常原因拒绝非法输入或无效内部状态。
            if (params && pm.contains("salvo_ratio")) {  // 检查任务参数对应的分支条件。
                if (!pm["salvo_ratio"].is_number() ||  // 检查读取请求并在校验成功后提交输出对应的分支条件。
                    pm["salvo_ratio"].get<double>() < 0.0 ||  // 续接读取请求并在校验成功后提交输出的参数、表达式或声明。
                    pm["salvo_ratio"].get<double>() > 1.0) {  // 续接读取请求并在校验成功后提交输出的参数、表达式或声明。
                    if (error) *error = "params.salvo_ratio 必须在 [0,1]";  // 调用方提供错误输出指针时，写入具体失败原因。
                    return false;  // 当前操作未成功，返回失败状态。
                }  // 结束当前代码块或初始化列表。
                params->SetSalvoRatio(pm["salvo_ratio"].get<double>());  // 完成读取请求并在校验成功后提交输出中的当前函数调用。
            }  // 结束当前代码块或初始化列表。
            if (params && pm.contains("weights") && pm["weights"].is_object()) {  // 检查任务参数、四项权重对应的分支条件。
                const nlohmann::json& w = pm["weights"];  // 声明或计算四项权重。
                double hit = params->WeightHitProb();  // 声明或计算任务参数。
                double t = params->WeightTime();  // 声明或计算任务参数。
                double r = params->WeightResource();  // 声明或计算任务参数。
                double k = params->WeightConcentration();  // 声明或计算任务参数。
                const char* weightKeys[] = {"hit_prob", "time", "resource", "concentration"};  // 设置或续接 JSON 的 hit_prob 字段。
                for (int key = 0; key < 4; ++key)  // 遍历读取请求并在校验成功后提交输出所需数据。
                    if (w.contains(weightKeys[key]) && !w[weightKeys[key]].is_number())  // 检查读取请求并在校验成功后提交输出对应的分支条件。
                        throw std::invalid_argument("评分权重必须为数字");  // 以明确的异常原因拒绝非法输入或无效内部状态。
                if (w.contains("hit_prob") && w["hit_prob"].is_number())  // 检查读取请求并在校验成功后提交输出对应的分支条件。
                    hit = w["hit_prob"].get<double>();  // 更新读取请求并在校验成功后提交输出所使用的当前值。
                if (w.contains("time") && w["time"].is_number())  // 检查读取请求并在校验成功后提交输出对应的分支条件。
                    t = w["time"].get<double>();  // 更新读取请求并在校验成功后提交输出所使用的当前值。
                if (w.contains("resource") && w["resource"].is_number())  // 检查读取请求并在校验成功后提交输出对应的分支条件。
                    r = w["resource"].get<double>();  // 更新读取请求并在校验成功后提交输出所使用的当前值。
                if (w.contains("concentration")) k = w["concentration"].get<double>();  // 检查读取请求并在校验成功后提交输出对应的分支条件。
                params->SetWeights(hit, t, r, k);  // 设置实际生效的评分权重，保留直接使用的数值口径。
            }  // 结束当前代码块或初始化列表。
            if (params && pm.contains("seed")) {  // 检查任务参数、实际随机种子对应的分支条件。
                if (!pm["seed"].is_number_integer() ||  // 检查实际随机种子对应的分支条件。
                    (pm["seed"].is_number_unsigned() && pm["seed"].get<unsigned long long>() >  // 续接读取请求并在校验成功后提交输出的参数、表达式或声明。
                     static_cast<unsigned long long>((std::numeric_limits<long long>::max)())))  // 续接读取请求并在校验成功后提交输出的参数、表达式或声明。
                    throw std::invalid_argument("seed 必须为有符号长整数范围内的整数");  // 以明确的异常原因拒绝非法输入或无效内部状态。
                params->SetSeed(pm["seed"].get<long long>());  // 设置本次使用的确定性随机种子。
            }  // 结束当前代码块或初始化列表。
            if (ignored) {  // 检查未识别的参数项对应的分支条件。
                for (nlohmann::json::const_iterator it = pm.begin(); it != pm.end(); ++it) {  // 遍历读取请求并在校验成功后提交输出所需数据。
                    if (it.key() != "salvo_ratio" && it.key() != "weights" &&  // 检查四项权重对应的分支条件。
                        it.key() != "seed") {  // 更新实际随机种子。
                        (*ignored)[it.key()] = it.value().is_string()  // 更新未识别的参数项。
                                                   ? it.value().get<std::string>()  // 续接当前构造初始化或条件取值表达式。
                                                   : it.value().dump();  // 续接当前构造初始化或条件取值表达式。
                    }  // 结束当前代码块或初始化列表。
                }  // 结束当前代码块或初始化列表。
            }  // 结束当前代码块或初始化列表。
        }  // 结束当前代码块或初始化列表。
        StrikeSolver validator{StrikeConfig()};  // 借用核心入口统一校验武器和任务参数，避免适配层遗漏边界。
        validator.SetWeapons(*weapons);  // 将武器记录交给统一的输入校验和型号聚合流程。
        if (params) validator.SetParams(*params);  // 统一验证四项权重及混合比例的范围与有限性。
        weaponsOutput->swap(parsedWeapons);  // 请求全部校验成功后才提交武器列表。
        if (paramsOutput) *paramsOutput = parsedParams;  // 调用方需要任务参数时提交已校验的局部参数。
        if (targetOutput) targetOutput->swap(parsedTarget);  // 调用方需要目标编号时提交局部解析值。
        if (ignoredOutput) ignoredOutput->swap(parsedIgnored);  // 提交本次未知参数清单，替换上一次读取结果。
        return true;  // 当前操作已成功完成。
    } catch (const std::exception& exc) {  // 捕获校验或解析异常并交给当前错误处理分支。
        if (error) *error = std::string("请求字段非法: ") + exc.what();  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
}  // 结束当前代码块或初始化列表。

// ---- 2) 部署配置文件 → StrikeConfig ----
inline bool LoadConfigFile(const std::string& path, StrikeConfig* config,  // 续接读取并校验部署配置的参数、表达式或声明。
                           std::string* error) {  // 声明或计算调用方错误消息。
    if (error) error->clear();  // 清除调用方保留的旧错误，避免成功时残留失败信息。
    if (!config) {  // 检查部署配置对应的分支条件。
        if (error) *error = "配置输出指针不能为空";  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
    std::ifstream in(path.c_str(), std::ios::binary);  // 声明或实现接口：读取并校验部署配置。
    if (!in) {  // 检查读取并校验部署配置对应的分支条件。
        if (error) *error = "无法读取配置文件: " + path;  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
    std::ostringstream buf;  // 声明或计算读取并校验部署配置所需的当前数据。
    buf << in.rdbuf();  // 完成读取并校验部署配置中的当前函数调用。
    nlohmann::json root;  // 续接读取并校验部署配置的参数、表达式或声明。
    try {  // 进入需要统一处理异常的操作区域。
        root = nlohmann::json::parse(buf.str());  // 更新JSON 根对象。
    } catch (const std::exception& exc) {  // 捕获校验或解析异常并交给当前错误处理分支。
        if (error) *error = std::string("配置 JSON 解析失败: ") + exc.what();  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
    try {  // 进入需要统一处理异常的操作区域。
        if (!root.is_object()) throw std::invalid_argument("配置根节点必须为对象");  // 检查JSON 根对象对应的分支条件。
        StrikeConfig parsed = *config;  // 以调用方当前配置为起点，在局部副本中读取覆盖项。
        StrikeConfig* configOutput = config;  // 保存调用方原配置指针，成功时再提交局部副本。
        config = &parsed;  // 后续读取只修改局部配置，失败时保持调用方原配置。
        const char* objectKeys[] = {"mode", "scoring", "defaults", "solver"};  // 设置或续接 JSON 的 mode 字段。
        for (int i = 0; i < 4; ++i)  // 遍历读取并校验部署配置所需数据。
            if (root.contains(objectKeys[i]) && !root[objectKeys[i]].is_object())  // 检查JSON 根对象对应的分支条件。
                throw std::invalid_argument("配置分组必须为对象");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        const char* numericKeys[] = {"ripple_interval_s", "mode_switch_delay_s", "p_saturation",  // 设置或续接 JSON 的 ripple_interval_s 字段。
            "reference_tnt_kg", "time_reference_s", "round_reference", "concentration_reference", "mutation"};  // 续接读取并校验部署配置的参数、表达式或声明。
        const char* numericGroups[] = {"mode", "mode", "scoring", "scoring", "scoring", "scoring", "scoring", "solver"};  // 设置或续接 JSON 的 mode 字段。
        for (int i = 0; i < 8; ++i)  // 遍历读取并校验部署配置所需数据。
            if (root.contains(numericGroups[i]) && root[numericGroups[i]].contains(numericKeys[i]) &&  // 检查JSON 根对象对应的分支条件。
                !root[numericGroups[i]][numericKeys[i]].is_number())  // 续接读取并校验部署配置的参数、表达式或声明。
                throw std::invalid_argument(std::string("配置字段必须为数字: ") + numericKeys[i]);  // 以明确的异常原因拒绝非法输入或无效内部状态。
        const char* integerKeys[] = {"population", "generations", "default_available_count"};  // 设置或续接 JSON 的 population 字段。
        const char* integerGroups[] = {"solver", "solver", "defaults"};  // 设置或续接 JSON 的 solver 字段。
        for (int i = 0; i < 3; ++i) {  // 遍历读取并校验部署配置所需数据。
            if (!root.contains(integerGroups[i]) || !root[integerGroups[i]].contains(integerKeys[i])) continue;  // 检查JSON 根对象对应的分支条件。
            const nlohmann::json& value = root[integerGroups[i]][integerKeys[i]];  // 声明或计算JSON 根对象。
            if (!value.is_number_integer() ||  // 检查读取并校验部署配置对应的分支条件。
                (!value.is_number_unsigned() && value.get<long long>() < 0) ||  // 续接读取并校验部署配置的参数、表达式或声明。
                value.get<unsigned long long>() > (std::numeric_limits<int>::max)())  // 续接读取并校验部署配置的参数、表达式或声明。
                throw std::invalid_argument(std::string("配置字段超出非负整数范围: ") + integerKeys[i]);  // 以明确的异常原因拒绝非法输入或无效内部状态。
        }  // 结束当前代码块或初始化列表。
        // 逐项安全读取（缺项保持默认）
        if (root.contains("mode") && root["mode"].is_object()) {  // 检查攻击模式、JSON 根对象对应的分支条件。
            const nlohmann::json& m = root["mode"];  // 声明或计算攻击模式、JSON 根对象。
            if (m.contains("ripple_interval_s") && m["ripple_interval_s"].is_number())  // 检查读取并校验部署配置对应的分支条件。
                config->SetRippleIntervalS(m["ripple_interval_s"].get<double>());  // 完成读取并校验部署配置中的当前函数调用。
            if (m.contains("mode_switch_delay_s") && m["mode_switch_delay_s"].is_number())  // 检查读取并校验部署配置对应的分支条件。
                config->SetModeSwitchDelayS(m["mode_switch_delay_s"].get<double>());  // 完成读取并校验部署配置中的当前函数调用。
        }  // 结束当前代码块或初始化列表。
        if (root.contains("scoring") && root["scoring"].is_object()) {  // 检查JSON 根对象对应的分支条件。
            const nlohmann::json& sc = root["scoring"];  // 声明或计算JSON 根对象。
            if (sc.contains("p_saturation") && sc["p_saturation"].is_number())  // 检查读取并校验部署配置对应的分支条件。
                config->SetPSaturation(sc["p_saturation"].get<double>());  // 完成读取并校验部署配置中的当前函数调用。
            if (sc.contains("reference_tnt_kg") && sc["reference_tnt_kg"].is_number())  // 检查读取并校验部署配置对应的分支条件。
                config->SetReferenceTntKg(sc["reference_tnt_kg"].get<double>());  // 完成读取并校验部署配置中的当前函数调用。
            if (sc.contains("time_reference_s") && sc["time_reference_s"].is_number())  // 检查读取并校验部署配置对应的分支条件。
                config->SetTimeReferenceS(sc["time_reference_s"].get<double>());  // 完成读取并校验部署配置中的当前函数调用。
            if (sc.contains("round_reference") && sc["round_reference"].is_number())  // 检查读取并校验部署配置对应的分支条件。
                config->SetRoundReference(sc["round_reference"].get<double>());  // 完成读取并校验部署配置中的当前函数调用。
            if (sc.contains("concentration_reference") && sc["concentration_reference"].is_number())  // 检查读取并校验部署配置对应的分支条件。
                config->SetConcentrationReference(sc["concentration_reference"].get<double>());  // 完成读取并校验部署配置中的当前函数调用。
        }  // 结束当前代码块或初始化列表。
        if (root.contains("defaults") && root["defaults"].is_object() &&  // 检查JSON 根对象对应的分支条件。
            root["defaults"].contains("default_available_count") &&  // 续接读取并校验部署配置的参数、表达式或声明。
            root["defaults"]["default_available_count"].is_number_integer())  // 续接读取并校验部署配置的参数、表达式或声明。
            config->SetDefaultAvailableCount(  // 续接读取并校验部署配置的参数、表达式或声明。
                root["defaults"]["default_available_count"].get<int>());  // 完成读取并校验部署配置中的当前函数调用。
        if (root.contains("solver") && root["solver"].is_object()) {  // 检查JSON 根对象对应的分支条件。
            const nlohmann::json& sv = root["solver"];  // 声明或计算JSON 根对象。
            if (sv.contains("population") && sv["population"].is_number_integer())  // 检查本代候选种群对应的分支条件。
                config->SetPopulation(sv["population"].get<int>());  // 完成读取并校验部署配置中的当前函数调用。
            if (sv.contains("generations") && sv["generations"].is_number_integer())  // 检查读取并校验部署配置对应的分支条件。
                config->SetGenerations(sv["generations"].get<int>());  // 完成读取并校验部署配置中的当前函数调用。
            if (sv.contains("mutation") && sv["mutation"].is_number())  // 检查读取并校验部署配置对应的分支条件。
                config->SetMutation(sv["mutation"].get<double>());  // 完成读取并校验部署配置中的当前函数调用。
        }  // 结束当前代码块或初始化列表。
        if (root.contains("ripple_order") && (!root["ripple_order"].is_string() ||  // 检查JSON 根对象对应的分支条件。
            (root["ripple_order"] != "by_hit_prob" && root["ripple_order"] != "input_order")))  // 更新JSON 根对象。
            throw std::invalid_argument("ripple_order 只能为 by_hit_prob 或 input_order");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (root.contains("ripple_order") && root["ripple_order"].is_string())  // 检查JSON 根对象对应的分支条件。
            config->SetRippleOrderByHitProb(root["ripple_order"].get<std::string>() ==  // 更新部署配置、JSON 根对象。
                                            "by_hit_prob");  // 完成读取并校验部署配置中的当前函数调用。
        StrikeSolver validator(*config);  // 借用求解器构造函数统一校验完整部署配置。
        *configOutput = parsed;  // 所有配置通过校验后一次性提交。
        return true;  // 当前操作已成功完成。
    } catch (const std::exception& exc) {  // 捕获校验或解析异常并交给当前错误处理分支。
        if (error) *error = std::string("配置字段非法: ") + exc.what();  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
}  // 结束当前代码块或初始化列表。

// ---- 3) 方案卡 → JSON 文本 ----
inline std::string PlanToJson(const StrikePlan& plan, bool pretty) {  // 声明或实现接口：按原结果字段生成兼容的 JSON 文本。
    nlohmann::json j;  // 续接按原结果字段生成兼容的 JSON 文本的参数、表达式或声明。
    j["target_id"] = plan.TargetId();  // 更新结果方案。
    j["weapon_count"] = plan.WeaponCount();  // 更新结果方案。
    j["mode"] = plan.Mode();  // 更新攻击模式、结果方案。
    j["mode_name"] = plan.ModeName();  // 更新结果方案。
    j["total_hit_probability"] = plan.TotalHitProbability();  // 更新结果方案。
    j["total_hit_probability_client_product"] = plan.TotalHitProbabilityClient();  // 更新结果方案。
    j["total_time_s"] = plan.TotalTimeS();  // 更新结果方案。
    j["total_tnt_kg"] = plan.TotalTntKg();  // 更新结果方案。
    j["weapon_ids"] = plan.WeaponIds();  // 更新结果方案。

    nlohmann::json summary = nlohmann::json::array();  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
    for (std::size_t i = 0; i < plan.SelectionSummary().size(); ++i) {  // 遍历结果方案。
        const StrikeSelectionSummary& s = plan.SelectionSummary()[i];  // 声明或计算结果方案。
        nlohmann::json e;  // 续接按原结果字段生成兼容的 JSON 文本的参数、表达式或声明。
        e["weapon_id"] = s.WeaponId();  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
        e["count"] = s.Count();  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
        e["hit_probability"] = s.HitProbability();  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
        e["tnt_kg"] = s.TntKg();  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
        if (!s.WeaponModel().empty()) e["weapon_model"] = s.WeaponModel();  // 检查按原结果字段生成兼容的 JSON 文本对应的分支条件。
        summary.push_back(e);  // 把当前记录加入按原结果字段生成兼容的 JSON 文本使用的列表。
    }  // 结束当前代码块或初始化列表。
    j["selection_summary"] = summary;  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
    j["score"] = plan.Score();  // 更新结果方案。
    j["score_breakdown"] = {  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
        {"hit_term", plan.ScoreBreakdown().HitTerm()},  // 设置或续接 JSON 的 hit_term 字段。
        {"time_term", plan.ScoreBreakdown().TimeTerm()},  // 设置或续接 JSON 的 time_term 字段。
        {"resource_term", plan.ScoreBreakdown().ResourceTerm()},  // 设置或续接 JSON 的 resource_term 字段。
        {"p_capped", plan.ScoreBreakdown().PCapped()},  // 设置或续接 JSON 的 p_capped 字段。
        {"weights_effective",  // 设置或续接 JSON 的 weights_effective 字段。
         {{"hit_prob", plan.ScoreBreakdown().WeightHitProb()},  // 设置或续接 JSON 的 hit_prob 字段。
          {"time", plan.ScoreBreakdown().WeightTime()},  // 设置或续接 JSON 的 time 字段。
          {"resource", plan.ScoreBreakdown().WeightResource()}}},  // 设置或续接 JSON 的 resource 字段。
    };  // 结束当前代码块或初始化列表。
    j["effective_params"] = {  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
        {"salvo_ratio", plan.ParamsUsed().SalvoRatio()},  // 设置或续接 JSON 的 salvo_ratio 字段。
        {"weights",  // 设置或续接 JSON 的 weights 字段。
         {{"hit_prob", plan.ParamsUsed().WeightHitProb()},  // 设置或续接 JSON 的 hit_prob 字段。
          {"time", plan.ParamsUsed().WeightTime()},  // 设置或续接 JSON 的 time 字段。
          {"resource", plan.ParamsUsed().WeightResource()}}},  // 设置或续接 JSON 的 resource 字段。
        {"seed", plan.ParamsUsed().Seed()},  // 设置或续接 JSON 的 seed 字段。
    };  // 结束当前代码块或初始化列表。
    j["solver_stats"] = {  // 更新按原结果字段生成兼容的 JSON 文本所使用的当前值。
        {"algorithm", "genetic_algorithm"},  // 设置或续接 JSON 的 algorithm 字段。
        {"generations", plan.Stats().Generations()},  // 设置或续接 JSON 的 generations 字段。
        {"evaluations", plan.Stats().Evaluations()},  // 设置或续接 JSON 的 evaluations 字段。
        {"population", plan.Stats().Population()},  // 设置或续接 JSON 的 population 字段。
        {"seed", plan.Stats().Seed()},  // 设置或续接 JSON 的 seed 字段。
    };  // 结束当前代码块或初始化列表。
    return pretty ? j.dump(1) : j.dump();  // 返回按原结果字段生成兼容的 JSON 文本的处理结果。
}  // 结束当前代码块或初始化列表。

}  // 结束可选 JSON 适配命名空间
}  // 结束求解器实现命名空间

#endif  // WEAPON_STRIKE_JSON_H_；结束对应的条件编译区域。
