#ifndef WEAPON_STRIKE_TYPES_H_  // 仅在相关宏尚未定义时启用后续声明。
#define WEAPON_STRIKE_TYPES_H_  // 定义头文件保护或当前平台的编译开关。
// ============================================================================
// 武器攻击方案智能求解 —— 数据类型定义
// ============================================================================
// 本头文件只定义数据类与常量，
//
// 风格约定：
//   * 全部使用类（class）与面向对象写法，成员变量 m_ 前缀、私有 + 访问器；
//   * 使用 weapon_strike_native 命名空间隔离实现，文件末尾提供便捷类型别名；
//   * 语法按 C++14 子集编写，Visual Studio 2017 默认设置可直接编译；
//     中文源码注释为 UTF-8，MSVC 编译请加 /utf-8（或在 IDE 中确认源字符集）。
//
// 字符编码说明（提案评审遗留项）：
//   求解核心对 weapon_model 等中文字符串只透传不解释（当字节串处理），
//   同一请求内型号必须采用统一编码，聚合依据完整字节串精确相等；
//   编码转换只发生在最外层的 JSON 适配层（见 WeaponStrikeJson.h）。
// ============================================================================

#include <string>  // 引入型号及错误文本。
#include <vector>  // 引入弹药列表和数量向量。

// 本交付的实现收拢在 weapon_strike_native 命名空间内（避免污染甲方全局）；
// 文件尾部用 using 声明把类名引出到全局——代码可以不加前缀直接使用。
namespace weapon_strike_native {  // 声明隔离实现或测试辅助代码的命名空间。

class StrikeSolver;  // 友元前置声明（求解器需要组装结果卡）

// 攻击模式编号（与甲方定义一致）
enum StrikeMode {  // 声明StrikeMode 的数据结构或接口。
    kStrikeSalvo = 1,   // 齐射：全部同时离管
    kStrikeRipple = 2,  // 连射：一发接一发
    kStrikeMixed = 3    // 混合：先齐射一部分（默认 50%），切换延迟后连射剩余
};  // 结束当前代码块或初始化列表。

// ----------------------------------------------------------------------------
// 单型武器（输入元素）
// ----------------------------------------------------------------------------
class StrikeWeapon {  // 声明StrikeWeapon 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikeWeapon()  // 默认构造一条单发记录，调用方随后可通过访问器设置属性。
        : m_weaponId(0), m_hitProbability(0.0), m_tntKg(0.0),  // 设置或初始化原始业务编号、有效单发命中概率、单发等效当量。
          m_precisionM(0.0), m_minRangeM(0.0), m_maxRangeM(0.0),  // 声明或续接精度展示值、最小射程、最大射程。
          m_availableCount(1), m_weaponType(0) {}  // 默认一发；类型零表示旧调用未提供类型，沿用原资源惩罚。

    // 推荐逐发构造方式：不传数量，一条记录自然贡献一发库存。
    StrikeWeapon(unsigned int weaponId, double hitProbability, double tntKg,  // 声明武器记录构造函数；参数依次为业务编号、有效命中概率和单发当量。
                 double precisionM, double minRangeM, double maxRangeM,  // 续接精度、最小射程和最大射程属性。
                 const std::string& weaponModel = std::string())  // 逐发构造只需提供型号，不要求调用方填写数量。
        : StrikeWeapon(weaponId, hitProbability, tntKg, precisionM, minRangeM,  // 续接当前构造初始化或条件取值表达式。
                       maxRangeM, 1, weaponModel) {}  // 委托原构造函数并固定库存为一发，保留原有对象布局语义。

