#ifndef WEAPON_STRIKE_EVALUATOR_H_  // 仅在相关宏尚未定义时启用后续声明。
#define WEAPON_STRIKE_EVALUATOR_H_  // 定义头文件保护或当前平台的编译开关。
// ============================================================================
// 评分与时间轴展开（提案 4.2；对齐 Python strike 包 scoring/expander）
// ============================================================================
// 职责：
//   1) 打击顺序排序（默认命中概率降序——"好弹先打"，纯策略项不影响指标）；
//   2) 三种模式的总时间公式（含混合模式退化归一）；
//   3) 方案量化指标：总命中概率（标准口径 1−∏(1−p) 与甲方累乘口径 ∏p 对照）、
//      总当量及原有展示指标；
//   4) 四项评分（命中收益、时间收益、按类型加权的线性资源惩罚、齐射集中惩罚）。
// 全部为纯函数（无状态），输入武器指针列表 + 配置，输出结果结构。
// ============================================================================

#include <algorithm>  // 引入排序及边界操作。
#include <cmath>  // 引入浮点合法性与数学运算。
#include <limits>  // 引入数值范围和非法得分哨兵。
#include <stdexcept>  // 引入标准异常。
#include <string>  // 引入型号及错误文本。
#include <vector>  // 引入弹药列表和数量向量。

#include "WeaponStrikeTypes.h"  // 引入输入、参数和结果数据类。

namespace weapon_strike_native {  // 声明隔离实现或测试辅助代码的命名空间。

// 方案量化指标（评分的输入）
class StrikeMetrics {  // 声明StrikeMetrics 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikeMetrics()  // 续接当前接口的参数、表达式或声明。
        : m_n(0), m_pHit(0.0), m_pHitClient(0.0), m_totalTimeS(0.0),  // 设置或初始化所选弹药数量、总命中概率、单发命中概率乘积、首发至末发的释放时间。
          m_totalTntKg(0.0), m_avgTntKg(0.0), m_resourceEfficiency(0.0),  // 初始化原有展示指标，保持其含义不变。
          m_weightedRoundCount(0.0) {}  // 类型加权资源数量由评估器计算，不改变实际所选发数。

    int N() const { return m_n; }  // 返回所选弹药数量，不会修改对象。
    double PHit() const { return m_pHit; }  // 返回总命中概率，不会修改对象。
    double PHitClient() const { return m_pHitClient; }  // 返回单发命中概率乘积，不会修改对象。
    double TotalTimeS() const { return m_totalTimeS; }  // 返回首发至末发的释放时间，不会修改对象。
    double TotalTntKg() const { return m_totalTntKg; }  // 返回所选总当量，不会修改对象。
    double AvgTntKg() const { return m_avgTntKg; }  // 返回平均单发当量展示值，不会修改对象。
    double ResourceEfficiency() const { return m_resourceEfficiency; }  // 返回旧资源展示指标，不会修改对象。
    double WeightedRoundCount() const { return m_weightedRoundCount; }  // 返回各发类型系数之和，作为资源惩罚的计算依据。

