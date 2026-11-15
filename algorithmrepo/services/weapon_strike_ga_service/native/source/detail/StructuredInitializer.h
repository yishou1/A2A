#ifndef WEAPON_STRIKE_PRIVATE_STRUCTURED_INITIALIZER_H_  // 私有头文件仅服务正式求解器内部，不改变公开接口。
#define WEAPON_STRIKE_PRIVATE_STRUCTURED_INITIALIZER_H_  // 防止同一编译单元重复包含。
#include "WeaponStrikeTypes.h"  // 使用现有武器、权重和部署配置，不新增调用方参数。
#include <array>  // 保存固定维度的型号特征与网络预测。
#include <string>  // 通过现有方案提示字段解释模型未启用的原因。
#include <vector>  // 表达可变数量的型号、库存类别和方案候选。
namespace weapon_strike_native { namespace production_neural_detail {  // 隔离正式版私有实现，避免污染公开数据类。
const int kCandidateBudget = 192;  // 最多二十四个总发数、四种数量分配、两种预测模式。
const int kSeedSlots = 12;  // 最多替换十二个随机个体，原四个人工候选始终保留。
struct InitialSeed {  // 网络解码出的内部候选，不替代原 StrikePlan。
    std::vector<int> counts;  // 聚合后每个型号的选用数量，受实际库存约束。
    int mode;  // 由网络预测的攻击模式，最终仍使用原评分公式评价。
};  // 结束内部候选定义。
struct StructuredPrediction {  // 共享集合编码器和三个输出头的一次推理结果。
    std::vector<std::array<float, 20>> features;  // 每型号编码一次，不再按弹药排名截取前缀。
    std::array<float, 8> summary;  // 当前四权重与四个公开资源统计量。
    std::vector<std::vector<double>> local;  // 各型号零至真实库存的数量预测分值。
    std::vector<double> total;  // 一至全库存的总发数预测分值。
    std::vector<std::array<double, 3>> modes;  // 条件于总发数的三种模式预测分值。
};  // 结束内部预测定义。
bool SupportsStructuredModel(const std::vector<StrikeWeapon>& weapons, const StrikeParams& params, const StrikeConfig& config, std::string* reason);  // 判定模型适用范围；不支持时保留原算法。
StructuredPrediction PredictStructuredPlan(const std::vector<StrikeWeapon>& weapons, const StrikeParams& params);  // 冻结网络只读取既有公开输入。
std::vector<InitialSeed> DecodeStructuredPlan(const StructuredPrediction& prediction, int budget);  // 仅按网络分值与库存约束生成联合候选。
std::vector<InitialSeed> GenerateStructuredSeeds(const std::vector<StrikeWeapon>& weapons, const StrikeParams& params);  // 内部固定预算，不要求调用方修改配置。
} }  // 结束正式版私有命名空间。
#endif  // 结束私有头文件保护。
