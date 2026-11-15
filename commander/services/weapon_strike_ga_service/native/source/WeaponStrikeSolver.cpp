#include "WeaponStrikeSolver.h"  // 引入求解器公开声明。

#include <algorithm>  // 引入排序及边界操作。
#include <chrono>  // 引入时间测量和默认种子。
#include <cmath>  // 引入浮点合法性与数学运算。
#include <numeric>  // 引入数量向量求和。
#include <stdexcept>  // 引入标准异常。
#include <utility>  // 引入缓存键与成对数据。
#ifndef WEAPON_STRIKE_DISABLE_NEURAL_INITIALIZER  // 默认启用新网络；只有编译时显式定义此宏才保留纯遗传初始化。
#include "detail/StructuredInitializer.h"  // 私有候选与冻结模型声明，不改变公开头文件或调用方式。
#include "detail/StructuredInitializer.inl"  // 在本源文件内编译网络推理与解码，主工程无需增加编译单元。
#endif  // 结束网络内部实现的可选编译区域。

namespace weapon_strike_native {  // 声明隔离实现或测试辅助代码的命名空间。

namespace {  // 声明隔离实现或测试辅助代码的命名空间。

// 非法个体（一发都不选）的适应度
const double kInvalidScore = -std::numeric_limits<double>::infinity();  // 用负无穷排除非法方案，避免与数值很低的合法负分混淆。

// 数量向量 + 模式 → 记忆化键
std::pair<std::vector<int>, int> MakeKey(const std::vector<int>& counts, int mode) {  // 声明或实现接口：构造适应度缓存键。
    return std::make_pair(counts, mode);  // 数量向量和攻击模式共同确定缓存键，同一请求的参数保持固定。
}  // 结束当前代码块或初始化列表。

}  // 结束内部辅助命名空间

// ------------------------------------------------------------------
// 构造与输入设置
// ------------------------------------------------------------------

StrikeSolver::StrikeSolver(const StrikeConfig& config)  // 续接构造适应度缓存键的参数、表达式或声明。
    : m_config(config),  // 设置或初始化部署配置副本。
      m_rng(static_cast<long long>(-1)),  // 默认随机（种子由 Solve 时按参数决定）
      m_hasWeapons(false),  // 声明或续接有效库存已设置标志。
      m_statsEvalCount(0) {  // 声明或续接本次实际评估计数。
    if (!std::isfinite(m_config.RippleIntervalS()) || m_config.RippleIntervalS() <= 0.0)  // 检查数值是否有限并排除非法范围。
        throw std::invalid_argument("配置非法: 连射间隔必须 > 0");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!std::isfinite(m_config.ModeSwitchDelayS()) || m_config.ModeSwitchDelayS() < 0.0)  // 检查数值是否有限并排除非法范围。
        throw std::invalid_argument("配置非法: 模式切换延迟必须 ≥ 0");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!std::isfinite(m_config.PSaturation()) ||  // 检查数值是否有限并排除非法范围。
        m_config.PSaturation() <= 0.0 || m_config.PSaturation() > 1.0)  // 设置或初始化部署配置副本。
        throw std::invalid_argument("配置非法: 过杀阈值必须在 (0,1]");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!std::isfinite(m_config.TimeReferenceS()) || m_config.TimeReferenceS() <= 0.0)  // 检查数值是否有限并排除非法范围。
        throw std::invalid_argument("配置非法: 时间参考尺度必须为有限正数");  // 拒绝无法用于时间归一化的配置。
    if (!std::isfinite(m_config.RoundReference()) || m_config.RoundReference() <= 0.0)  // 检查数值是否有限并排除非法范围。
        throw std::invalid_argument("配置非法: 发数参考尺度必须为有限正数");  // 拒绝无法用于线性发数扣分的配置。
    if (!std::isfinite(m_config.ConcentrationReference()) ||  // 检查数值是否有限并排除非法范围。
        m_config.ConcentrationReference() <= 0.0)  // 设置或初始化部署配置副本。
        throw std::invalid_argument("配置非法: 集中惩罚参考尺度必须为有限正数");  // 拒绝无法用于集中惩罚归一化的配置。
    if (m_config.Population() < 4 || m_config.Generations() < 1)  // 检查部署配置副本对应的分支条件。
        throw std::invalid_argument("配置非法: GA 种群/代数过小");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!std::isfinite(m_config.Mutation()) || m_config.Mutation() < 0.0 ||  // 检查数值是否有限并排除非法范围。
        m_config.Mutation() > 1.0)  // 声明或续接部署配置副本。
        throw std::invalid_argument("配置非法: 变异概率必须为 [0,1] 内的有限数");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!std::isfinite(m_config.ReferenceTntKg()))  // 检查数值是否有限并排除非法范围。
        throw std::invalid_argument("配置非法: 参考当量必须为有限数");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    const long long evaluationBound = static_cast<long long>(m_config.Population()) *  // 使用宽整数预估初代及后续子代的评估次数上界。
        (static_cast<long long>(m_config.Generations()) + 1);  // 统计范围包含初代，因此总轮数是配置代数加一。
    if (evaluationBound > (std::numeric_limits<int>::max)())  // 检查构造适应度缓存键对应的分支条件。
        throw std::invalid_argument("配置非法: 种群与代数组合超出统计计数范围");  // 以明确的异常原因拒绝非法输入或无效内部状态。
}  // 结束当前代码块或初始化列表。