    void Set(int n, double pHit, double pHitClient, double totalTimeS,  // 续接当前接口的参数、表达式或声明。
             double totalTntKg, double avgTntKg, double resourceEfficiency) {  // 声明或计算当前接口所需的当前数据。
        m_n = n; m_pHit = pHit; m_pHitClient = pHitClient;  // 设置或初始化所选弹药数量、总命中概率、单发命中概率乘积。
        m_totalTimeS = totalTimeS; m_totalTntKg = totalTntKg;  // 设置或初始化首发至末发的释放时间、所选总当量。
        m_avgTntKg = avgTntKg; m_resourceEfficiency = resourceEfficiency;  // 设置或初始化平均单发当量展示值、旧资源展示指标。
        m_weightedRoundCount = static_cast<double>(n);  // 旧式手工设置指标没有类型信息，按每发系数一保持原评分。
    }  // 结束当前代码块或初始化列表。

private:  // 以下成员仅供类内部实现使用。
    friend class StrikeEvaluator;  // 仅允许统一评估入口在汇总真实武器后覆盖类型加权资源数量。
    int m_n;  // 声明或续接所选弹药数量。
    double m_pHit;              // 标准口径总命中概率 1−∏(1−p)
    double m_pHitClient;        // 甲方累乘口径 ∏p（对照列，不参与评分）
    double m_totalTimeS;  // 声明或续接首发至末发的释放时间。
    double m_totalTntKg;  // 声明或续接所选总当量。
    double m_avgTntKg;  // 声明或续接平均单发当量展示值。
    double m_resourceEfficiency;  // 声明或续接旧资源展示指标。
    double m_weightedRoundCount;  // 独立保存类型加权资源数量；不占用实际发数或历史展示字段。
};  // 结束当前代码块或初始化列表。

// 加权得分的分解明细
class StrikeScoreParts {  // 声明StrikeScoreParts 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikeScoreParts()  // 续接当前接口的参数、表达式或声明。
        : m_score(0.0), m_hitTerm(0.0), m_timeTerm(0.0), m_resourceTerm(0.0),  // 设置或初始化允许为负的综合得分、命中收益贡献、时间收益贡献、发数惩罚与集中惩罚的合计负贡献。
          m_pCapped(0.0), m_wHitProb(0.0), m_wTime(0.0), m_wResource(0.0) {}  // 声明或续接饱和后的原始命中概率、实际命中权重、实际时间权重、实际发数惩罚权重。

    double Score() const { return m_score; }  // 返回允许为负的综合得分，不会修改对象。
    double HitTerm() const { return m_hitTerm; }  // 返回命中收益贡献，不会修改对象。
    double TimeTerm() const { return m_timeTerm; }  // 返回时间收益贡献，不会修改对象。
    double ResourceTerm() const { return m_resourceTerm; }  // 返回发数惩罚与集中惩罚的合计负贡献，不会修改对象。
    double PCapped() const { return m_pCapped; }  // 返回饱和后的原始命中概率，不会修改对象。
    double WeightHitProb() const { return m_wHitProb; }  // 返回实际命中权重，不会修改对象。
    double WeightTime() const { return m_wTime; }  // 返回实际时间权重，不会修改对象。
    double WeightResource() const { return m_wResource; }  // 返回实际发数惩罚权重，不会修改对象。

