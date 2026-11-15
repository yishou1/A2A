"""三个演示剧本共用的攻击方案生成适配。"""  # 前端、算法库和原生核心共享一条真实调用链。
import json  # 通过算法库公开 JSON 接口交换数据。
import os  # 保留部署级地址覆盖能力。
import urllib.request  # 标准库 HTTP 客户端，不要求客户端安装开发环境。
import uuid  # 为每次调用生成唯一编号，便于定位执行日志。
import zlib  # 从剧本和目标编号生成可复现种子。
DEFAULT_ALGORITHM_URL = 'http://127.0.0.1:8088/run'  # 演示必须走算法库统一入口。
def _weapon_specs():  # 仿真属性从现有目录取值，不在请求中填零兜底。
    from amos_platform.data.scenario_repository import WEAPON_CATALOG  # 延迟加载避免目录与适配层循环引用。
    return {name: {'p_kill': item.p_kill, 'tnt_equivalent_kg': item.tnt_equivalent_kg, 'precision_m': item.precision_m, 'range_nm': item.range_nm, 'weapon_type': getattr(item, 'algorithm_weapon_type', 0)} for name, item in WEAPON_CATALOG.items()}  # 未明确编号的旧目录使用兼容类型零，不从含混分类推断。
def build_weapon_strike_advisories(scenario, snapshot):  # 在三个剧本的方案生成节点统一执行。
    policy = scenario.get('engagement_policy') or {}  # 读取剧本已定义的参与平台和目标限制。
    allowed_assets = set(map(str, policy.get('authorized_asset_ids') or []))  # 仅允许剧本指定的平台进入候选。
    allowed_weapons = set(map(str, policy.get('authorized_weapons') or []))  # 仅使用剧本允许的武器型号。
    protected = [str(value).upper() for value in policy.get('protected_classifications') or []]  # 延续原演示的民用目标过滤规则。
    live = {str(item.get('id') or item.get('asset_id') or ''): item for item in snapshot.get('own_asset_poses') or [] if isinstance(item, dict)}  # 使用当前快照而不是剧本初始库存。
    remaining = {(asset, name): int(count) for asset, row in live.items() for name, count in (row.get('weapon_inventory') or {}).items()}  # 本批次按真实平台分别维护剩余库存。
    assignments = policy.get('target_engagements') or {}  # 有明确逐目标参与者时必须使用对应列表。
    common = (policy.get('coordinated_engagement') or {}).get('participants') or []  # 否则使用剧本声明的协同参与者。
    if not common:  # 没有协同列表时从当前平台的武器列表构造候选。
        common = [{'asset_id': row.get('asset_id'), 'weapon_name': name} for row in scenario.get('assets') or [] for name in row.get('weapons') or []]  # 后续仍执行权限与实时库存检查。
    tracks = sorted((row for row in snapshot.get('fused_tracks') or [] if isinstance(row, dict)), key=lambda row: str(row.get('track_id') or row.get('id') or ''))  # 固定顺序保证相同输入的分配可复现。
    specs, plans = _weapon_specs(), []  # 读取单发属性并准备逐目标方案。
    for track in tracks:  # 每次调用只规划当前已识别的游戏航迹。
        target = str(track.get('track_id') or track.get('id') or '')  # 使用可见航迹编号关联结果。
        classification = str(track.get('classification') or 'UNKNOWN').upper()  # 未识别目标不生成攻击方案。
        if not target or classification == 'UNKNOWN' or any(value in classification for value in protected):  # 延续原演示的目标资格约束。
            continue  # 不将不合格目标送入求解器。
        assignment = assignments.get(target) or {}  # 不读取仿真隐藏真值字段匹配目标。
        participants = assignment.get('participants') or ([assignment] if assignment.get('asset_id') else common)  # 优先逐目标声明，兼容单参与者写法。
        weapons, sources, seen = [], {}, set()  # 保存求解器候选和平台库存映射。
        for item in participants:  # 按剧本指定的参与者顺序分配稳定编号。
            asset, name = str(item.get('asset_id') or ''), str(item.get('weapon_name') or '')  # 读取当前候选的平台和型号。
            pair = (asset, name)  # 同平台同武器只能计入一次。
            if pair in seen or (allowed_assets and asset not in allowed_assets) or (allowed_weapons and name not in allowed_weapons):  # 排除重复或未纳入剧本的平台武器。
                continue  # 不扩大可用库存。
            seen.add(pair)  # 防止同一参与者在多个列表中重复出现。
            if str((live.get(asset) or {}).get('status') or '').lower() not in ('active', 'operational', 'holding'):  # 当前不可用平台不能参与。
                continue  # 不使用剧本初始状态掩盖实时故障。
            count, spec = remaining.get(pair, 0), specs.get(name)  # 已分配给前面目标的发数不可重复使用。
            if count <= 0 or spec is None:  # 缺少完整目录属性时不构造零值武器。
                continue  # 不生成虚假的可行候选。
            index = len(weapons) + 1  # 每个平台型号拥有唯一输入编号，便于回溯。
            weapons.append({'weapon_id': index, 'weapon_model': name, 'weapon_type': spec['weapon_type'], 'hit_probability': spec['p_kill'], 'tnt_kg': spec['tnt_equivalent_kg'], 'precision_m': spec['precision_m'], 'min_range_m': 0.0, 'max_range_m': spec['range_nm'] * 1852.0, 'available_count': count})  # 显式库存使用正式核心保留的兼容输入。
            sources[str(index)] = pair  # 求解后逐一映射回原平台。
        if not weapons:  # 不可规划的目标明确标记，不能沿用上次成功结果。
            plans.append({'target_id': target, 'status': 'unavailable', 'error': '当前没有符合剧本约束且库存充足的候选武器'})  # 前端能够看见库存不足原因。
            continue  # 继续检查本批次其他目标。
        call_id = 'amos-strike-' + uuid.uuid4().hex  # 唯一调用编号贯穿算法库执行日志。
        seed = zlib.crc32(('%s:%s' % (scenario.get('default_seed', 0), target)).encode('utf-8')) & 0x7fffffff  # 固定剧本目标种子便于复核。
        payload = {'algorithm_id': 'weapon_strike_ga_service', 'version': '1.0.0', 'backend_type': 'python_http_service', 'request_id': call_id, 'trace_id': call_id, 'inputs': {'target_id': target, 'weapons': weapons}, 'params': {'seed': seed}}  # 与外部游戏调用同一个公开接口。
        request = urllib.request.Request(os.environ.get('WEAPON_STRIKE_RUN_URL', DEFAULT_ALGORITHM_URL), data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8'), headers={'Content-Type': 'application/json'}, method='POST')  # 算法库负责校验与服务路由。
        try:  # 业务失败必须反馈到当前目标，不能伪装就绪。
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=20) as response:  # 本机通信绕过环境代理，等待预算覆盖服务求解预算。
                envelope = json.loads(response.read().decode('utf-8'))  # 读取统一响应信封。
            outputs = envelope.get('outputs')  # 只接受真实算法库返回的结果。
            if not envelope.get('ok') or not isinstance(outputs, dict) or outputs.get('solver_implementation', {}).get('engine') != 'native_cpp14':  # 防止旧服务或错误信封被当成最新算法结果。
                raise ValueError(str(envelope.get('error') or '服务未返回最新原生核心结果'))  # 保留底层错误说明。
            used, allocated, deductions = 0, [], {}  # 先完整校验，再提交本批次库存扣减。
            for key, quantity in (outputs.get('selected_weapons') or {}).items():  # 读取正式求解器选择的编号和发数。
                if key not in sources or isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:  # 错误编号或非法计数必须拒绝。
                    raise ValueError('求解结果包含无效武器编号或数量')  # 不将无效结果交给后续规划。
                pair = sources[key]  # 恢复平台和武器型号。
                if quantity > remaining[pair]:  # 验证本批次剩余库存上限。
                    raise ValueError('求解结果超过当前平台剩余库存')  # 拒绝超库存方案。
                deductions[pair] = quantity  # 本次成功后才更新剩余库存。
                allocated.append({'asset_id': pair[0], 'weapon_model': pair[1], 'count': quantity})  # 展示实际平台、型号与选中发数。
                used += quantity  # 校验汇总数量与方案卡一致。
            if used <= 0 or used != outputs.get('weapon_count') or len(outputs.get('weapon_ids') or []) != used:  # 防止字段不一致的伪成功结果。
                raise ValueError('求解结果的逐发列表和选择数量不一致')  # 明确当前结果不可用。
            for pair, quantity in deductions.items():  # 完整结果通过校验后一次性扣减本批规划余量。
                remaining[pair] -= quantity  # 仅为方案内预留，不改变仿真真实库存或执行授权。
            plans.append({'target_id': target, 'status': 'ready', 'algorithm_id': payload['algorithm_id'], 'request_id': call_id, 'outputs': outputs, 'allocated_weapons': allocated, 'candidate_weapon_count': len(weapons), 'candidate_asset_ids': sorted({pair[0] for pair in sources.values()}), 'input_basis': {'availability': 'current simulation inventory, reserved once within this planning batch', 'tnt_kg': 'simulation catalog', 'precision_m': 'simulation catalog'}})  # 保留真实结果及可追溯调用编号。
        except (OSError, ValueError) as error:  # HTTP 错误和业务校验错误均不可静默忽略。
            plans.append({'target_id': target, 'status': 'unavailable', 'algorithm_id': payload['algorithm_id'], 'request_id': call_id, 'error': str(error)})  # 将当前失败原因交给界面展示。
    return {'algorithm_id': 'weapon_strike_ga_service', 'status': 'ready' if plans and all(row['status'] == 'ready' for row in plans) else 'unavailable', 'plans': plans}  # 整批状态与实际目标结果保持一致。
