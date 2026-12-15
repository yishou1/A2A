# 离线民用网格航路预览

`civil_grid_route_preview:1.0.0/python_http_service` 使用八方向 A*，保留完整的网格航点。
它在三个内置的虚构网格上运行。行列从 0 开始，路线长度以格为单位。
演示服务与算法库都监听本机地址，使用独立注册表。

## 启动

在此工作区的 WSL 终端运行。Python 复用算法服务环境，网关使用本分支编译的
`algorithmrepo/build/algolib_server`，本包无需 ONNX Runtime 或模型权重。

~~~bash
cd algorithmrepo
python services/civil_grid_route_preview/app/main.py
~~~

在另一个 WSL 终端，从同一个 `algorithmrepo` 目录启动独立网关。

~~~bash
./build/algolib_server --host 127.0.0.1 --port 18088 \
  --registry .algolib/civil-grid-preview-registry.json \
  --execution-log .algolib/civil-grid-preview-executions.jsonl
~~~

在第三个终端，从同一个 `algorithmrepo` 目录注册并激活。

~~~bash
curl -fsS -X POST http://127.0.0.1:18088/algorithms/register \
  -H 'Content-Type: application/json' \
  -d '{"package_or_card_path":"examples/civil_grid_route_preview/1.0.0"}'

curl -fsS -X POST -H 'Content-Type: application/json' -d '{}' \
  http://127.0.0.1:18088/algorithms/civil_grid_route_preview/1.0.0/python_http_service/activate
~~~

打开 [本机预览页](http://127.0.0.1:9079/preview)，选地图和载体，再依次点起点、
终点和「规划路线」。页面请求经演示服务转到算法库的统一 `/run`。

也可以直接发送样例请求：

~~~bash
curl -fsS http://127.0.0.1:18088/run -H 'Content-Type: application/json' \
  --data-binary @examples/civil_grid_route_preview/1.0.0/golden_cases/case_001_request.json
~~~

## 可选通行规则

按 `map_id` 和 `vehicle_type` 配置额外禁行格，见 [规则文件样例](rules.example.json)。
需要启用时，从 `algorithmrepo` 目录启动服务并传入文件路径：

~~~bash
CIVIL_GRID_RULES_PATH=examples/civil_grid_route_preview/1.0.0/rules.example.json \
  python services/civil_grid_route_preview/app/main.py
~~~

未设置路径或没有匹配的条目时使用内置网格。显式配置的文件缺失或无效时返回配置错误。
编辑规则文件后重启服务以重新加载。页面显示实际使用的网格，算出路线后显示「规划完成」。

## 返回与测试

- `status: ok` 返回全部航点和路线总长度。当前距离代价等于路线长度。
- `no_path` 表示起点和终点不连通，航点数组为空。
- `invalid_endpoint` 表示起点或终点落在障碍格或超出地图，`reason` 说明原因。
- 未知地图、额外字段或错误字段类型属于 Schema 错误。
- `rules_applied` 表示是否匹配到通行规则，仅用于接口诊断。

完整的接口约定见 [服务契约](service_contract.md)，固定请求与响应放在 [样例目录](golden_cases/)。

用现有测试环境运行：

~~~bash
python -m pytest tests/python/test_civil_grid_route_preview.py -q
~~~

演示服务运行时，可以用仓库统一脚本完成算法包严格验收并留存报告：

~~~bash
python scripts/accept_all_algorithms.py --algorithm civil_grid_route_preview \
  --strict --runtime --forbid-fallback --algolib build/algolib \
  --report-dir build/civil-grid-route-acceptance
~~~