    void Set(double score, double hitTerm, double timeTerm, double resourceTerm,  // 续接当前接口的参数、表达式或声明。
             double pCapped, double wHitProb, double wTime, double wResource) {  // 声明或计算当前接口所需的当前数据。
        m_score = score; m_hitTerm = hitTerm; m_timeTerm = timeTerm;  // 设置或初始化允许为负的综合得分、命中收益贡献、时间收益贡献。
        m_resourceTerm = resourceTerm; m_pCapped = pCapped;  // 设置或初始化发数惩罚与集中惩罚的合计负贡献、饱和后的原始命中概率。
        m_wHitProb = wHitProb; m_wTime = wTime; m_wResource = wResource;  // 设置或初始化实际命中权重、实际时间权重、实际发数惩罚权重。
    }  // 结束当前代码块或初始化列表。

private:  // 以下成员仅供类内部实现使用。
    double m_score;  // 声明或续接允许为负的综合得分。
    double m_hitTerm;  // 声明或续接命中收益贡献。
    double m_timeTerm;  // 声明或续接时间收益贡献。
    double m_resourceTerm;  // 两项负贡献之和，保持旧评分分解字段兼容。
    double m_pCapped;  // 饱和后的原始命中概率，用于旧结果字段展示。
    double m_wHitProb;  // 四项公式中直接使用的命中权重。
    double m_wTime;  // 四项公式中直接使用的时间权重。
    double m_wResource;  // 四项公式中直接使用的发数惩罚权重。
};  // 结束当前代码块或初始化列表。

// 资源效率的归一化参考当量：配置 ≤0 表示取"全部可用型号的最大单发当量"
inline double ReferenceTnt(const std::vector<StrikeWeapon>& weapons,  // 续接计算旧展示指标所用的参考当量的参数、表达式或声明。
                           const StrikeConfig& cfg) {  // 声明或计算计算旧展示指标所用的参考当量所需的当前数据。
    const double ref = cfg.ReferenceTntKg();  // 声明或计算计算旧展示指标所用的参考当量所需的当前数据。
    if (ref > 0.0) return ref;  // 检查计算旧展示指标所用的参考当量对应的分支条件。
    double best = 0.0;  // 声明或计算当前最佳个体。
    for (std::size_t i = 0; i < weapons.size(); ++i) {  // 遍历武器输入列表。
        const double v = weapons[i].TntKg();  // 声明或计算武器输入列表。
        if (v > best) best = v;  // 检查当前最佳个体对应的分支条件。
    }  // 结束当前代码块或初始化列表。
    return best;  // 向调用方返回当前最佳个体。
}  // 结束当前代码块或初始化列表。

class StrikeEvaluator {  // 声明StrikeEvaluator 的数据结构或接口。
public:  // 以下成员供调用方使用。
    static double TypeResourceCoefficient(unsigned int weaponType) {  // 集中定义游戏类型资源系数；数值不是实际采购价格比例。
        switch (weaponType) {  // 类型仅作为类别查表，不把编号当作连续能力值。
        case 0: return 1.00;  // 旧输入未指定类型时保持原有每发资源惩罚。
        case 1: return 1.00;  // 空空导弹采用基准游戏资源系数。
        case 2: return 1.30;  // 面空导弹采用已确认的游戏资源系数。
        case 3: return 1.50;  // 飞航导弹采用已确认的游戏资源系数。
        case 4: return 2.00;  // 弹道／滑翔导弹采用已确认的游戏资源系数。
        default: throw std::invalid_argument("weapon_type 必须为零至四；零仅表示未指定类型");  // 拒绝非法编号，避免静默使用错误系数。
        }  // 结束类型系数查表。
    }  // 结束类型资源系数查询。

    // ---- 打击顺序排序（纯策略项：不影响任何指标） ----
    // 默认命中概率降序，同概率按业务编号升序；编号也相同时保留输入顺序。
    // cfg.RippleOrderByHitProb() == false 时按输入顺序。
    static void OrderRounds(std::vector<const StrikeWeapon*>& rounds,  // 声明或计算逐发属性引用。
                            const StrikeConfig& cfg) {  // 声明或计算按配置确定原始弹药的输出顺序所需的当前数据。
        if (!cfg.RippleOrderByHitProb()) return;  // 已按输入顺序构造
        std::stable_sort(rounds.begin(), rounds.end(),  // 执行稳定排序，保留比较器无法区分的记录顺序。
                         CompareByHitProbDesc);  // 完成按配置确定原始弹药的输出顺序中的当前函数调用。
    }  // 结束当前代码块或初始化列表。

