#ifndef WEAPON_STRIKE_PRIVATE_STRUCTURED_IMPLEMENTATION_  // 本实现只由 WeaponStrikeSolver.cpp 包含，不能另作编译单元。
#define WEAPON_STRIKE_PRIVATE_STRUCTURED_IMPLEMENTATION_  // 防止同一翻译单元重复定义。
#include "StructuredInitializer.h"  // 引入直接预测完整方案的独立接口。
#include "WeaponStrikeEvaluator.h"  // 类型资源系数继续复用原评分器。
#include "StructuredModelWeights.h"  // 权重编译进程序，无需任何部署推理库。
#include <algorithm>  // 排序网络输出并保留确定性并列顺序。
#include <cmath>  // 构造与离线训练一致的数值特征。
#include <numeric>  // 初始化可变数量的排序索引。
#include <limits>  // 预留额外候选评分次数，防止旧统计整数溢出。
#include <stdexcept>  // 异常必须显式报告，不能静默输出非法候选。
#include <utility>  // 显式提供移动语义，避免依赖其他头文件的间接包含。
namespace weapon_strike_native { namespace production_neural_detail {  // 正式版私有命名空间不扩展公开接口。
namespace {  // 隔离单文件内部推理与解码辅助实现。
std::array<float, 4> ModelCondition(const StrikeParams& params) {  // 归一化只用于网络条件，原评分继续使用调用方原始权重。
    const double weights[] = {params.WeightHitProb(), params.WeightTime(), params.WeightResource(), params.WeightConcentration()}; double sum = 0.0;  // 保持验证版相同的读取与求和顺序。
    for (double weight : weights) { if (!std::isfinite(weight) || weight < 0.0) throw std::invalid_argument("条件权重必须有限非负"); sum += weight; }  // 拒绝无定义的相对偏好。
    if (!std::isfinite(sum) || sum <= 0.0) throw std::invalid_argument("条件权重总和必须为有限正数");  // 防止除零或求和溢出。
    std::array<float, 4> result; for (std::size_t i = 0; i < 4; ++i) result[i] = static_cast<float>(weights[i] / sum); return result;  // 数值与已验证条件完全一致。
}  // 结束私有条件归一化。
template<std::size_t In, std::size_t Out> std::array<float, Out> Dense(const std::array<float, In>& input, const float (&weights)[Out][In], const float (&bias)[Out], bool relu) {  // 原生实现可复用全连接层。
    std::array<float, Out> result;  // 不引入动态推理运行库。
    for (std::size_t o = 0; o < Out; ++o) { float value = bias[o]; for (std::size_t i = 0; i < In; ++i) value += weights[o][i] * input[i]; result[o] = relu ? (std::max)(0.0f, value) : value; }  // 与训练层保持相同布局。
    return result;  // 输出由下一层或三个预测头使用。
}  // 结束全连接层实现。
std::array<float, 6> Quantity(int count, int stock) {  // 相同数量表示用于局部数量和全局总发数。
    const float k = static_cast<float>(count);  // 明确单精度计算口径。
    return {{k / static_cast<float>((std::max)(stock, 1)), std::log1p(k) / 8.0f, static_cast<float>((std::min)(count, 32)) / 32.0f, k / 1500.0f, count == 0 ? 1.0f : 0.0f, count == stock ? 1.0f : 0.0f}};  // 不设额外发数限制。
}  // 结束数量特征。
template<std::size_t A, std::size_t B> std::array<float, A + B> Join(const std::array<float, A>& left, const std::array<float, B>& right) {  // 拼接共享编码与预测条件。
    std::array<float, A + B> result; std::copy(left.begin(), left.end(), result.begin()); std::copy(right.begin(), right.end(), result.begin() + A); return result;  // 与训练张量最后一维顺序一致。
}  // 结束固定数组拼接。
std::vector<int> Descending(const std::vector<double>& values) {  // 返回按网络分值稳定排序的数量索引。
    std::vector<int> order(values.size()); std::iota(order.begin(), order.end(), 0);  // 相同分数保持较小数量优先。
    std::stable_sort(order.begin(), order.end(), [&](int a, int b) { return values[static_cast<std::size_t>(a)] > values[static_cast<std::size_t>(b)]; }); return order;  // 不读取真实适应度。
}  // 结束数量排序。
struct ScoredSeed { InitialSeed seed; double value; };  // 网络联合分值仅用于固定预算内的候选截取。
}  // 结束内部辅助作用域。
bool SupportsStructuredModel(const std::vector<StrikeWeapon>& weapons, const StrikeParams& params, const StrikeConfig& config, std::string* reason) {  // 兼容原输入范围，只在模型验证范围内启用网络。
    if (reason) reason->clear();  // 本次判定不保留上一次调用的提示。
    const auto unsupported = [&](const char* message) { if (reason) *reason = message; return false; };  // 原求解器通过既有 Warnings 返回原因。
    if (weapons.empty() || weapons.size() > 200) return unsupported("聚合型号数超出网络验证的二百型范围");  // 原遗传算法仍可按原约束求解。
    long long ammo = 0; for (const StrikeWeapon& weapon : weapons) { if (weapon.AvailableCount() < 0) return unsupported("网络输入存在负库存"); ammo += weapon.AvailableCount(); }  // 用宽整数检查实际库存总量。
    if (ammo <= 0 || ammo > 1500) return unsupported("实际库存超出网络验证的一至一千五百发范围");  // 不把候选预算误作实际发数上限。
    const double actual[] = {params.SalvoRatio(), config.PSaturation(), config.TimeReferenceS(), config.RoundReference(), config.ConcentrationReference(), config.RippleIntervalS(), config.ModeSwitchDelayS()};  // 权重不在固定训练配置约束内。
    const double trained[] = {0.5, 0.99, 1.0, 100.0, 100.0, 0.5, 1.0};  // 与冻结模型的评分结构和时间配置保持一致。
    for (std::size_t i = 0; i < 7; ++i) if (!std::isfinite(actual[i]) || std::fabs(actual[i] - trained[i]) > 1e-12) return unsupported("混合占比、时间参数或评分参考尺度超出网络训练配置");  // 原评分仍使用调用方传入值。
    const double coefficients[] = {1.0, 1.0, 1.3, 1.5, 2.0};  // 类型零仅为旧输入兼容，其余为已确认的游戏资源系数。
    for (unsigned int type = 0; type <= 4; ++type) if (std::fabs(StrikeEvaluator::TypeResourceCoefficient(type) - coefficients[type]) > 1e-12) return unsupported("类型资源系数已改变，现有网络模型不再适用");  // 防止后续修改评分器却误用旧模型。
    const double weights[] = {params.WeightHitProb(), params.WeightTime(), params.WeightResource(), params.WeightConcentration()}; double sum = 0.0;  // 支持本次四权重任意合法变化。
    for (double weight : weights) { if (!std::isfinite(weight) || weight < 0.0) return unsupported("任务权重无法构成网络条件"); sum += weight; }  // 公开参数校验继续由原求解器负责。
    if (!std::isfinite(sum) || sum <= 0.0) return unsupported("任务权重总和无法安全归一化为网络条件");  // 不改变调用方原始评分尺度。
    const long long evaluations = static_cast<long long>(config.Population()) * (static_cast<long long>(config.Generations()) + 1);  // 原遗传评分上限还需加上网络候选。
    if (evaluations > (std::numeric_limits<int>::max)() - kCandidateBudget) return unsupported("当前搜索预算未给网络候选评分预留安全计数范围");  // 保留原公开统计整型和已有合法配置。
    return true;  // 满足已验证范围时自动启用同一冻结模型。
}  // 结束模型适用性检查。
StructuredPrediction PredictStructuredPlan(const std::vector<StrikeWeapon>& weapons, const StrikeParams& params) {  // 将整个资源集合编码后直接预测数量与模式。
    using namespace structured_model;  // 使用独立导出的监督参数。
    StructuredPrediction result; int usable = 0; int ammo = 0; double maximum = 0.0; double mean = 0.0; double minimum = 2.0;  // 汇总公开的正库存资源。
    for (const StrikeWeapon& w : weapons) {  // 零库存不影响集合池化。
        if (w.AvailableCount() < 0 || w.AvailableCount() > 1500) throw std::invalid_argument("结构化模型库存超出验证范围");  // 辅助接口也检查边界。
        ammo += w.AvailableCount(); if (w.AvailableCount() == 0) continue;  // 总发数保留真实库存。
        ++usable; maximum = (std::max)(maximum, w.HitProbability()); mean += w.HitProbability(); minimum = (std::min)(minimum, StrikeEvaluator::TypeResourceCoefficient(w.WeaponType()));  // 不读取任何标签。
    }  // 结束资源汇总。
    if (usable == 0 || weapons.size() > 200 || ammo > 1500) throw std::invalid_argument("结构化模型仅支持正库存且不超过二百型号及一千五百发");  // 防止约束解码规模无界。
    mean /= usable; const std::array<float, 4> conditioned = ModelCondition(params);  // 仅提取四个归一化条件，不改变原始任务权重。
    for (std::size_t i = 0; i < 4; ++i) result.summary[i] = conditioned[i];  // 实际评分参数仍不归一化。
    result.summary[4] = static_cast<float>(std::log1p(usable) / 6.0); result.summary[5] = static_cast<float>(std::log1p(ammo) / 8.0); result.summary[6] = static_cast<float>(maximum); result.summary[7] = static_cast<float>(mean);  // 全局公开统计。
    std::vector<std::array<float, 16>> encoded; std::array<float, 16> pooledMean = {{0}}; std::array<float, 16> pooledMax = {{0}};  // ReLU 编码非负，可用零初始化最大池化。
    for (const StrikeWeapon& w : weapons) {  // 每型号共享同一二十维编码器。
        const double p = w.HitProbability(); const double coefficient = StrikeEvaluator::TypeResourceCoefficient(w.WeaponType()); int greater = 0;  // 排名只作为输入特征，不直接决定选择。
        for (const StrikeWeapon& other : weapons) if (other.AvailableCount() > 0 && other.HitProbability() > p) ++greater;  // 相同概率共享严格排名。
        const std::array<float, 20> row = {{static_cast<float>(p), static_cast<float>((std::min)(-std::log((std::max)(1e-8, 1.0 - p)), 5.0) / 5.0), static_cast<float>(coefficient / 2.0), static_cast<float>(std::log1p(w.AvailableCount()) / 8.0),  // 概率、资源与库存特征。
            static_cast<float>(w.AvailableCount() / 1500.0), result.summary[4], result.summary[5], result.summary[6], result.summary[7], static_cast<float>(static_cast<double>(greater) / (std::max)(1, usable - 1)),  // 保持离线特征顺序。
            conditioned[0], conditioned[1], conditioned[2], conditioned[3], static_cast<float>(coefficient - minimum), static_cast<float>(maximum - p),  // 当前评分偏好直接进入型号编码。
            w.WeaponType() == 1 ? 1.0f : 0.0f, w.WeaponType() == 2 ? 1.0f : 0.0f, w.WeaponType() == 3 ? 1.0f : 0.0f, w.WeaponType() == 4 ? 1.0f : 0.0f}};  // 类别不是人为能力等级。
        result.features.push_back(row); encoded.push_back(Dense(Dense(row, kEncoder1W, kEncoder1B, true), kEncoder2W, kEncoder2B, true));  // 型号编码不依赖列表长度。
        if (w.AvailableCount() == 0) continue;  // 零库存不影响均值或最大值。
        for (std::size_t j = 0; j < 16; ++j) { pooledMean[j] += encoded.back()[j]; pooledMax[j] = (std::max)(pooledMax[j], encoded.back()[j]); }  // 集合池化保留总体和突出资源。
    }  // 结束共享编码。
    for (float& value : pooledMean) value /= static_cast<float>(usable);  // 与训练实现相同，先求和再除以正库存型号数。
    const std::array<float, 40> global = Join(Join(pooledMean, pooledMax), result.summary);  // 两种池化加八维条件组成四十维状态。
    for (std::size_t i = 0; i < weapons.size(); ++i) {  // 直接输出零至库存的数量分布。
        std::vector<double> logits; const std::array<float, 56> context = Join(encoded[i], global);  // 当前型号与整个资源集合共同决定数量偏好。
        for (int count = 0; count <= weapons[i].AvailableCount(); ++count) logits.push_back(Dense(Dense(Join(context, Quantity(count, weapons[i].AvailableCount())), kAllocation1W, kAllocation1B, true), kAllocation2W, kAllocation2B, false)[0]);  // 输出数量而非逐发排序。
        result.local.push_back(logits);  // 保持输入型号顺序以供最终映射。
    }  // 结束型号数量预测。
    for (int count = 1; count <= ammo; ++count) {  // 所有合法总数量均由网络预测，不通过原评分剪枝。
        const std::array<float, 46> context = Join(global, Quantity(count, ammo));  // 总数量是模式的条件之一。
        result.total.push_back(Dense(Dense(context, kTotal1W, kTotal1B, true), kTotal2W, kTotal2B, false)[0]);  // 预测总发数偏好。
        const std::array<float, 3> modes = Dense(Dense(context, kMode1W, kMode1B, true), kMode2W, kMode2B, false); result.modes.push_back({{modes[0], modes[1], modes[2]}});  // 攻击模式也由监督网络输出。
    }  // 结束总发数与模式预测。
    for (const std::vector<double>& local : result.local) for (double value : local) if (!std::isfinite(value)) throw std::runtime_error("数量预测出现非有限数");  // 异常模型不能污染遗传搜索。
    for (std::size_t i = 0; i < result.total.size(); ++i) { if (!std::isfinite(result.total[i])) throw std::runtime_error("总发数预测出现非有限数"); for (double value : result.modes[i]) if (!std::isfinite(value)) throw std::runtime_error("攻击模式预测出现非有限数"); }  // 全部预测头检查数值。
    return result;  // 不调用真实评分器或离线最优标签器。
}  // 结束结构化原生前向。
std::vector<InitialSeed> DecodeStructuredPlan(const StructuredPrediction& prediction, int budget) {  // 多解动态规划只最大化网络分值并满足库存。
    if (budget < 1 || budget > 192 || prediction.total.empty() || prediction.local.empty() || prediction.modes.size() != prediction.total.size()) throw std::invalid_argument("结构化解码预算或预测形状非法");  // 拒绝不完整公共辅助调用。
    std::size_t stock = 0; for (const std::vector<double>& row : prediction.local) { if (row.empty()) throw std::invalid_argument("型号数量分布为空"); stock += row.size() - 1; for (double value : row) if (!std::isfinite(value)) throw std::invalid_argument("型号预测分值非法"); }  // 验证数量类别与库存一致。
    if (stock != prediction.total.size() || stock > 1500 || prediction.local.size() > 200) throw std::invalid_argument("总发数预测范围与型号库存不一致");  // 防止辅助解码接口越界或无界分配。
    for (std::size_t i = 0; i < stock; ++i) { if (!std::isfinite(prediction.total[i])) throw std::invalid_argument("总数量预测非法"); for (double value : prediction.modes[i]) if (!std::isfinite(value)) throw std::invalid_argument("模式预测非法"); }  // 外部构造的预测也须数值合法。
    std::vector<int> totals = Descending(prediction.total); const int countChoices = (std::min)(24, (budget + 7) / 8); if (totals.size() > static_cast<std::size_t>(countChoices)) totals.resize(static_cast<std::size_t>(countChoices));  // 二十四个总数乘四种分配乘两种模式等于一百九十二预算。
    const int limit = *std::max_element(totals.begin(), totals.end()) + 1; const double negative = -1e100;  // 最大预测总数决定约束表大小。
    using Values = std::array<double, 4>; using Pointers = std::array<short, 4>;  // 每个总数保留四种不同分配。
    std::vector<Values> values(static_cast<std::size_t>(limit + 1), Values{{negative, negative, negative, negative}}); values[0][0] = 0.0;  // 唯一初始状态为零型号零发。
    std::vector<std::vector<Pointers>> chosen; std::vector<std::vector<Pointers>> parents;  // 分层保存回溯，避免大量完整数量向量复制。
    for (const std::vector<double>& logits : prediction.local) {  // 一层对应一个型号的全部合法数量。
        if (logits.empty()) throw std::invalid_argument("型号数量分布为空");  // 每型号至少应有合法零发。
        std::vector<Values> next(static_cast<std::size_t>(limit + 1), Values{{negative, negative, negative, negative}}); std::vector<Pointers> selected(static_cast<std::size_t>(limit + 1)); std::vector<Pointers> previous(static_cast<std::size_t>(limit + 1));  // 当前层独立写入。
        const int maximum = (std::min)(limit, static_cast<int>(logits.size()) - 1);  // 不超过实际库存或约束总数。
        for (int n = 0; n <= limit; ++n) {  // 各个总数量独立保留四份网络最高分组合。
            for (int k = 0; k <= (std::min)(maximum, n); ++k) for (int rank = 0; rank < 4; ++rank) {  // 按数量和父候选顺序保持稳定并列处理。
                const double candidate = values[static_cast<std::size_t>(n - k)][static_cast<std::size_t>(rank)] + logits[static_cast<std::size_t>(k)]; if (candidate <= -1e90) continue;  // 不传播不可达状态。
                for (int position = 0; position < 4; ++position) {  // 插入当前四个最佳网络分值。
                    if (candidate <= next[static_cast<std::size_t>(n)][static_cast<std::size_t>(position)]) continue;  // 相同分数保留先出现的合法组合。
                    for (int move = 3; move > position; --move) { next[static_cast<std::size_t>(n)][static_cast<std::size_t>(move)] = next[static_cast<std::size_t>(n)][static_cast<std::size_t>(move - 1)]; selected[static_cast<std::size_t>(n)][static_cast<std::size_t>(move)] = selected[static_cast<std::size_t>(n)][static_cast<std::size_t>(move - 1)]; previous[static_cast<std::size_t>(n)][static_cast<std::size_t>(move)] = previous[static_cast<std::size_t>(n)][static_cast<std::size_t>(move - 1)]; }  // 后移被超过的候选及指针。
                    next[static_cast<std::size_t>(n)][static_cast<std::size_t>(position)] = candidate; selected[static_cast<std::size_t>(n)][static_cast<std::size_t>(position)] = static_cast<short>(k); previous[static_cast<std::size_t>(n)][static_cast<std::size_t>(position)] = static_cast<short>(rank); break;  // 保存唯一转移并停止重复插入。
                }  // 结束单一转移的四优插入。
            }  // 结束当前总数的全部库存转移。
        }  // 结束当前型号的总数约束表。
        values.swap(next); chosen.push_back(std::move(selected)); parents.push_back(std::move(previous));  // 保存当前层以备最终回溯。
    }  // 结束全部型号的网络约束解码。
    std::vector<ScoredSeed> ranked;  // 真实评分在返回后才由求解器计算。
    for (int index : totals) {  // 总发数来自网络头，未用评分公式挑选。
        const int n = index + 1; const std::array<double, 3>& modeValues = prediction.modes[static_cast<std::size_t>(index)]; const std::vector<int> modes = Descending(std::vector<double>(modeValues.begin(), modeValues.end()));  // 模式也按预测取前两名。
        for (int rank = 0; rank < 4; ++rank) {  // 不可达分配不生成方案。
            if (values[static_cast<std::size_t>(n)][static_cast<std::size_t>(rank)] <= -1e90) continue;  // 过滤不存在的第四等候选。
            std::vector<int> counts(prediction.local.size(), 0); int remaining = n; int pointer = rank;  // 从目标总数恢复每型号数量。
            for (std::size_t i = prediction.local.size(); i-- > 0;) { const int k = chosen[i][static_cast<std::size_t>(remaining)][static_cast<std::size_t>(pointer)]; pointer = parents[i][static_cast<std::size_t>(remaining)][static_cast<std::size_t>(pointer)]; counts[i] = k; remaining -= k; }  // 按原型号顺序恢复合法输出。
            if (remaining != 0) throw std::runtime_error("结构化回溯未满足总发数约束");  // 解码异常不得作为有效初始方案。
            for (int place = 0; place < 2; ++place) { ScoredSeed item; item.seed.counts = counts; item.seed.mode = modes[static_cast<std::size_t>(place)] + 1; item.value = prediction.total[static_cast<std::size_t>(index)] + values[static_cast<std::size_t>(n)][static_cast<std::size_t>(rank)] + modeValues[static_cast<std::size_t>(modes[static_cast<std::size_t>(place)])]; ranked.push_back(std::move(item)); }  // 联合网络分值只影响候选预算内排序。
        }  // 结束各型号数量分配。
    }  // 结束预测总发数候选。
    std::stable_sort(ranked.begin(), ranked.end(), [](const ScoredSeed& a, const ScoredSeed& b) { return a.value > b.value; }); std::vector<InitialSeed> result;  // 不使用原目标函数给网络候选补答案。
    for (std::size_t i = 0; i < ranked.size() && i < static_cast<std::size_t>(budget); ++i) result.push_back(std::move(ranked[i].seed)); return result;  // 最终数量不超过与旧版一致的真实评价预算。
}  // 结束库存约束解码。
std::vector<InitialSeed> GenerateStructuredSeeds(const std::vector<StrikeWeapon>& weapons, const StrikeParams& params) {  // 正式版内部默认启用，不暴露实验模式参数。
    return DecodeStructuredPlan(PredictStructuredPlan(weapons, params), kCandidateBudget);  // 与验证版相同的前向及一百九十二候选预算。
}  // 结束正式版候选生成。
} }  // 结束正式版私有实现命名空间。
#endif  // 结束私有实现保护。