void StrikeSolver::SetWeapons(const std::vector<StrikeWeapon>& weapons) {  // 将武器记录交给统一的输入校验和型号聚合流程。
    // ---- 逐条校验（与 Python 侧 models.parse_weapons 同口径） ----
    if (weapons.empty())  // 检查武器输入列表对应的分支条件。
        throw std::invalid_argument("可用武器列表为空");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    long long totalAvail = 0;  // 用宽整数统计请求总库存，在转入数量向量前检查溢出。
    std::vector<StrikeWeapon> groupedWeapons;  // 暂存按型号合并后的内部决策组。
    std::vector<std::vector<std::size_t> > groupedInputIndices;  // 暂存组到原始输入行的映射。
    std::map<std::string, std::size_t> modelToGroup;  // 记录非空型号对应的内部组下标。
    for (std::size_t i = 0; i < weapons.size(); ++i) {  // 遍历武器输入列表。
        const StrikeWeapon& w = weapons[i];  // 引用当前输入记录，校验时不改动调用方数据。
        const std::string no = std::to_string(i + 1);  // 生成从一开始的输入行号，便于定位非法记录。
        if (w.WeaponType() > 4u)  // 零兼容旧输入，一至四对应已约定类型，其余编号不允许参与求解。
            throw std::invalid_argument("第 " + no + " 条: weapon_type 必须为零至四");  // 在聚合前报告错误记录，避免错误类型被首条覆盖。
        if (!std::isfinite(w.HitProbability()) ||  // 检查数值是否有限并排除非法范围。
            w.HitProbability() < 0.0 || w.HitProbability() > 1.0)  // 续接校验输入并按型号合并库存的参数、表达式或声明。
            throw std::invalid_argument("第 " + no + " 条: hit_probability 必须在 [0,1]");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (!std::isfinite(w.TntKg()) || w.TntKg() < 0.0)  // 检查数值是否有限并排除非法范围。
            throw std::invalid_argument("第 " + no + " 条: tnt_kg 必须 ≥ 0");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (!std::isfinite(w.PrecisionM()) ||  // 检查数值是否有限并排除非法范围。
            w.PrecisionM() < 0.0 || w.PrecisionM() > 1000.0)  // 续接校验输入并按型号合并库存的参数、表达式或声明。
            throw std::invalid_argument("第 " + no + " 条: precision_m 必须在 [0,1000]");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (w.AvailableCount() < 0)  // 检查校验输入并按型号合并库存对应的分支条件。
            throw std::invalid_argument("第 " + no + " 条: available_count 必须 ≥ 0");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (!std::isfinite(w.MinRangeM()) || !std::isfinite(w.MaxRangeM()) ||  // 检查数值是否有限并排除非法范围。
            w.MinRangeM() < 0.0 || w.MaxRangeM() < w.MinRangeM())  // 续接校验输入并按型号合并库存的参数、表达式或声明。
            throw std::invalid_argument("第 " + no + " 条: 射程必须为有限数且 0≤最小射程≤最大射程");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        totalAvail += w.AvailableCount();  // 将当前记录实际贡献的库存加入总库存。
        if (totalAvail >= (std::numeric_limits<int>::max)())  // 检查校验输入并按型号合并库存对应的分支条件。
            throw std::invalid_argument("总库存超出数量向量支持范围");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (!w.WeaponModel().empty() &&  // 检查校验输入并按型号合并库存对应的分支条件。
            w.WeaponModel().find_first_not_of(" \t\r\n\f\v") == std::string::npos)  // 更新校验输入并按型号合并库存所使用的当前值。
            throw std::invalid_argument("第 " + no + " 条: 武器型号不能仅含空白字符");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        std::size_t groupIndex = groupedWeapons.size();  // 默认让无型号记录各自建立独立组。
        if (!w.WeaponModel().empty()) {  // 非空型号按完整字符串精确查找已有组。
            const std::map<std::string, std::size_t>::const_iterator found =  // 声明或计算校验输入并按型号合并库存所需的当前数据。
                modelToGroup.find(w.WeaponModel());  // 查找该型号是否已在本次请求中出现。
            if (found != modelToGroup.end()) groupIndex = found->second;  // 已有型号复用对应组。
        }  // 结束当前代码块或初始化列表。
        if (groupIndex == groupedWeapons.size()) {  // 新型号或无型号记录创建一个内部组。
            groupedWeapons.push_back(w);  // 首条记录提供该组的决策属性和展示属性。
            groupedInputIndices.push_back(std::vector<std::size_t>());  // 为新组创建原始记录映射。
            if (!w.WeaponModel().empty()) modelToGroup[w.WeaponModel()] = groupIndex;  // 登记非空型号。
        } else {  // 已存在型号时仅累加库存，保留首条记录的其他属性。
            if (groupedWeapons[groupIndex].WeaponType() != w.WeaponType())  // 同型号必须使用一致类型，包括不能混用未指定与已指定类型。
                throw std::invalid_argument("型号 " + w.WeaponModel() + " 的 weapon_type 不一致");  // 防止聚合顺序改变资源系数或使库存映射失真。
            const long long mergedCount =  // 声明或计算校验输入并按型号合并库存所需的当前数据。
                static_cast<long long>(groupedWeapons[groupIndex].AvailableCount()) +  // 续接校验输入并按型号合并库存的参数、表达式或声明。
                w.AvailableCount();  // 按同型号属性一致的约定汇总库存数量。
            if (mergedCount >= (std::numeric_limits<int>::max)())  // 预留随机数量上界加一的空间。
                throw std::invalid_argument("型号 " + w.WeaponModel() + " 的可用数量超出范围");  // 以明确的异常原因拒绝非法输入或无效内部状态。
            groupedWeapons[groupIndex].SetAvailableCount(static_cast<int>(mergedCount));  // 写回组库存。
        }  // 结束当前代码块或初始化列表。
        groupedInputIndices[groupIndex].push_back(i);  // 保存该原始输入行在组内的映射位置。
    }  // 结束当前代码块或初始化列表。
    if (totalAvail == 0)  // 检查校验输入并按型号合并库存对应的分支条件。
        throw std::invalid_argument("所有武器的可用数量均为 0，无可用武器");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    m_inputWeapons = weapons;  // 保留调用方原始记录，供最终 weapon_id 输出使用。
    m_weapons.swap(groupedWeapons);  // 求解器内部改用合并后的型号组。
    m_groupInputIndices.swap(groupedInputIndices);  // 保存型号组与原始记录的映射关系。

    m_hasWeapons = true;  // 全部记录通过校验且聚合完成后，标记求解器已有可用输入。
}  // 结束当前代码块或初始化列表。