    // ---- 总时间（提案 2.2 公式；含混合模式退化归一） ----
    // 齐射 T=0；连射 T=(n−1)×间隔；
    // 混合 T=切换延迟+(n₂−1)×间隔，其中 n₁=round(n×占比)（四舍五入）、n₂=n−n₁；
    // 退化归一：n₂==0 → 等效全齐射（T=0）；n₁==0 → 等效纯连射（无切换延迟）。
    // salvoRatio 来自任务参数（StrikeParams），不属部署配置。
    static double TotalTime(int n, int mode, double salvoRatio,  // 声明或计算攻击模式。
                            const StrikeConfig& cfg) {  // 声明或计算直接计算释放持续时间所需的当前数据。
        ValidateMode(n, mode, salvoRatio);  // 校验模式及混合比例，避免非法参数参与取整或枚举分支。
        const double interval = cfg.RippleIntervalS();  // 声明或计算直接计算释放持续时间所需的当前数据。
        const double delay = cfg.ModeSwitchDelayS();  // 声明或计算直接计算释放持续时间所需的当前数据。
        if (!std::isfinite(interval) || interval <= 0.0 ||  // 检查数值是否有限并排除非法范围。
            !std::isfinite(delay) || delay < 0.0)  // 续接直接计算释放持续时间的参数、表达式或声明。
            throw std::invalid_argument("时间配置必须为有限数，连射间隔为正，切换延迟非负");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (mode == kStrikeSalvo || n <= 1) return 0.0;  // 检查攻击模式对应的分支条件。
        if (mode == kStrikeRipple) return static_cast<double>(n - 1) * interval;  // 检查攻击模式对应的分支条件。
        // 混合
        const int n1 = ClampInt(static_cast<int>(n * salvoRatio + 0.5), 0, n);  // 声明或计算混合齐射发数。
        const int n2 = n - n1;  // 声明或计算混合齐射发数、混合连射发数。
        if (n2 == 0) return 0.0;  // 检查混合连射发数对应的分支条件。
        if (n1 == 0) return static_cast<double>(n - 1) * interval;  // 检查混合齐射发数对应的分支条件。
        return delay + static_cast<double>(n2 - 1) * interval;  // 向调用方返回混合连射发数。
    }  // 结束当前代码块或初始化列表。

    // ---- 量化指标 ----
    static StrikeMetrics Evaluate(const std::vector<const StrikeWeapon*>& rounds,  // 声明或计算逐发属性引用。
                                  double totalTimeS, double refTnt,  // 声明或计算汇总命中概率、当量及展示指标所需的当前数据。
                                  const StrikeConfig& cfg) {  // 声明或计算汇总命中概率、当量及展示指标所需的当前数据。
        if (rounds.size() > static_cast<std::size_t>((std::numeric_limits<int>::max)()) ||  // 检查逐发属性引用对应的分支条件。
            !std::isfinite(totalTimeS) || totalTimeS < 0.0 || !std::isfinite(refTnt))  // 续接汇总命中概率、当量及展示指标的参数、表达式或声明。
            throw std::invalid_argument("指标计算的数量、时间或参考当量非法");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        const int n = static_cast<int>(rounds.size());  // 声明或计算逐发属性引用。
        double miss = 1.0;     // 未命中概率连乘（标准口径）
        double product = 1.0;  // 甲方累乘口径对照
        double totalTnt = 0.0;  // 声明或计算汇总命中概率、当量及展示指标所需的当前数据。
        double weightedRoundCount = 0.0;  // 单独累计资源数量，不修改概率、时间或实际发数。
        for (std::size_t i = 0; i < rounds.size(); ++i) {  // 遍历逐发属性引用。
            if (!rounds[i] || !std::isfinite(rounds[i]->HitProbability()) ||  // 检查数值是否有限并排除非法范围。
                rounds[i]->HitProbability() < 0.0 || rounds[i]->HitProbability() > 1.0 ||  // 续接汇总命中概率、当量及展示指标的参数、表达式或声明。
                !std::isfinite(rounds[i]->TntKg()) || rounds[i]->TntKg() < 0.0)  // 续接汇总命中概率、当量及展示指标的参数、表达式或声明。
                throw std::invalid_argument("指标计算遇到非法弹药指针、命中概率或当量");  // 以明确的异常原因拒绝非法输入或无效内部状态。
            const double p = rounds[i]->HitProbability();  // 声明或计算逐发属性引用。
            miss *= (1.0 - p);  // 更新汇总命中概率、当量及展示指标所使用的当前值。
            product *= p;  // 更新汇总命中概率、当量及展示指标所使用的当前值。
            totalTnt += rounds[i]->TntKg();  // 更新逐发属性引用。
            weightedRoundCount += TypeResourceCoefficient(rounds[i]->WeaponType());  // 每发只增加对应类型的固定资源系数。
        }  // 结束当前代码块或初始化列表。
        if (!std::isfinite(totalTnt))  // 检查数值是否有限并排除非法范围。
            throw std::invalid_argument("总当量超出浮点数支持范围");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        StrikeMetrics m;  // 续接汇总命中概率、当量及展示指标的参数、表达式或声明。
        const double avgTnt = n > 0 ? totalTnt / n : 0.0;  // 只有非空列表才除以发数；空列表的平均当量定义为零。
        double resource = 0.0;  // 声明或计算汇总命中概率、当量及展示指标所需的当前数据。
        if (refTnt > 0.0) {  // 检查汇总命中概率、当量及展示指标对应的分支条件。
            resource = avgTnt / refTnt;  // 更新汇总命中概率、当量及展示指标所使用的当前值。
            if (resource > 1.0) resource = 1.0;  // 检查汇总命中概率、当量及展示指标对应的分支条件。
            if (resource < 0.0) resource = 0.0;  // 检查汇总命中概率、当量及展示指标对应的分支条件。
        }  // 结束当前代码块或初始化列表。
        m.Set(n, 1.0 - miss, n > 0 ? product : 0.0, totalTimeS, totalTnt, avgTnt, resource);  // 完成汇总命中概率、当量及展示指标中的当前函数调用。
        m.m_weightedRoundCount = weightedRoundCount;  // 将类型资源汇总交给所有 ScorePlan 重载使用，保持搜索与结果重算一致。
        (void)cfg;  // 保留原评估接口的配置参数；本函数不读取额外部署选项。
        return m;  // 返回汇总命中概率、当量及展示指标的处理结果。
    }  // 结束当前代码块或初始化列表。