    StrikeWeapon(unsigned int weaponId, double hitProbability, double tntKg,  // 声明武器记录构造函数；参数依次为业务编号、有效命中概率和单发当量。
                 double precisionM, double minRangeM, double maxRangeM,  // 续接精度、最小射程和最大射程属性。
                 int availableCount, const std::string& weaponModel = std::string())  // 旧式构造继续接收显式库存数量及可选型号，以兼容现有调用。
        : m_weaponId(weaponId), m_hitProbability(hitProbability),  // 设置或初始化原始业务编号、有效单发命中概率。
          m_tntKg(tntKg), m_precisionM(precisionM), m_minRangeM(minRangeM),  // 声明或续接单发等效当量、精度展示值、最小射程。
          m_maxRangeM(maxRangeM), m_availableCount(availableCount),  // 声明或续接最大射程、输入记录库存或内部聚合库存。
          m_weaponModel(weaponModel), m_weaponType(0) {}  // 保留原构造签名；需要类型差异时再调用 SetWeaponType。

    // ---- 访问器 ----
    unsigned int WeaponId() const { return m_weaponId; }  // 返回原始业务编号，不会修改对象。
    void SetWeaponId(unsigned int id) { m_weaponId = id; }  // 设置原始业务编号；求解器入口统一检查合法性。

    double HitProbability() const { return m_hitProbability; }  // 返回有效单发命中概率，不会修改对象。
    void SetHitProbability(double v) { m_hitProbability = v; }  // 设置有效单发命中概率；求解器入口统一检查合法性。

    double TntKg() const { return m_tntKg; }  // 返回单发等效当量，不会修改对象。
    void SetTntKg(double v) { m_tntKg = v; }  // 设置单发等效当量；求解器入口统一检查合法性。

    double PrecisionM() const { return m_precisionM; }  // 返回精度展示值，不会修改对象。
    void SetPrecisionM(double v) { m_precisionM = v; }  // 设置精度展示值；求解器入口统一检查合法性。

    double MinRangeM() const { return m_minRangeM; }  // 返回最小射程，不会修改对象。
    void SetMinRangeM(double v) { m_minRangeM = v; }  // 设置最小射程；求解器入口统一检查合法性。

    double MaxRangeM() const { return m_maxRangeM; }  // 返回最大射程，不会修改对象。
    void SetMaxRangeM(double v) { m_maxRangeM = v; }  // 设置最大射程；求解器入口统一检查合法性。

    int AvailableCount() const { return m_availableCount; }  // 返回输入记录库存或内部聚合库存，不会修改对象。
    void SetAvailableCount(int v) { m_availableCount = v; }  // 设置输入记录库存或内部聚合库存；求解器入口统一检查合法性。

    const std::string& WeaponModel() const { return m_weaponModel; }  // 返回完整型号字符串，不会修改对象。
    void SetWeaponModel(const std::string& v) { m_weaponModel = v; }  // 设置完整型号字符串；求解器入口统一检查合法性。

    unsigned int WeaponType() const { return m_weaponType; }  // 返回类型编号：零为未指定，一至四为约定的四类武器。
    void SetWeaponType(unsigned int v) { m_weaponType = v; }  // 接收系统原有的无符号类型编号；求解器统一校验零至四。

private:  // 以下成员仅供类内部实现使用。
    unsigned int m_weaponId;      // 武器业务编号；逐发输入中允许重复，由输入位置区分记录。
    double m_hitProbability;      // 对该目标的命中概率 0~1
    double m_tntKg;               // 等效当量 kg
    double m_precisionM;          // 攻击精度 m（v1 不参与评分，预留）
    double m_minRangeM;           // 最小射程 m（v1 不参与决策，预留）
    double m_maxRangeM;           // 最大射程 m（v1 不参与决策，预留）
    int m_availableCount;         // 默认一发；保留旧式库存输入兼容性，也供内部聚合组保存库存。
    std::string m_weaponModel;    // 展示名（编码透传，核心不解释）
    unsigned int m_weaponType;    // 游戏类型：一空空、二面空、三飞航、四弹道／滑翔；零仅供旧输入兼容。
};  // 结束当前代码块或初始化列表。

// ----------------------------------------------------------------------------
// 任务级参数（三层参数模型的"调用时覆盖"层，提案 5.1）
// ----------------------------------------------------------------------------
class StrikeParams {  // 声明StrikeParams 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikeParams()  // 构造任务默认参数：齐射占比一半，四权重按已确认值初始化。
        : m_salvoRatio(0.5),                       // 混合模式齐射占比（甲方默认 50%）
          m_weightHitProb(0.50),                   // 新评分默认权重：命中收益 0.50。
          m_weightTime(0.25),  // 声明或续接时间收益权重。
          m_weightResource(0.15),                  // 新评分默认权重：发数惩罚 0.15。
          m_weightConcentration(0.10),             // 新评分默认权重：齐射集中惩罚 0.10。
          m_seed(-1) {}                            // <0 = 每次随机；≥0 可复现