void StrikeSolver::SetParams(const StrikeParams& params) {  // 提交并校验本次生效的任务参数。
    if (!std::isfinite(params.SalvoRatio()) ||  // 检查数值是否有限并排除非法范围。
        params.SalvoRatio() < 0.0 || params.SalvoRatio() > 1.0)  // 续接校验并设置本次任务参数的参数、表达式或声明。
        throw std::invalid_argument("参数 salvo_ratio 必须在 [0,1]");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (params.WeightHitProb() < 0.0 || params.WeightTime() < 0.0 ||  // 检查任务参数对应的分支条件。
        params.WeightResource() < 0.0 || params.WeightConcentration() < 0.0)  // 续接校验并设置本次任务参数的参数、表达式或声明。
        throw std::invalid_argument("参数评分权重必须 ≥ 0");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    if (!std::isfinite(params.WeightHitProb()) ||  // 检查数值是否有限并排除非法范围。
        !std::isfinite(params.WeightTime()) ||  // 续接校验并设置本次任务参数的参数、表达式或声明。
        !std::isfinite(params.WeightResource()) ||  // 续接校验并设置本次任务参数的参数、表达式或声明。
        !std::isfinite(params.WeightConcentration()))  // 续接校验并设置本次任务参数的参数、表达式或声明。
        throw std::invalid_argument("参数评分权重必须为有限数");  // 防止 NaN 和无穷值进入评分。
    const double weightSum = params.WeightHitProb() + params.WeightTime() +  // 声明或计算任务参数。
        params.WeightResource() + params.WeightConcentration();  // 完成校验并设置本次任务参数中的当前函数调用。
    if (!std::isfinite(weightSum) || weightSum <= 0.0)  // 检查数值是否有限并排除非法范围。
        throw std::invalid_argument("参数评分权重总和必须大于 0");  // 保证评分至少包含一项有效指标。
    m_params = params;  // 保存已经通过比例、权重范围及有限性校验的任务参数。
}  // 结束当前代码块或初始化列表。

// ------------------------------------------------------------------
// 模式相关的小工具
// ------------------------------------------------------------------

void StrikeSolver::SplitMixed(int n, int* n1, int* n2) const {  // 声明或实现接口：按占比拆分混合模式的两段发数。
    int a = static_cast<int>(n * m_params.SalvoRatio() + 0.5);  // 按非负数四舍五入规则计算混合模式中的齐射发数。
    a = (std::max)(0, (std::min)(n, a));  // 将齐射发数钳制在零到总发数之间。
    *n1 = a;  // 通过输出指针返回齐射部分发数。
    *n2 = n - a;  // 剩余发数归入混合模式的连射部分。
}  // 结束当前代码块或初始化列表。

void StrikeSolver::OrderRounds(std::vector<const StrikeWeapon*>& rounds) const {  // 声明或实现接口：按配置确定原始弹药的输出顺序。
    std::stable_sort(rounds.begin(), rounds.end());  // 指针都来自同一原始向量，先按地址恢复原始输入顺序。
    if (!m_config.RippleOrderByHitProb()) return;  // 输入顺序策略：不排
    std::stable_sort(rounds.begin(), rounds.end(),  // 执行稳定排序，保留比较器无法区分的记录顺序。
                     [](const StrikeWeapon* a, const StrikeWeapon* b) {  // 续接按配置确定原始弹药的输出顺序的参数、表达式或声明。
                         if (a->HitProbability() != b->HitProbability())  // 检查按配置确定原始弹药的输出顺序对应的分支条件。
                             return a->HitProbability() > b->HitProbability();  // 返回按配置确定原始弹药的输出顺序的处理结果。
                         return a->WeaponId() < b->WeaponId();  // 同概率按编号稳定
                     });  // 结束当前代码块或初始化列表。
}  // 结束当前代码块或初始化列表。

void StrikeSolver::BuildRounds(const std::vector<int>& counts,  // 续接将型号数量向量展开为组属性引用的参数、表达式或声明。
                               std::vector<const StrikeWeapon*>* rounds) const {  // 声明或计算逐发属性引用。
    rounds->clear();  // 清空上一方案的弹药引用，重新构造本次方案。
    for (std::size_t i = 0; i < counts.size() && i < m_weapons.size(); ++i)  // 遍历按型号聚合后的决策数据。
        for (int k = 0; k < counts[i]; ++k)  // 遍历各型号所选数量。
            rounds->push_back(&m_weapons[i]);  // 按所选数量重复引用组代表记录；评分阶段不需要复制弹药对象。
}  // 结束当前代码块或初始化列表。