    // ---- 四项评分（权重直接使用，不再按权重总和归一化） ----
    static StrikeScoreParts ScorePlan(const StrikeMetrics& metrics,  // 评分接口接收量化指标；多发方案还必须明确提供模式。
                                      double weightHitProb, double weightTime,  // 接收命中收益及时间收益的直接权重。
                                      double weightResource,  // 接收线性发数惩罚权重。
                                      double weightConcentration,  // 接收齐射集中惩罚权重。
                                      double pSaturation, int mode,  // 接收收益饱和点及实际攻击模式。
                                      double salvoRatio, double timeReferenceS,  // 接收混合齐射占比及时间参考秒数。
                                      double roundReference,  // 接收固定的发数消耗参考尺度。
                                      double concentrationReference) {  // 接收固定的集中惩罚参考尺度，并开始计算。
        ValidateMode(metrics.N(), mode, salvoRatio);  // 计算前先验证总发数、模式编号和混合占比。
        const double weights[] = {weightHitProb, weightTime, weightResource, weightConcentration};  // 声明或计算四项权重。
        double sum = 0.0;  // 准备累加四项权重，仅用于校验，不用于归一化。
        for (int i = 0; i < 4; ++i) {  // 遍历按显式模式计算评分所需数据。
            if (!std::isfinite(weights[i]) || weights[i] < 0.0)  // 检查数值是否有限并排除非法范围。
                throw std::invalid_argument("评分权重必须为有限非负数");  // 以明确的异常原因拒绝非法输入或无效内部状态。
            sum += weights[i];  // 累计权重并在循环后检查总和是否有限且大于零。
        }  // 结束当前代码块或初始化列表。
        if (!std::isfinite(sum) || sum <= 0.0 || !std::isfinite(pSaturation) ||  // 检查数值是否有限并排除非法范围。
            pSaturation <= 0.0 || pSaturation > 1.0 ||  // 更新按显式模式计算评分所使用的当前值。
            !std::isfinite(timeReferenceS) || timeReferenceS <= 0.0 ||  // 更新按显式模式计算评分所使用的当前值。
            !std::isfinite(roundReference) || roundReference <= 0.0 ||  // 更新按显式模式计算评分所使用的当前值。
            !std::isfinite(concentrationReference) || concentrationReference <= 0.0)  // 更新按显式模式计算评分所使用的当前值。
            throw std::invalid_argument("评分的权重总和、饱和点或参考尺度非法");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (metrics.N() == 0 || !std::isfinite(metrics.PHit()) || metrics.PHit() < 0.0 ||  // 检查数值是否有限并排除非法范围。
            metrics.PHit() > 1.0 || !std::isfinite(metrics.TotalTimeS()) || metrics.TotalTimeS() < 0.0)  // 续接按显式模式计算评分的参数、表达式或声明。
            throw std::invalid_argument("空方案或非法指标不能参与评分");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        if (!std::isfinite(metrics.WeightedRoundCount()) || metrics.WeightedRoundCount() <= 0.0)  // 类型加权资源数量必须为有限正数。
            throw std::invalid_argument("类型加权资源数量必须为有限正数");  // 防止非法资源指标产生无法解释的评分。
        double pCapped = metrics.PHit();  // 保留原输出字段中的饱和前命中概率口径。
        if (pCapped > pSaturation) pCapped = pSaturation;  // 超过饱和点的概率不再增加评分收益。
        const double hitReward = pCapped / pSaturation;  // 将饱和概率换算为 0 到 1 的命中收益。

        const double hitTerm = weightHitProb * hitReward;  // 计算命中收益项。
        const double timeTerm = weightTime *  // 时间贡献等于时间权重乘以归一化时间效率。
            (1.0 / (1.0 + metrics.TotalTimeS() / timeReferenceS));  // 按参考时间计算时间收益。
        const double roundPenalty = -weightResource *  // 保留原资源权重，用类型系数表达游戏内的相对资源价值。
            (metrics.WeightedRoundCount() / roundReference);  // 同类型每增加一发增加相同扣分，未知类型仍等价于原始发数。
        const int concentrationSize = ConcentrationSize(  // 直接从总发数和模式得到集中规模，无通道占用模拟。
            metrics.N(), mode, salvoRatio);  // 按模式及发数计算齐射集中惩罚规模。
        const double concentrationPenalty = -weightConcentration *  // 集中贡献为负值，规模越大扣分越多。
            (static_cast<double>(concentrationSize) / concentrationReference);  // 将集中规模换算为扣分。
        const double resourceTerm = roundPenalty + concentrationPenalty;  // 合并两项负贡献以维持原评分输出结构。
        if (!std::isfinite(hitTerm + timeTerm + resourceTerm))  // 检查数值是否有限并排除非法范围。
            throw std::invalid_argument("评分结果超出浮点数支持范围，请调整权重或参考尺度");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        StrikeScoreParts parts;  // 准备保存本次评分的总分和兼容字段分解。
        parts.Set(hitTerm + timeTerm + resourceTerm, hitTerm, timeTerm,  // 总分是命中收益、时间收益与两项合并负贡献之和。
                  resourceTerm, pCapped, weightHitProb, weightTime,  // 保存合计负贡献、原始饱和概率和实际生效权重。
                  weightResource);  // 保存总分和兼容旧结构的评分分解。
        return parts;  // 向调用方返回评分分解。
    }  // 结束当前代码块或初始化列表。