    double SalvoRatio() const { return m_salvoRatio; }  // 返回混合模式齐射占比，不会修改对象。
    void SetSalvoRatio(double v) { m_salvoRatio = v; }  // 设置混合模式齐射占比；求解器入口统一检查合法性。

    double WeightHitProb() const { return m_weightHitProb; }  // 返回命中收益权重，不会修改对象。
    double WeightTime() const { return m_weightTime; }  // 返回时间收益权重，不会修改对象。
    double WeightResource() const { return m_weightResource; }  // 返回线性发数惩罚权重，不会修改对象。
    double WeightConcentration() const { return m_weightConcentration; }  // 返回齐射集中惩罚权重，不会修改对象。
    void SetWeights(double hitProb, double time, double resource) {  // 设置实际生效的评分权重，保留直接使用的数值口径。
        m_weightHitProb = hitProb;  // 保留旧三参数调用方式并设置命中权重。
        m_weightTime = time;  // 保留旧三参数调用方式并设置时间权重。
        m_weightResource = resource;  // 将旧资源权重位置用于线性发数惩罚权重。
    }  // 结束当前代码块或初始化列表。
    void SetWeights(double hitProb, double time, double resource,  // 设置实际生效的评分权重，保留直接使用的数值口径。
                    double concentration) {  // 声明或计算当前接口所需的当前数据。
        m_weightHitProb = hitProb;  // 设置四项评分中的命中权重。
        m_weightTime = time;  // 设置四项评分中的时间权重。
        m_weightResource = resource;  // 设置四项评分中的发数惩罚权重。
        m_weightConcentration = concentration;  // 设置四项评分中的集中惩罚权重。
    }  // 结束当前代码块或初始化列表。

    long long Seed() const { return m_seed; }  // 返回本次随机种子，不会修改对象。
    void SetSeed(long long seed) { m_seed = seed; }  // 设置本次随机种子；求解器入口统一检查合法性。

private:  // 以下成员仅供类内部实现使用。
    double m_salvoRatio;        // 齐射占比 0~1
    double m_weightHitProb;     // 评分权重：命中概率
    double m_weightTime;        // 评分权重：时间效率
    double m_weightResource;    // 保留旧接口名称；新评分中作为线性发数惩罚权重。
    double m_weightConcentration;  // 评分权重：齐射集中惩罚。
    long long m_seed;           // 随机种子（<0 随机）
};  // 结束当前代码块或初始化列表。

// ----------------------------------------------------------------------------
// 部署级配置（三层参数模型的"配置文件"层，提案 5.1）
// 体系属性（连射间隔/切换延迟等）只在这一层可改，请求参数覆盖不到——防误传。
// ----------------------------------------------------------------------------
class StrikeConfig {  // 声明StrikeConfig 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikeConfig()  // 构造部署默认配置：模式时间、参考尺度和遗传搜索参数均固定初始化。
        : m_rippleIntervalS(0.5),          // 连射间隔（甲方需求值）
          m_modeSwitchDelayS(1.0),         // 模式切换延迟（甲方需求值）
          m_pSaturation(0.99),             // 过杀抑制阈值
          m_referenceTntKg(0.0),           // ≤0 表示取"全部可用型号的最大单发当量"
          m_timeReferenceS(1.0),           // 新评分时间参考尺度，单位为秒。
          m_roundReference(100.0),         // 新评分发数参考尺度，单位为发。
          m_concentrationReference(100.0), // 新评分集中规模参考尺度，单位为发。
          m_defaultAvailableCount(4),      // 可用数量兜底值（假设参数）
          m_population(50),  // 声明或续接遗传搜索种群规模。
          m_generations(100),  // 声明或续接遗传搜索迭代轮次。
          m_mutation(0.1),  // 声明或续接数量基因变异概率。
          m_rippleOrderByHitProb(true) {}  // 打击顺序：命中概率降序（已定稿）