void StrikeSolver::BuildOriginalRounds(  // 声明或实现接口：将选用数量映射回实际原始记录。
    const std::vector<int>& counts,  // 声明或计算各型号所选数量。
    std::vector<const StrikeWeapon*>* rounds) const {  // 声明或计算逐发属性引用。
    rounds->clear();  // 清空上一方案的弹药引用，重新构造本次方案。
    for (std::size_t group = 0; group < counts.size() &&  // 逐个处理数量向量中的型号组。
         group < m_groupInputIndices.size(); ++group) {  // 声明或续接组到原始记录下标的映射。
        int remaining = counts[group];  // 记录该型号组尚未映射到原始记录的选用数量。
        for (std::size_t member = 0; member < m_groupInputIndices[group].size() &&  // 按输入顺序分配组内弹药。
             remaining > 0; ++member) {  // 续接将选用数量映射回实际原始记录的参数、表达式或声明。
            const std::size_t inputIndex = m_groupInputIndices[group][member];  // 取得该组的一条原始输入记录下标。
            const StrikeWeapon& input = m_inputWeapons[inputIndex];  // 读取原始记录及其业务 weapon_id。
            const int take = (std::min)(remaining, input.AvailableCount());  // 单条旧式库存记录最多贡献其可用数量。
            for (int round = 0; round < take; ++round) {  // 保持旧式库存记录的重复 weapon_id 输出语义。
                rounds->push_back(&input);  // 将实际来源记录加入结果序列。
            }  // 结束当前代码块或初始化列表。
            remaining -= take;  // 扣除已从该原始记录映射出的弹药数量。
        }  // 结束当前代码块或初始化列表。
        if (remaining != 0) {  // 映射数量不足代表内部库存约束被破坏。
            throw std::logic_error("聚合库存无法映射回原始武器记录");  // 阻止返回不完整或超库存的结果。
        }  // 结束当前代码块或初始化列表。
    }  // 结束当前代码块或初始化列表。
}  // 结束当前代码块或初始化列表。

// ------------------------------------------------------------------
// 适应度（带记忆化；n=0 记非法低分）
// ------------------------------------------------------------------

double StrikeSolver::Fitness(const std::vector<int>& counts, int mode) {  // 声明或实现接口：校验并计算带缓存的候选适应度。
    if (counts.size() != m_weapons.size() || mode < kStrikeSalvo || mode > kStrikeMixed)  // 先验证数量向量维度和模式编号，拒绝无法解释的个体。
        return kInvalidScore;  // 返回负无穷适应度，使非法个体不能优于任何合法方案。
    for (std::size_t i = 0; i < counts.size(); ++i)  // 遍历各型号所选数量。
        if (counts[i] < 0 || counts[i] > m_weapons[i].AvailableCount())  // 所选数量必须非负且不能超过该型号的实际库存。
            return kInvalidScore;  // 返回负无穷适应度，使非法个体不能优于任何合法方案。
    const std::pair<std::vector<int>, int> key = MakeKey(counts, mode);  // 使用完整数量向量及模式查询本次请求的适应度缓存。
    const std::map<std::pair<std::vector<int>, int>, double>::const_iterator it =  // 准备接收缓存查找结果的只读迭代器。
        m_memo.find(key);  // 查找该数量向量和模式是否已经评估。
    if (it != m_memo.end()) return it->second;  // 已评估的个体直接返回缓存分数，不重复增加评估计数。

    int n = 0;  // 将候选总发数初始化为零。
    for (std::size_t i = 0; i < counts.size(); ++i) n += counts[i];  // 累加各型号所选数量得到候选总发数。

    double score = kInvalidScore;  // 空方案默认无效，只有非空合法方案才写入实际评分。
    if (n > 0) {  // 仅对至少选择一发弹药的方案计算有效评分。
        std::vector<const StrikeWeapon*> rounds;  // 声明或计算逐发属性引用。
        BuildRounds(counts, &rounds);  // 把组数量向量转换成指标计算所需的逐发属性引用。
        const double t = StrikeEvaluator::TotalTime(  // 使用当前模式和总发数计算首发至末发释放时间。
            n, mode, m_params.SalvoRatio(), m_config);  // 声明或续接任务参数副本、部署配置副本。
        const double refTnt = ReferenceTnt(m_weapons, m_config);  // 读取旧资源展示指标的参考当量；新评分不使用该展示指标。
        const StrikeMetrics metrics =  // 准备接收命中概率、时间、当量等量化指标。
            StrikeEvaluator::Evaluate(rounds, t, refTnt, m_config);  // 按组代表属性计算本候选的量化指标。
        const StrikeScoreParts parts = StrikeEvaluator::ScorePlan(  // 计算四项公式的贡献及综合分数。
            metrics, m_params.WeightHitProb(), m_params.WeightTime(),  // 传入量化指标及直接使用的命中和时间权重。
            m_params.WeightResource(), m_params.WeightConcentration(),  // 传入发数惩罚及集中惩罚的两个权重。
            m_config.PSaturation(), mode, m_params.SalvoRatio(),  // 传入饱和点、候选模式和混合占比。
            m_config.TimeReferenceS(), m_config.RoundReference(),  // 传入固定时间参考尺度和发数参考尺度。
            m_config.ConcentrationReference());  // 搜索适应度使用与最终结果一致的四项评分。
        score = parts.Score();  // 把四项贡献的合计值作为该个体的适应度。
    }  // 结束当前代码块或初始化列表。

    m_memo[key] = score;  // 缓存本次数量向量和模式的评分，供后续重复个体复用。
    ++m_statsEvalCount;  // 仅对真正执行过的评估增加一次统计计数。
    return score;  // 返回合法综合分数，或空方案对应的负无穷。
}  // 结束当前代码块或初始化列表。

// ------------------------------------------------------------------
// 求解主流程
// ------------------------------------------------------------------