    // ---- 推荐评估入口：显式传入模式，避免遗漏集中惩罚的决策依据 ----
    static StrikeScoreParts ScorePlan(const StrikeMetrics& metrics, const StrikeParams& params,  // 声明或计算方案量化指标、任务参数。
                                      const StrikeConfig& config, int mode) {  // 声明或计算部署配置、攻击模式。
        return ScorePlan(metrics, params.WeightHitProb(), params.WeightTime(),  // 向调用方返回方案量化指标、任务参数。
            params.WeightResource(), params.WeightConcentration(), config.PSaturation(),  // 续接按显式模式计算评分的参数、表达式或声明。
            mode, params.SalvoRatio(), config.TimeReferenceS(), config.RoundReference(),  // 续接按显式模式计算评分的参数、表达式或声明。
            config.ConcentrationReference());  // 完成按显式模式计算评分中的当前函数调用。
    }  // 结束当前代码块或初始化列表。

    // ---- 旧签名无法表达多发方案的模式，仅为单发调用保留兼容 ----
    static StrikeScoreParts ScorePlan(const StrikeMetrics& metrics,  // 评分接口接收量化指标；多发方案还必须明确提供模式。
                                      double weightHitProb, double weightTime,  // 接收命中收益及时间收益的直接权重。
                                      double weightResource, double pSaturation) {  // 声明或计算按显式模式计算评分所需的当前数据。
        if (metrics.N() != 1)  // 旧签名缺少模式，多发时不能确定集中规模，必须改用显式模式重载。
            throw std::invalid_argument("多发评分必须显式提供攻击模式，请使用带模式的 ScorePlan 重载");  // 以明确的异常原因拒绝非法输入或无效内部状态。
        return ScorePlan(metrics, weightHitProb, weightTime, weightResource,  // 向调用方返回方案量化指标。
                         0.10, pSaturation, kStrikeSalvo, 0.5, 1.0, 100.0, 100.0);  // 完成按显式模式计算评分中的当前函数调用。
    }  // 结束当前代码块或初始化列表。