    double RippleIntervalS() const { return m_rippleIntervalS; }  // 返回逐发释放间隔秒数，不会修改对象。
    void SetRippleIntervalS(double v) { m_rippleIntervalS = v; }  // 设置逐发释放间隔秒数；求解器入口统一检查合法性。

    double ModeSwitchDelayS() const { return m_modeSwitchDelayS; }  // 返回模式切换延迟秒数，不会修改对象。
    void SetModeSwitchDelayS(double v) { m_modeSwitchDelayS = v; }  // 设置模式切换延迟秒数；求解器入口统一检查合法性。

    double PSaturation() const { return m_pSaturation; }  // 返回命中收益饱和点，不会修改对象。
    void SetPSaturation(double v) { m_pSaturation = v; }  // 设置命中收益饱和点；求解器入口统一检查合法性。

    double ReferenceTntKg() const { return m_referenceTntKg; }  // 返回旧展示指标的参考当量，不会修改对象。
    void SetReferenceTntKg(double v) { m_referenceTntKg = v; }  // 设置旧展示指标的参考当量；求解器入口统一检查合法性。

    double TimeReferenceS() const { return m_timeReferenceS; }  // 返回时间收益参考秒数，不会修改对象。
    void SetTimeReferenceS(double v) { m_timeReferenceS = v; }  // 设置时间收益参考秒数；求解器入口统一检查合法性。
    double RoundReference() const { return m_roundReference; }  // 返回线性发数参考尺度，不会修改对象。
    void SetRoundReference(double v) { m_roundReference = v; }  // 设置线性发数参考尺度；求解器入口统一检查合法性。
    double ConcentrationReference() const { return m_concentrationReference; }  // 返回集中惩罚参考尺度，不会修改对象。
    void SetConcentrationReference(double v) { m_concentrationReference = v; }  // 设置集中惩罚参考尺度；求解器入口统一检查合法性。

    int DefaultAvailableCount() const { return m_defaultAvailableCount; }  // 返回旧调用兼容的默认库存配置，不会修改对象。
    void SetDefaultAvailableCount(int v) { m_defaultAvailableCount = v; }  // 设置旧调用兼容的默认库存配置；求解器入口统一检查合法性。

    int Population() const { return m_population; }  // 返回遗传搜索种群规模，不会修改对象。
    void SetPopulation(int v) { m_population = v; }  // 设置遗传搜索种群规模；求解器入口统一检查合法性。

    int Generations() const { return m_generations; }  // 返回遗传搜索迭代轮次，不会修改对象。
    void SetGenerations(int v) { m_generations = v; }  // 设置遗传搜索迭代轮次；求解器入口统一检查合法性。

    double Mutation() const { return m_mutation; }  // 返回数量基因变异概率，不会修改对象。
    void SetMutation(double v) { m_mutation = v; }  // 设置数量基因变异概率；求解器入口统一检查合法性。

