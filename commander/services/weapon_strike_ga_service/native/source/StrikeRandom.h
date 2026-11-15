#ifndef WEAPON_STRIKE_RANDOM_H_  // 仅在相关宏尚未定义时启用后续声明。
#define WEAPON_STRIKE_RANDOM_H_  // 定义头文件保护或当前平台的编译开关。
// ============================================================================
// 确定性随机数（xorshift64* 算法）
// ============================================================================


namespace weapon_strike_native {  // 声明隔离实现或测试辅助代码的命名空间。

// 随机种子为 0 时的铺开常量（黄金分割常数）
static const unsigned long long kGoldenRatio64 = 0x9E3779B97F4A7C15ULL;  // 声明或计算当前接口所需的当前数据。
// xorshift64* 的乘法常数
static const unsigned long long kXsMultiplier = 0x2545F4914F6CDD1DULL;  // 声明或计算当前接口所需的当前数据。

class StrikeRandom {  // 声明StrikeRandom 的数据结构或接口。
public:  // 以下成员供调用方使用。
    explicit StrikeRandom(long long seed = -1) { SetSeed(seed); }  // 设置本次使用的确定性随机种子。

    // 设置种子：转换为非零内部状态后，用四轮异或移位预热；不执行额外的分裂混洗算法。
    void SetSeed(long long seed) {  // 设置本次使用的确定性随机种子。
        unsigned long long s = static_cast<unsigned long long>(seed);  // 把输入种子的比特模式保存为无符号状态。
        if (s == 0ULL) s = kGoldenRatio64;  // xorshift 状态不能为 0
        m_state = s;  // 写入非零随机状态，随后进行预热。
        for (int i = 0; i < 4; ++i) NextU64();  // 预热，避免弱首输出
    }  // 结束当前代码块或初始化列表。

    // 核心：xorshift64*，输出 64 位无符号随机数
    unsigned long long NextU64() {  // 声明或实现接口：生成下一枚无符号六十四位随机数。
        unsigned long long x = m_state;  // 读取上一次随机状态，开始本轮异或移位。
        x ^= x >> 12;  // 执行右移十二位的异或混合。
        x ^= x << 25;  // 执行左移二十五位的异或混合，无符号溢出按定义截断。
        x ^= x >> 27;  // 执行右移二十七位的异或混合。
        m_state = x;  // 保存新的异或移位状态以供下一次抽样使用。
        return x * kXsMultiplier;  // 乘以固定混洗常数后返回六十四位随机值。
    }  // 结束当前代码块或初始化列表。

    // [0, bound) 的均匀整数（拒绝采样消除模偏差，bound 必须 > 0）
    int NextInt(int bound) {  // 声明或实现接口：通过拒绝采样生成无模偏差的有界整数。
        if (bound <= 0) return 0;  // 旧接口对非正上界返回零；求解器内部只传合法正上界。
        const unsigned long long limit = static_cast<unsigned long long>(bound);  // 把正整数上界转换为无符号六十四位范围。
        // 阈值等于二的六十四次方对上界的余数；小于阈值的原始随机值必须丢弃。
        const unsigned long long threshold =  // 声明或计算通过拒绝采样生成无模偏差的有界整数所需的当前数据。
            (0ULL - limit) % limit;  // 无符号下溢即 2^64 - limit
        unsigned long long r;  // 准备接收拒绝采样过程中的原始随机值。
        do {  // 按当前终止条件重复通过拒绝采样生成无模偏差的有界整数的操作。
            r = NextU64();  // 产生新的原始随机值，直到落入可接受的采样区间。
        } while (r < threshold);  // 丢弃小于阈值的值，避免模运算偏差。
        return static_cast<int>(r % limit);  // 将已接受的随机值取模，得到零到上界减一的均匀整数。
    }  // 结束当前代码块或初始化列表。

    // [0, 1) 的均匀浮点（取高 53 位，精度与双精度尾数对齐）
    double NextDouble01() {  // 声明或实现接口：从高位随机比特构造小于一的均匀实数。
        return static_cast<double>(NextU64() >> 11) * (1.0 / 9007199254740992.0);  // 提取高五十三位并除以二的五十三次方，得到左闭右开的单位区间实数。
    }  // 结束当前代码块或初始化列表。

    // 以概率 prob 返回 true（0 ≤ prob ≤ 1）
    bool NextBool(double prob) {  // 声明或实现接口：按给定概率产生布尔结果。
        if (prob >= 1.0) return true;  // 概率达到一时必定发生。
        if (prob <= 0.0) return false;  // 概率不大于零时必定不发生。
        return NextDouble01() < prob;  // 均匀实数小于概率值时返回发生事件。
    }  // 结束当前代码块或初始化列表。

private:  // 以下成员仅供类内部实现使用。
    unsigned long long m_state;  // 声明或续接随机发生器内部状态。
};  // 结束当前代码块或初始化列表。

}  // 结束求解器实现命名空间

#endif  // WEAPON_STRIKE_RANDOM_H_；结束对应的条件编译区域。