    // ---- 按模式计算齐射集中惩罚规模，不构造通道或占用时间线 ----
    static int ConcentrationSize(int n, int mode, double salvoRatio) {  // 声明或实现接口：直接按模式计算集中惩罚规模。
        ValidateMode(n, mode, salvoRatio);  // 校验模式及混合比例，避免非法参数参与取整或枚举分支。
        if (n <= 0) return 0;  // 空方案的惩罚规模为零。
        if (mode == kStrikeSalvo) return n;  // 齐射把全部选用弹药视为一批。
        if (mode == kStrikeRipple) return 1;  // 连射采用单发固定基线。
        const int n1 = ClampInt(static_cast<int>(n * salvoRatio + 0.5), 0, n);  // 四舍五入计算混合模式齐射部分。
        const int n2 = n - n1;  // 计算混合模式连射部分。
        if (n1 == 0) return 1;  // 齐射部分为空时按纯连射退化。
        if (n2 == 0) return n;  // 连射部分为空时按纯齐射退化。
        return (std::max)(n1, 1);  // 两段均非空时按齐射部分发数计惩罚。
    }  // 结束当前代码块或初始化列表。

    static int ClampInt(int v, int lo, int hi) {  // 声明或实现接口：将整数限制在允许的上下界内。
        if (v < lo) return lo;  // 数值低于下界时返回允许的最小值。
        if (v > hi) return hi;  // 数值高于上界时返回允许的最大值。
        return v;  // 数值已经处在有效区间，原样返回。
    }  // 结束当前代码块或初始化列表。

private:  // 以下成员仅供类内部实现使用。
    static void ValidateMode(int n, int mode, double salvoRatio) {  // 声明或实现接口：校验模式、数量和混合占比。
        if (n < 0 || mode < kStrikeSalvo || mode > kStrikeMixed ||  // 检查攻击模式对应的分支条件。
            !std::isfinite(salvoRatio) || salvoRatio < 0.0 || salvoRatio > 1.0)  // 续接校验模式、数量和混合占比的参数、表达式或声明。
            throw std::invalid_argument("弹药数量、攻击模式或混合占比非法");  // 以明确的异常原因拒绝非法输入或无效内部状态。
    }  // 结束当前代码块或初始化列表。

    // 命中概率降序比较器；同概率按编号升序，完全并列时由稳定排序保留输入顺序。
    static bool CompareByHitProbDesc(const StrikeWeapon* a, const StrikeWeapon* b) {  // 声明或实现接口：比较概率并用业务编号消除并列。
        if (a->HitProbability() != b->HitProbability())  // 检查比较概率并用业务编号消除并列对应的分支条件。
            return a->HitProbability() > b->HitProbability();  // 返回比较概率并用业务编号消除并列的处理结果。
        return a->WeaponId() < b->WeaponId();  // 返回比较概率并用业务编号消除并列的处理结果。
    }  // 结束当前代码块或初始化列表。
};  // 结束当前代码块或初始化列表。

}  // 结束求解器实现命名空间

#endif  // WEAPON_STRIKE_EVALUATOR_H_；结束对应的条件编译区域。
