#ifndef WEAPON_STRIKE_SOLVER_H_  // 仅在相关宏尚未定义时启用后续声明。
#define WEAPON_STRIKE_SOLVER_H_  // 定义头文件保护或当前平台的编译开关。
// ============================================================================
// 武器攻击方案智能求解器（遗传算法决策核）
// ============================================================================
// 用法：
//   StrikeConfig config;                       // 部署级配置（构造即内置默认）
//   StrikeSolver solver(config);
//   solver.SetWeapons(weapons);                // 校验，非法抛 std::invalid_argument
//   solver.SetParams(params);                  // 任务级覆盖（可选）
//   StrikePlan plan;
//   std::string error;
//   if (solver.Solve(&plan, &error)) { 使用 plan ... }
//
// 决策核：遗传算法搜索"每型几发 + 攻击模式"（静态组合选优）。
//   染色体 = [x₁..x_N, m]；适应度 = 内部评分（带记忆化）；
//   锦标赛选择 + 均匀交叉 + 变异 + 精英保留；确定性（同种子同结果）。
//
// 内部聚合与结果映射：
//   输入仍使用原 StrikeWeapon 列表；求解前按非空 weapon_model 合并库存，
//   求解后再按原输入顺序映射回实际输入记录，保持公开调用和结果类型不变。
// ============================================================================

#include <map>  // 引入型号查找和适应度缓存。
#include <cstddef>  // 使用 std::size_t 保存输入记录下标
#include <limits>  // 引入数值范围和非法得分哨兵。
#include <string>  // 引入型号及错误文本。
#include <vector>  // 引入弹药列表和数量向量。

#include "StrikeRandom.h"  // 引入确定性随机数实现。
#include "WeaponStrikeEvaluator.h"  // 引入评分及指标计算。
#include "WeaponStrikeTypes.h"  // 引入输入、参数和结果数据类。

namespace weapon_strike_native {  // 声明隔离实现或测试辅助代码的命名空间。

class StrikeSolver {  // 声明StrikeSolver 的数据结构或接口。
public:  // 以下成员供调用方使用。
    explicit StrikeSolver(const StrikeConfig& config);  // 声明或实现接口：当前接口。

    // 设置可用武器列表。非法输入抛 std::invalid_argument（中文原因）：
    //   概率越界/当量为负/精度越界/可用数量为负/全零可用等。
    // 非空型号相同的记录会在内部合并，库存为各记录 available_count 之和；
    // 推荐使用不带数量的单发构造函数；旧式显式库存构造函数继续兼容。
    // 同型号记录的 WeaponType 必须一致；类型零兼容旧输入，类型一至四参与资源惩罚。
    void SetWeapons(const std::vector<StrikeWeapon>& weapons);  // 将武器记录交给统一的输入校验和型号聚合流程。

    // 任务级参数覆盖（齐射占比/权重/种子；未设置项用默认值）
    void SetParams(const StrikeParams& params);  // 提交并校验本次生效的任务参数。

    // 求解。返回 true 时 plan 为完整方案卡；返回 false 时 error 带中文原因。
    bool Solve(StrikePlan* plan, std::string* error);  // 声明或实现接口：执行遗传搜索并组装结果。

    // 最近一次 Solve 的统计
    const StrikeSolverStats& LastStats() const { return m_stats; }  // 返回最近一次求解统计，不会修改对象。

    // 模式中文名（1 齐射 / 2 连射 / 3 混合）
    static std::string ModeName(int mode);  // 声明或实现接口：将模式编号转换为中文名称。

private:  // 以下成员仅供类内部实现使用。
    // ---- 内部个体：数量向量 + 模式 + 得分 ----
    struct Individual {  // 声明Individual 的数据结构或接口。
        std::vector<int> counts;  // 声明或计算各型号所选数量。
        int mode;  // 声明或计算攻击模式。
        double score;  // 声明或计算将模式编号转换为中文名称所需的当前数据。
        Individual() : mode(1), score(-std::numeric_limits<double>::infinity()) {}  // 续接将模式编号转换为中文名称的参数、表达式或声明。
        Individual(const std::vector<int>& c, int m)  // 续接将模式编号转换为中文名称的参数、表达式或声明。
            : counts(c), mode(m), score(-std::numeric_limits<double>::infinity()) {}  // 续接当前构造初始化或条件取值表达式。
        Individual(const std::vector<int>& c, int m, double s)  // 续接将模式编号转换为中文名称的参数、表达式或声明。
            : counts(c), mode(m), score(s) {}  // 续接当前构造初始化或条件取值表达式。
    };  // 结束当前代码块或初始化列表。

    // 适应度（带记忆化；n=0 记非法低分）
    double Fitness(const std::vector<int>& counts, int mode);  // 声明或实现接口：校验并计算带缓存的候选适应度。

    // 齐射/连射拆分（四舍五入 + 边界钳制）
    void SplitMixed(int n, int* n1, int* n2) const;  // 声明或实现接口：按占比拆分混合模式的两段发数。

    // 打击顺序排序（策略见 config）
    void OrderRounds(std::vector<const StrikeWeapon*>& rounds) const;  // 声明或实现接口：按配置确定原始弹药的输出顺序。

    // 单发引用列表构造（数量向量 → 逐发指针）
    void BuildRounds(const std::vector<int>& counts,  // 续接将型号数量向量展开为组属性引用的参数、表达式或声明。
                     std::vector<const StrikeWeapon*>* rounds) const;  // 声明或计算逐发属性引用。

    // 按聚合数量向量从原始输入记录中取出对应弹药，供最终结果映射使用。
    void BuildOriginalRounds(const std::vector<int>& counts,  // 续接将选用数量映射回实际原始记录的参数、表达式或声明。
                             std::vector<const StrikeWeapon*>* rounds) const;  // 声明或计算逐发属性引用。

    // 锦标赛选择（k=3）
    Individual Tournament(const std::vector<Individual>& scored, StrikeRandom& rng);  // 声明或实现接口：从随机候选中选择较优父代。

    // 同分时依次选择更少发数、更短时间、更小集中规模及稳定的数量向量。
    bool IsBetter(const Individual& a, const Individual& b) const;  // 声明或实现接口：按得分及稳定的同分规则比较两个个体。

    StrikeConfig m_config;  // 声明或续接部署配置副本。
    std::vector<StrikeWeapon> m_weapons;  // 保存按型号合并后的内部决策组。
    std::vector<StrikeWeapon> m_inputWeapons;  // 保存调用方传入的原始武器记录。
    std::vector<std::vector<std::size_t> > m_groupInputIndices;  // 保存每组对应的原始记录下标。
    StrikeParams m_params;  // 声明或续接任务参数副本。
    StrikeRandom m_rng;  // 声明或续接确定性随机发生器。
    StrikeSolverStats m_stats;  // 声明或续接最近一次求解统计。
    bool m_hasWeapons;  // 声明或续接有效库存已设置标志。

    // 适应度记忆化：避免同一 (数量向量, 模式) 重复评估
    std::map<std::pair<std::vector<int>, int>, double> m_memo;  // 声明或续接数量向量及模式的适应度缓存。
    int m_statsEvalCount;  // 声明或续接本次实际评估计数。
};  // 结束当前代码块或初始化列表。

}  // 结束求解器实现命名空间

#endif  // WEAPON_STRIKE_SOLVER_H_；结束对应的条件编译区域。
