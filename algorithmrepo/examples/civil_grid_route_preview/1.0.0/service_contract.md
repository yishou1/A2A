# 民用网格航路预览服务契约

算法标识为 `civil_grid_route_preview`，版本为 `1.0.0`，后端为 `python_http_service`。
本包供本机离线预览使用。三张网格是服务内置的虚构样例。

## 接口

服务监听 `127.0.0.1:9079`，通过 `GET /health` 检查可用性，
通过 `GET /metadata` 查看包标识和版本，通过 `POST /predict` 执行算法。
独立的算法库网关通过 `POST /run` 代理调用。启动、注册和示例命令见 [README](README.md)。

请求可参考 [样例请求](golden_cases/case_001_request.json)。`inputs` 包含：

| 字段 | 格式 |
| --- | --- |
| `map_id` | 内置网格标识，可选 `open`、`detour`、`separated` |
| `start`、`goal` | 从 0 开始的整数 `row`、`col`，地图为 6 行 8 列 |
| `vehicle_type` | 可选，`aircraft` 表示飞机，`vessel` 表示船舶 |

`params` 可省略。省略 `vehicle_type` 时使用内置网格。

## 通行规则

服务通过 `CIVIL_GRID_RULES_PATH` 读取本地 JSON 文件。文件为数组，每个条目包含
`map_id`、`vehicle_type` 和 `blocked_cells`。每个地图与载体类型的组合最多有一个条目，
其中 `blocked_cells` 的格点必须在对应地图范围内。条目中的禁行格叠加到内置网格。
未设置路径或找不到对应条目时按内置网格计算。参见 [配置样例](rules.example.json)。

`GET /preview/maps?vehicle_type=vessel` 返回与规划相同的网格。已加载的规则在服务重启后更新。
显式指定的文件缺失或无效时，原生 `/predict` 返回 HTTP 200 和
`ok=false`、`error.code=RuleConfigurationError`，`/preview/maps` 返回 HTTP 503。

## 返回

响应封装包含 `ok`、`outputs`、`usage` 和错误信息，格式见
[样例响应](golden_cases/case_001_response.json)。`outputs` 的完整字段见 [输出 Schema](output.schema.json)。

- `status=ok` 时，`waypoints` 按走格顺序返回每个格点，包括起点和终点。
  横竖一步长 1 格，斜向一步长 √2 格。两个长度字段均为这条路线的总长，保留 6 位小数。
  同格规划返回一个航点，长度为 0。
- `status=no_path` 时，原因是 `disconnected`，航点为空，长度为 null。
- `status=invalid_endpoint` 时，原因区分起点或终点越界或被阻挡，航点为空，长度为 null。
- `rules_applied` 表示是否匹配到地图和载体类型对应的规则条目。匹配到空禁行列表也返回 `true`。
- 请求不符合输入 Schema 时，业务结果以前的 HTTP 校验返回 422。

接口通过 `request_id` 和 `trace_id` 关联执行记录。耗时是实际运行时字段，
固定响应样例只保存可复现的结果。