bool StrikeSolver::Solve(StrikePlan* plan, std::string* error) {  // 声明或实现接口：执行遗传搜索并组装结果。
    if (error) error->clear();  // 清除调用方保留的旧错误，避免成功时残留失败信息。
    if (!plan) {  // 输出方案指针为空时不能写结果，应返回明确失败。
        if (error) *error = "输出方案指针不能为空";  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。
    if (!m_hasWeapons) {  // 求解前必须已经通过武器输入校验。
        if (error) *error = "未设置武器列表（先调用 SetWeapons）";  // 调用方提供错误输出指针时，写入具体失败原因。
        return false;  // 当前操作未成功，返回失败状态。
    }  // 结束当前代码块或初始化列表。

    try {  // 将数值计算或解码异常转换为既有布尔失败接口。
        StrikePlan candidatePlan;  // 先在局部结果中组装，失败时保留调用方上一次有效结果。
        StrikePlan* callerPlan = plan;  // 保存调用方结果位置以便最后一次性提交。
        plan = &candidatePlan;  // 后续结果字段仅写入局部候选方案。
        const int nTypes = static_cast<int>(m_weapons.size());  // 搜索维数取内部聚合型号数，不取原始逐发记录数。
        std::vector<int> avail(nTypes);  // 为每个内部型号准备库存上界。
        for (int i = 0; i < nTypes; ++i) avail[i] = m_weapons[i].AvailableCount();  // 从聚合结果复制每型库存，后续交叉和变异均受其约束。
        std::vector<int> usable;  // 保存正库存型号下标，供启发式和空方案补发选择。
        for (int i = 0; i < nTypes; ++i)  // 遍历执行遗传搜索并组装结果所需数据。
            if (avail[i] > 0) usable.push_back(i);  // 只有库存大于零的型号才进入补发候选集合。
        if (usable.empty()) {  // 没有正库存型号时不能生成合法非空方案。
            if (error) *error = "没有正库存型号可供选择";  // 调用方提供错误输出指针时，写入具体失败原因。
            return false;  // 当前操作未成功，返回失败状态。
        }  // 结束当前代码块或初始化列表。

        // ---- 随机种子：参数 ≥0 用参数（可复现），<0 用系统时间 ----
        long long seed = m_params.Seed();  // 优先读取调用方指定的可复现随机种子。
        if (seed < 0) {  // 只有负种子才根据当前系统时间生成本次实际种子。
            seed = static_cast<long long>(  // 把系统时钟的毫秒计数转换为随机种子整数。
                std::chrono::duration_cast<std::chrono::milliseconds>(  // 将系统时钟持续时间转换为毫秒单位。
                    std::chrono::system_clock::now().time_since_epoch()).count());  // 读取当前时间相对于时钟纪元的毫秒计数。
        }  // 结束当前代码块或初始化列表。
        m_rng.SetSeed(seed);  // 设置本次使用的确定性随机种子。

        // ---- 适应度上下文复位 ----
        m_memo.clear();  // 清空数量向量及模式的适应度缓存。
        m_statsEvalCount = 0;  // 每次求解独立统计实际评估次数。

        // ---- 初始种群：随机个体 + 启发式个体（加速收敛） ----
        std::vector<Individual> population;  // 创建本次遗传搜索的候选种群容器。
        population.reserve(static_cast<std::size_t>(m_config.Population()));  // 预留容器容量，减少当前流程中的重复分配。

        int bestP = usable.front(), bestTnt = usable.front();  // 启发式仅在正库存型号中选择。
        for (std::size_t u = 0; u < usable.size(); ++u) {  // 遍历正库存型号集合。
            const int i = usable[u];  // 当前启发式只比较确实有库存的型号。
            if (m_weapons[i].HitProbability() >  // 比较当前正库存型号与已知最高命中型号的单发概率。
                m_weapons[bestP].HitProbability()) bestP = i;  // 发现更高单发命中概率时更新启发式型号。
            if (m_weapons[i].TntKg() > m_weapons[bestTnt].TntKg()) bestTnt = i;  // 保留原有最大当量启发式，但不把当量额外计入新评分。
        }  // 结束当前代码块或初始化列表。
        // 启发式 1/2：命中最高型上放 min(可用,6) 发，混合/齐射
        {  // 开始当前局部代码块。
            std::vector<int> c(nTypes, 0);  // 新建全零数量向量，随后只填入指定启发式型号。
            c[bestP] = (std::min)(avail[bestP], 6);  // 从最高命中型号中取不超过六发且不超库存的初始方案。
            population.push_back(Individual(c, kStrikeMixed));  // 把该数量向量以混合模式加入初始种群。
            population.push_back(Individual(c, kStrikeSalvo));  // 把该数量向量以齐射模式加入初始种群。
        }  // 结束当前代码块或初始化列表。
        // 启发式 3：命中最高型 1 发齐射（最省方案作为保底）
        {  // 开始当前局部代码块。
            std::vector<int> c(nTypes, 0);  // 新建全零数量向量，随后只填入指定启发式型号。
            c[bestP] = 1;  // 从正库存的最高命中型号中取一发作为节省弹药的初始方案。
            population.push_back(Individual(c, kStrikeSalvo));  // 把该数量向量以齐射模式加入初始种群。
        }  // 结束当前代码块或初始化列表。
        // 启发式 4：当量最大型全上连射
        {  // 开始当前局部代码块。
            std::vector<int> c(nTypes, 0);  // 新建全零数量向量，随后只填入指定启发式型号。
            c[bestTnt] = avail[bestTnt];  // 原最大当量启发式采用该型号库存上界，不允许超库存。
            population.push_back(Individual(c, kStrikeRipple));  // 把该数量向量以连射模式加入初始种群。
        }  // 结束当前代码块或初始化列表。
        // 其余：随机个体（一发都不选的补一发）
        while (static_cast<int>(population.size()) < m_config.Population()) {  // 补充随机个体，直到达到配置的初始种群规模。
            std::vector<int> c(nTypes);  // 为当前随机个体或交叉子代准备各型号数量。
            for (int i = 0; i < nTypes; ++i)  // 遍历执行遗传搜索并组装结果所需数据。
                c[i] = m_rng.NextInt(avail[i] + 1);  // 在零到当前型号库存之间均匀抽取该基因数量。
            if (std::accumulate(c.begin(), c.end(), 0) == 0)  // 随机数量向量全零时必须从正库存集合补充一发。
                c[usable[m_rng.NextInt(static_cast<int>(usable.size()))]] = 1;  // 随机选择一个正库存型号补一发，不触碰零库存型号。
            population.push_back(Individual(c, m_rng.NextInt(3) + 1));  // 为随机数量向量抽取三种合法攻击模式之一。
        }  // 结束当前代码块或初始化列表。

        std::string initializerWarning;  // 使用已有提示字段说明网络未启用的原因，不新增结果字段。
#ifndef WEAPON_STRIKE_DISABLE_NEURAL_INITIALIZER  // 旧调用默认执行已验证的网络引导初始化。
        const int seedSlots = (std::min)(production_neural_detail::kSeedSlots, m_config.Population() - 4);  // 保留原四个人工候选和其余随机个体。
        if (seedSlots <= 0) {  // 种群只有四个人工候选时不能额外替换它们。
            initializerWarning = "未启用网络初始化：当前种群没有可替换的随机个体，本次沿用原遗传搜索";  // 通过既有方案提示返回回退信息。
        } else if (production_neural_detail::SupportsStructuredModel(m_weapons, m_params, m_config, &initializerWarning)) {  // 合法权重变化不会使网络停用。
            const std::vector<production_neural_detail::InitialSeed> seeds = production_neural_detail::GenerateStructuredSeeds(m_weapons, m_params);  // 直接预测总发数、各型号数量和模式，最多生成一百九十二个联合候选。
            std::vector<Individual> ranked; ranked.reserve(seeds.size());  // 网络输出仍必须接受原真实适应度评分。
            for (const auto& candidate : seeds) ranked.push_back(Individual(candidate.counts, candidate.mode, Fitness(candidate.counts, candidate.mode)));  // 新增评分计入原缓存与原统计字段。
            std::stable_sort(ranked.begin(), ranked.end(), [this](const Individual& left, const Individual& right) { return IsBetter(left, right); });  // 沿用原综合评分与同分决策规则。
            const int inserted = (std::min)(seedSlots, static_cast<int>(ranked.size()));  // 保持种群大小及后续遗传参数不变。
            for (int i = 0; i < inserted; ++i) population[population.size() - 1 - static_cast<std::size_t>(i)] = ranked[static_cast<std::size_t>(i)];  // 与验证版相同，仅替换尾部随机候选。
            if (inserted == 0) initializerWarning = "未启用网络初始化：没有生成可注入的合法候选，本次沿用原遗传搜索";  // 异常空候选不应被误认为网络已生效。
        } else {  // 超过模型验证范围时保留原种群、原评分和原随机序列。
            initializerWarning = "未启用网络初始化：" + initializerWarning + "，本次沿用原遗传搜索";  // 不拒绝原算法可以处理的既有输入。
        }  // 结束可回退的网络候选注入。
#endif  // 结束网络引导初始化；宏关闭时完全沿用原种群。

        // ---- 进化主循环：原选择、交叉、变异及停止规则保持不变 ----
        Individual best = population.front();  // 先以第一个合法初始个体保存当前最优候选。
        best.score = Fitness(best.counts, best.mode);  // 计算初始最优候选的适应度，后续优于它的个体会替换它。
        for (int gen = 0; gen <= m_config.Generations(); ++gen) {  // 评估初代以及指定轮次产生的每一代子代，包含末代。
            // 评估当前代
            for (std::size_t i = 0; i < population.size(); ++i)  // 遍历本代候选种群。
                population[i].score = Fitness(population[i].counts, population[i].mode);  // 按库存约束及四项公式更新该候选的适应度。

            // 按得分降序（稳定排序保持并列个体间的相对次序）
            std::stable_sort(population.begin(), population.end(),  // 执行稳定排序，保留比较器无法区分的记录顺序。
                [this](const Individual& a, const Individual& b) { return IsBetter(a, b); });  // 排序、锦标赛和全局最优更新共用同一套比较规则。

            if (IsBetter(population.front(), best)) {  // 本代最优候选若按统一规则更优，则更新全局最优。
                best = population.front();  // 保存本代最优个体的完整数量向量、模式和评分。
                best.counts = population.front().counts;  // 显式拷贝，防引用失效
            }  // 结束当前代码块或初始化列表。
            if (gen == m_config.Generations()) break;  // 初代及全部指定轮次的子代均已评估。

            // ---- 下一代：精英 2 名 + 遗传算子 ----
            std::vector<Individual> next;  // 创建用于接收精英及交叉子代的下一代容器。
            next.reserve(static_cast<std::size_t>(m_config.Population()));  // 预留容器容量，减少当前流程中的重复分配。
            next.push_back(population[0]);  // 将最优精英直接带入下一代，避免丢失已找到的优解。
            if (population.size() > 1) next.push_back(population[1]);  // 将第二名精英也直接带入下一代。

            while (static_cast<int>(next.size()) < m_config.Population()) {  // 不断产生子代，直至下一代达到配置的种群数量。
                const Individual p1 = Tournament(population, m_rng);  // 通过三元锦标赛选择第一个父代。
                const Individual p2 = Tournament(population, m_rng);  // 独立选择第二个父代，允许重复以保持原遗传策略。
                // 均匀交叉：数量向量逐基因 50% 取自任一父代；模式随机继承
                std::vector<int> c(nTypes);  // 为当前随机个体或交叉子代准备各型号数量。
                for (int i = 0; i < nTypes; ++i)  // 遍历执行遗传搜索并组装结果所需数据。
                    c[i] = (m_rng.NextInt(2) == 0) ? p1.counts[i] : p2.counts[i];  // 每个型号数量基因以一半概率继承任一父代的合法数量。
                int m = (m_rng.NextInt(2) == 0) ? p1.mode : p2.mode;  // 攻击模式以相等概率继承任一父代。
                // 变异：触发时一个数量基因 ±1（边界内），模式 30% 概率翻转
                if (m_rng.NextBool(m_config.Mutation())) {  // 根据部署配置的变异概率决定是否执行数量和模式变异。
                    const int gi = m_rng.NextInt(nTypes);  // 随机选择一个型号数量基因作为变异位置。
                    c[gi] = (std::max)(0, (std::min)(avail[gi], c[gi] + (m_rng.NextInt(2) == 0 ? 1 : -1)));  // 数量增减一发后钳制到零与库存之间。
                    if (m_rng.NextBool(0.3)) m = m_rng.NextInt(3) + 1;  // 触发变异后，再以三成概率重新选择攻击模式。
                }  // 结束当前代码块或初始化列表。
                int total = 0;  // 准备计算当前子代的总发数，检查是否退化为空方案。
                for (int i = 0; i < nTypes; ++i) total += c[i];  // 累加当前子代每个型号的数量。
                if (total == 0)  // 交叉变异后的子代为空时必须补入一发合法弹药。
                    c[usable[m_rng.NextInt(static_cast<int>(usable.size()))]] = 1;  // 随机选择一个正库存型号补一发，不触碰零库存型号。
                next.push_back(Individual(c, m));  // 将数量向量及模式写入下一代，适应度在下一轮统一计算。
            }  // 结束当前代码块或初始化列表。
            population.swap(next);  // 让已组建的下一代成为当前种群，旧容器随后自动释放。
        }  // 结束当前代码块或初始化列表。

        // ---- 组装结果卡 ----
        std::vector<const StrikeWeapon*> ordered;  // 声明或计算最终弹药输出顺序。
        {  // 开始当前局部代码块。
            const std::vector<int> bestCounts = best.counts;  // 复制最优数量向量，供原始弹药记录映射使用。
            BuildOriginalRounds(bestCounts, &ordered);  // 从各组对应的原始记录中按库存顺序取出实际弹药。
            OrderRounds(ordered);  // 应用配置规定的原输入顺序或命中概率排序策略。
        }  // 结束当前代码块或初始化列表。

        int n1 = 0, n2 = 0;  // 准备接收混合模式中齐射部分及连射部分发数。
        int n = static_cast<int>(ordered.size());  // 以完成原始记录映射的实际弹药条数作为输出总发数。
        StrikeSolver::SplitMixed(n, &n1, &n2);  // 按当前混合占比计算两段数量，供退化模式归一使用。
        int effectiveMode = best.mode;  // 先保留搜索所得模式，后续将空段混合模式归为纯模式。
        double totalTime = StrikeEvaluator::TotalTime(n, best.mode, m_params.SalvoRatio(), m_config);  // 复用与搜索阶段一致的释放时间计算函数。
        if (best.mode == kStrikeMixed) {  // 只有混合模式可能需要将空段退化为纯模式。
            if (n2 == 0) { effectiveMode = kStrikeSalvo; totalTime = 0.0; }  // 连射部分为空时返回纯齐射，释放持续时间为零。
            else if (n1 == 0) { effectiveMode = kStrikeRipple;  // 齐射部分为空时返回纯连射，不产生模式切换延迟。
                totalTime = static_cast<double>(n - 1) * m_config.RippleIntervalS(); }  // 纯连射时间仅由发数减一和释放间隔决定。
        }  // 结束当前代码块或初始化列表。

        const double refTnt = ReferenceTnt(m_weapons, m_config);  // 读取旧资源展示指标的参考当量；新评分不使用该展示指标。
        std::vector<const StrikeWeapon*> decisionRounds;  // 最终指标继续使用组代表属性，以保持与候选适应度完全一致。
        BuildRounds(best.counts, &decisionRounds);  // 保持组属性取首条的约定，并与适应度使用相同的乘积顺序。
        const StrikeMetrics metrics =  // 准备接收命中概率、时间、当量等量化指标。
            StrikeEvaluator::Evaluate(decisionRounds, totalTime, refTnt, m_config);  // 按搜索时的同一属性和乘积顺序重算最终指标。
        const StrikeScoreParts parts = StrikeEvaluator::ScorePlan(  // 计算四项公式的贡献及综合分数。
            metrics, m_params.WeightHitProb(), m_params.WeightTime(),  // 传入量化指标及直接使用的命中和时间权重。
            m_params.WeightResource(), m_params.WeightConcentration(),  // 传入发数惩罚及集中惩罚的两个权重。
            m_config.PSaturation(), effectiveMode, m_params.SalvoRatio(),  // 用退化归一后的实际模式计算最终评分。
            m_config.TimeReferenceS(), m_config.RoundReference(),  // 传入固定时间参考尺度和发数参考尺度。
            m_config.ConcentrationReference());  // 最终结果复用四项评分公式和已归一化的模式。

        plan->m_targetId.clear();  // 清空目标业务编号。
        plan->m_weaponCount = n;  // 设置或初始化所选总发数。
        plan->m_mode = effectiveMode;  // 设置或初始化攻击模式编号。
        plan->m_modeName = ModeName(effectiveMode);  // 设置或初始化攻击模式中文名称。
        plan->m_totalHitProbability = metrics.PHit();  // 设置或初始化独立事件口径总命中概率。
        plan->m_totalHitProbabilityClient = metrics.PHitClient();  // 设置或初始化保留的单发概率累乘对照值。
        plan->m_totalTimeS = totalTime;  // 设置或初始化首发至末发的释放时间。
        plan->m_totalTntKg = metrics.TotalTntKg();  // 设置或初始化所选总当量。
        plan->m_weaponIds.clear();  // 清空映射回原始输入的逐发业务编号。
        for (std::size_t i = 0; i < ordered.size(); ++i)  // 遍历最终弹药输出顺序。
            plan->m_weaponIds.push_back(ordered[i]->WeaponId());  // 把当前记录加入映射回原始输入的逐发业务编号。
        plan->m_selectionSummary.clear();  // 清空按型号汇总的选择明细。
        for (int i = 0; i < nTypes; ++i) {  // 遍历执行遗传搜索并组装结果所需数据。
            if (best.counts[i] > 0)  // 检查各型号所选数量、当前最佳个体对应的分支条件。
                plan->m_selectionSummary.push_back(StrikeSelectionSummary(  // 把当前记录加入按型号汇总的选择明细。
                    m_weapons[i].WeaponId(), best.counts[i],  // 声明或续接按型号聚合后的决策数据。
                    m_weapons[i].HitProbability(), m_weapons[i].TntKg(),  // 声明或续接按型号聚合后的决策数据。
                    m_weapons[i].WeaponModel()));  // 声明或续接按型号聚合后的决策数据。
        }  // 结束当前代码块或初始化列表。
        plan->m_score = parts.Score();  // 设置或初始化允许为负的综合得分。
        plan->m_scoreBreakdown.Set(parts.HitTerm(), parts.TimeTerm(),  // 声明或续接保留旧字段结构的评分分解。
                                   parts.ResourceTerm(), parts.PCapped(),  // 续接执行遗传搜索并组装结果的参数、表达式或声明。
                                   parts.WeightHitProb(), parts.WeightTime(),  // 续接执行遗传搜索并组装结果的参数、表达式或声明。
                                   parts.WeightResource());  // 完成执行遗传搜索并组装结果中的当前函数调用。
        plan->m_paramsUsed = m_params;  // 设置或初始化本次实际生效的任务参数、任务参数副本。
        plan->m_stats.Set(m_config.Generations(), m_statsEvalCount, m_config.Population(), seed);  // 先将本次实际统计写入局部方案。
        plan->m_warnings.clear();  // 清空附加提示列表。
        if (!initializerWarning.empty()) plan->m_warnings.push_back(initializerWarning);  // 复用原提示列表，不改公开结果结构或 JSON 字段。
        *callerPlan = std::move(candidatePlan);  // 全部指标与原始记录映射成功后提交完整结果。
        m_stats = callerPlan->m_stats;  // 同步 LastStats，使其与最近一次成功结果一致。
        return true;  // 当前操作已成功完成。
    } catch (const std::exception& exception) {  // 捕获计算范围或内部解码异常。
        if (error) *error = std::string("求解失败: ") + exception.what();  // 返回可定位的失败原因。
        return false;  // 维持 Solve 通过返回值报告失败的公开约定。
    }  // 结束求解过程的统一异常处理。
}  // 结束当前代码块或初始化列表。

// ------------------------------------------------------------------
// 模式名（与甲方定义一致的中文输出）
// ------------------------------------------------------------------

std::string StrikeSolver::ModeName(int mode) {  // 声明或实现接口：将模式编号转换为中文名称。
    switch (mode) {  // 根据模式编号选择相应的结果分支。
        case kStrikeSalvo: return "齐射";  // 处理当前编号对应的攻击模式。
        case kStrikeRipple: return "连射";  // 处理当前编号对应的攻击模式。
        case kStrikeMixed: return "混合";  // 处理当前编号对应的攻击模式。
        default: return "未知";  // 为未识别的枚举值提供防御性结果。
    }  // 结束当前代码块或初始化列表。
}  // 结束当前代码块或初始化列表。

StrikeSolver::Individual StrikeSolver::Tournament(  // 声明或实现接口：从随机候选中选择较优父代。
    const std::vector<Individual>& scored, StrikeRandom& rng) {  // 声明或计算从随机候选中选择较优父代所需的当前数据。
    // 锦标赛选择：随机取 3 个个体，返回适应度最高者
    Individual best;  // 保存本次锦标赛中目前最优的抽样个体。
    for (int k = 0; k < 3; ++k) {  // 每次锦标赛独立抽取三个候选个体。
        const Individual& cand = scored[rng.NextInt(static_cast<int>(scored.size()))];  // 从已评估的本代种群中均匀抽取一个参赛个体。
        if (k == 0 || IsBetter(cand, best)) best = cand;  // 第一个候选直接保留，此后仅以统一比较规则替换为更优候选。
    }  // 结束当前代码块或初始化列表。
    return best;  // 向调用方返回当前最佳个体。
}  // 结束当前代码块或初始化列表。

bool StrikeSolver::IsBetter(const Individual& a, const Individual& b) const {  // 声明或实现接口：按得分及稳定的同分规则比较两个个体。
    if (a.score != b.score) return a.score > b.score;  // 优先选择综合得分更高者，不使用模糊相等破坏排序一致性。
    const int na = std::accumulate(a.counts.begin(), a.counts.end(), 0);  // 计算第一个候选的总发数。
    const int nb = std::accumulate(b.counts.begin(), b.counts.end(), 0);  // 计算第二个候选的总发数。
    if (na != nb) return na < nb;  // 得分严格相同时优先选择耗弹量更少的方案。
    const double ta = StrikeEvaluator::TotalTime(na, a.mode, m_params.SalvoRatio(), m_config);  // 设置或初始化任务参数副本、部署配置副本。
    const double tb = StrikeEvaluator::TotalTime(nb, b.mode, m_params.SalvoRatio(), m_config);  // 设置或初始化任务参数副本、部署配置副本。
    if (ta != tb) return ta < tb;  // 得分和发数均相同时优先选择释放时间更短的方案。
    const int ka = StrikeEvaluator::ConcentrationSize(na, a.mode, m_params.SalvoRatio());  // 设置或初始化任务参数副本。
    const int kb = StrikeEvaluator::ConcentrationSize(nb, b.mode, m_params.SalvoRatio());  // 设置或初始化任务参数副本。
    if (ka != kb) return ka < kb;  // 得分、发数和时间均相同时优先选择集中规模更小的方案。
    if (a.counts != b.counts) return a.counts < b.counts;  // 其余指标并列时使用数量向量的字典顺序确保结果稳定。
    return a.mode < b.mode;  // 数量向量也相同时以模式编号作最后的确定性选择。
}  // 结束当前代码块或初始化列表。

}  // 结束求解器实现命名空间