    bool RippleOrderByHitProb() const { return m_rippleOrderByHitProb; }  // 返回按概率排序的开关，不会修改对象。
    void SetRippleOrderByHitProb(bool v) { m_rippleOrderByHitProb = v; }  // 设置按概率排序的开关；求解器入口统一检查合法性。

private:  // 以下成员仅供类内部实现使用。
    double m_rippleIntervalS;  // 声明或续接逐发释放间隔秒数。
    double m_modeSwitchDelayS;  // 声明或续接模式切换延迟秒数。
    double m_pSaturation;  // 声明或续接命中收益饱和点。
    double m_referenceTntKg;  // 声明或续接旧展示指标的参考当量。
    double m_timeReferenceS;  // 时间项归一化参考秒数。
    double m_roundReference;  // 线性发数惩罚参考发数。
    double m_concentrationReference;  // 齐射集中惩罚参考发数。
    int m_defaultAvailableCount;  // 声明或续接旧调用兼容的默认库存配置。
    int m_population;  // 声明或续接遗传搜索种群规模。
    int m_generations;  // 声明或续接遗传搜索迭代轮次。
    double m_mutation;  // 声明或续接数量基因变异概率。
    bool m_rippleOrderByHitProb;  // 声明或续接按概率排序的开关。
};  // 结束当前代码块或初始化列表。

// ----------------------------------------------------------------------------
// 结果卡各组成部分
// ----------------------------------------------------------------------------

// 按型号汇总的选择明细（输出 6 的汇总形态）
class StrikeSelectionSummary {  // 声明StrikeSelectionSummary 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikeSelectionSummary() : m_weaponId(0), m_count(0),  // 声明或续接原始业务编号、count。
                               m_hitProbability(0.0), m_tntKg(0.0) {}  // 声明或续接有效单发命中概率、单发等效当量。
    StrikeSelectionSummary(unsigned int id, int count, double p, double tnt,  // 续接设置并预热确定性随机状态的参数、表达式或声明。
                           const std::string& model)  // 声明或计算设置并预热确定性随机状态所需的当前数据。
        : m_weaponId(id), m_count(count), m_hitProbability(p),  // 设置或初始化原始业务编号、count、有效单发命中概率。
          m_tntKg(tnt), m_weaponModel(model) {}  // 声明或续接单发等效当量、完整型号字符串。

    unsigned int WeaponId() const { return m_weaponId; }  // 返回原始业务编号，不会修改对象。
    int Count() const { return m_count; }  // 返回count，不会修改对象。
    double HitProbability() const { return m_hitProbability; }  // 返回有效单发命中概率，不会修改对象。
    double TntKg() const { return m_tntKg; }  // 返回单发等效当量，不会修改对象。
    const std::string& WeaponModel() const { return m_weaponModel; }  // 返回完整型号字符串，不会修改对象。

private:  // 以下成员仅供类内部实现使用。
    unsigned int m_weaponId;  // 声明或续接原始业务编号。
    int m_count;  // 声明或续接count。
    double m_hitProbability;  // 声明或续接有效单发命中概率。
    double m_tntKg;  // 声明或续接单发等效当量。
    std::string m_weaponModel;  // 声明或续接完整型号字符串。
};  // 结束当前代码块或初始化列表。

// 评分分解（输出 7 的明细）
class StrikeScoreBreakdown {  // 声明StrikeScoreBreakdown 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikeScoreBreakdown()  // 构造全零评分分解，等待求解器在成功后填写实际贡献。
        : m_hitTerm(0.0), m_timeTerm(0.0), m_resourceTerm(0.0),  // 设置或初始化命中收益贡献、时间收益贡献、发数惩罚与集中惩罚的合计负贡献。
          m_pCapped(0.0), m_wHitProb(0.0), m_wTime(0.0), m_wResource(0.0) {}  // 声明或续接饱和后的原始命中概率、实际命中权重、实际时间权重、实际发数惩罚权重。

    double HitTerm() const { return m_hitTerm; }  // 返回命中收益贡献，不会修改对象。
    double TimeTerm() const { return m_timeTerm; }  // 返回时间收益贡献，不会修改对象。
    double ResourceTerm() const { return m_resourceTerm; }  // 返回发数惩罚与集中惩罚的合计负贡献，不会修改对象。
    double PCapped() const { return m_pCapped; }  // 返回饱和后的原始命中概率，不会修改对象。
    double WeightHitProb() const { return m_wHitProb; }  // 返回实际命中权重，不会修改对象。
    double WeightTime() const { return m_wTime; }  // 返回实际时间权重，不会修改对象。
    double WeightResource() const { return m_wResource; }  // 返回实际发数惩罚权重，不会修改对象。

