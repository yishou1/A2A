#include <iostream>  // 将 UTF-8 JSON 结果写入标准输出，供 Python 服务读取。
#include "WeaponStrikeJson.h"  // 直接复用正式核心的请求解析与结果序列化。
int main() {  // 每次服务调用启动独立进程，隔离随机数、库存和临时文件。
    using namespace weapon_strike_native;  // 引用正式算法公开类型及可选 JSON 适配。
    try {  // 所有业务失败均返回结构化错误和非零退出码。
        StrikeConfig config;  // 先使用正式算法的部署默认配置。
        StrikeParams params;  // 接收经过原生适配校验的任务参数。
        std::vector<StrikeWeapon> weapons;  // 保存逐发输入或兼容的带库存记录。
        std::string error, target;  // 分别接收中文错误和原始目标编号。
        std::map<std::string, std::string> ignored;  // 保存适配层识别的未知参数。
        if (!jsonio::LoadConfigFile("config.json", &config, &error)) throw std::invalid_argument(error);  // 工作目录由服务创建，固定相对路径兼容中文部署目录。
        if (!jsonio::LoadRequestFile("request.json", &weapons, &params, &target, &ignored, 1, &error)) throw std::invalid_argument(error);  // 数量省略表示一发，输入全部由正式解析器检查。
        StrikeSolver solver(config);  // 构造最新结构化条件网络引导遗传求解器。
        solver.SetWeapons(weapons);  // 校验输入、按型号聚合并保存回溯映射。
        solver.SetParams(params);  // 设置本次权重、混合比例和随机种子。
        StrikePlan plan;  // 接收原接口的完整结果卡。
        if (!solver.Solve(&plan, &error)) throw std::runtime_error(error);  // 求解失败不回退旧 Python 算法或伪造结果。
        nlohmann::json result = nlohmann::json::parse(jsonio::PlanToJson(plan, false));  // 保留正式 JSON 字段。
        result["target_id"] = target;  // 目标编号仅供服务关联，不参与数学决策。
        result["warnings"] = plan.Warnings();  // 将超出网络适用范围等提示完整透传。
        result["effective_params"]["weights"]["concentration"] = plan.ParamsUsed().WeightConcentration();  // 补足服务原有四权重回显。
        result["score_breakdown"]["weights_effective"]["concentration"] = plan.ParamsUsed().WeightConcentration();  // 保留评分分解中的第四个实际权重。
        result["selected_weapons"] = nlohmann::json::object();  // 兼容算法库历史的编号计数字典。
        for (const auto& item : plan.SelectionSummary()) {  // 同一业务编号可能对应多条原始记录，必须累加。
            const std::string key = std::to_string(item.WeaponId());  // JSON 对象键使用字符串编号。
            result["selected_weapons"][key] = result["selected_weapons"].value(key, 0) + item.Count();  // 保持选择数量与真实输出逐发列表一致。
        }  // 结束原始记录选择汇总。
        std::cout << result.dump() << std::endl;  // 整个输出只有一个 JSON 对象，便于跨语言调用。
        return 0;  // 返回成功状态。
    } catch (const std::exception& error) {  // 捕获正式算法的校验和计算异常。
        std::cout << nlohmann::json({{"error", error.what()}}).dump() << std::endl;  // 返回明确错误文本而不是空方案。
        return 1;  // Python 服务据此将请求标记为失败。
    }  // 结束统一错误处理。
}  // 结束原生服务桥接入口。