    void Set(double hitTerm, double timeTerm, double resourceTerm,  // 续接设置并预热确定性随机状态的参数、表达式或声明。
             double pCapped, double wHit, double wTime, double wResource) {  // 声明或计算设置并预热确定性随机状态所需的当前数据。
        m_hitTerm = hitTerm; m_timeTerm = timeTerm; m_resourceTerm = resourceTerm;  // 设置或初始化命中收益贡献、时间收益贡献、发数惩罚与集中惩罚的合计负贡献。
        m_pCapped = pCapped; m_wHitProb = wHit; m_wTime = wTime; m_wResource = wResource;  // 设置或初始化饱和后的原始命中概率、实际命中权重、实际时间权重、实际发数惩罚权重。
    }  // 结束当前代码块或初始化列表。

private:  // 以下成员仅供类内部实现使用。
    double m_hitTerm;       // 命中概率项贡献
    double m_timeTerm;      // 时间效率项贡献 1/(1+T)
    double m_resourceTerm;  // 两项负贡献之和：线性发数惩罚与齐射集中惩罚。
    double m_pCapped;       // 截断后参与评分的命中概率
    double m_wHitProb;      // 新评分直接使用的命中权重。
    double m_wTime;         // 新评分直接使用的时间权重。
    double m_wResource;  // 保留旧接口名称；新评分中表示线性发数惩罚权重。
};  // 结束当前代码块或初始化列表。

// 求解统计
class StrikeSolverStats {  // 声明StrikeSolverStats 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikeSolverStats()  // 构造尚无求解记录的统计对象。
        : m_generations(0), m_evaluations(0), m_population(0), m_seed(-1) {}  // 设置或初始化遗传搜索迭代轮次、实际未命中缓存的评估次数、遗传搜索种群规模、本次随机种子。

    int Generations() const { return m_generations; }  // 返回遗传搜索迭代轮次，不会修改对象。
    int Evaluations() const { return m_evaluations; }  // 返回实际未命中缓存的评估次数，不会修改对象。
    int Population() const { return m_population; }  // 返回遗传搜索种群规模，不会修改对象。
    long long Seed() const { return m_seed; }  // 返回本次随机种子，不会修改对象。

    void Set(int generations, int evaluations, int population, long long seed) {  // 声明或实现接口：设置并预热确定性随机状态。
        m_generations = generations; m_evaluations = evaluations;  // 设置或初始化遗传搜索迭代轮次、实际未命中缓存的评估次数。
        m_population = population; m_seed = seed;  // 设置或初始化遗传搜索种群规模、本次随机种子。
    }  // 结束当前代码块或初始化列表。

private:  // 以下成员仅供类内部实现使用。
    int m_generations;  // 声明或续接遗传搜索迭代轮次。
    int m_evaluations;  // 声明或续接实际未命中缓存的评估次数。
    int m_population;  // 声明或续接遗传搜索种群规模。
    long long m_seed;  // 声明或续接本次随机种子。
};  // 结束当前代码块或初始化列表。

// ----------------------------------------------------------------------------
// 结果卡（输出 1~7 全部在内）
// ----------------------------------------------------------------------------
class StrikePlan {  // 声明StrikePlan 的数据结构或接口。
public:  // 以下成员供调用方使用。
    StrikePlan()  // 构造尚未求解的结果对象，数值及选择列表保持初始状态。
        : m_targetId(), m_weaponCount(0), m_mode(kStrikeSalvo),  // 设置或初始化目标业务编号、所选总发数、攻击模式编号。
          m_totalHitProbability(0.0), m_totalHitProbabilityClient(0.0),  // 声明或续接独立事件口径总命中概率、保留的单发概率累乘对照值。
          m_totalTimeS(0.0), m_totalTntKg(0.0), m_score(0.0) {}  // 声明或续接首发至末发的释放时间、所选总当量、允许为负的综合得分。

    // ---- 输出 1：武器数量 ----
    int WeaponCount() const { return m_weaponCount; }  // 返回所选总发数，不会修改对象。

    // ---- 输出 2：攻击模式 ----
    int Mode() const { return m_mode; }  // 返回攻击模式编号，不会修改对象。
    const std::string& ModeName() const { return m_modeName; }  // 返回攻击模式中文名称，不会修改对象。

    // ---- 输出 3：总命中概率（标准口径 + 甲方累乘口径对照） ----
    double TotalHitProbability() const { return m_totalHitProbability; }  // 返回独立事件口径总命中概率，不会修改对象。
    double TotalHitProbabilityClient() const { return m_totalHitProbabilityClient; }  // 返回保留的单发概率累乘对照值，不会修改对象。

    // ---- 输出 4：总时间 ----
    double TotalTimeS() const { return m_totalTimeS; }  // 返回首发至末发的释放时间，不会修改对象。

    // ---- 输出 5：总等效当量 ----
    double TotalTntKg() const { return m_totalTntKg; }  // 返回所选总当量，不会修改对象。

    // ---- 输出 6：选择的武器 IDs ----
    const std::vector<unsigned int>& WeaponIds() const { return m_weaponIds; }  // 返回映射回原始输入的逐发业务编号，不会修改对象。
    const std::vector<StrikeSelectionSummary>& SelectionSummary() const {  // 声明或实现接口：将模式编号转换为中文名称。
        return m_selectionSummary;  // 向调用方返回按型号汇总的选择明细。
    }  // 结束当前代码块或初始化列表。

    // ---- 输出 7：得分 ----
    double Score() const { return m_score; }  // 返回允许为负的综合得分，不会修改对象。
    const StrikeScoreBreakdown& ScoreBreakdown() const { return m_scoreBreakdown; }  // 返回保留旧字段结构的评分分解，不会修改对象。

    // ---- 附加：参数回显与统计（可追溯） ----
    const StrikeParams& ParamsUsed() const { return m_paramsUsed; }  // 返回本次实际生效的任务参数，不会修改对象。
    const StrikeSolverStats& Stats() const { return m_stats; }  // 返回最近一次求解统计，不会修改对象。
    const std::vector<std::string>& Warnings() const { return m_warnings; }  // 返回附加提示列表，不会修改对象。

    const std::string& TargetId() const { return m_targetId; }  // 返回目标业务编号，不会修改对象。

    // ---- 组装接口（求解器内部使用；调用方一般不需要） ----
    friend class StrikeSolver;  // 授权求解器组装结果对象的私有成员。

private:  // 以下成员仅供类内部实现使用。
    std::string m_targetId;  // 声明或续接目标业务编号。
    int m_weaponCount;                                    // 输出 1
    int m_mode;                                           // 输出 2
    std::string m_modeName;                               // 输出 2（中文名）
    double m_totalHitProbability;                         // 输出 3（标准口径）
    double m_totalHitProbabilityClient;                   // 输出 3（甲方累乘口径对照）
    double m_totalTimeS;                                  // 输出 4
    double m_totalTntKg;                                  // 输出 5
    std::vector<unsigned int> m_weaponIds;                // 输出 6（逐发重复，按打击顺序）
    std::vector<StrikeSelectionSummary> m_selectionSummary;  // 输出 6（按型号汇总）
    double m_score;                                       // 输出 7
    StrikeScoreBreakdown m_scoreBreakdown;                // 输出 7（明细）

    StrikeParams m_paramsUsed;                            // 本次生效的任务参数
    StrikeSolverStats m_stats;                            // 求解统计
    std::vector<std::string> m_warnings;                  // 提示（如可用数量走了兜底值）
};  // 结束当前代码块或初始化列表。

}  // 结束求解器实现命名空间

// 全局别名：甲方代码可不加命名空间前缀直接使用以下类名/常量
using weapon_strike_native::StrikeWeapon;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::StrikeParams;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::StrikeConfig;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::StrikeSelectionSummary;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::StrikeScoreBreakdown;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::StrikeSolverStats;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::StrikePlan;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::StrikeMode;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::kStrikeSalvo;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::kStrikeRipple;  // 在当前作用域引入所需的数据类或工具名称。
using weapon_strike_native::kStrikeMixed;  // 在当前作用域引入所需的数据类或工具名称。

#endif  // WEAPON_STRIKE_TYPES_H_；结束对应的条件编译区域。
