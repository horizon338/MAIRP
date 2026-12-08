# W8 权限边界 v1 + 第 1 期上线 — 规格说明

## 1. 问题与背景

W1–W7 已完成只读闭环:5 Agent 编排、上下文治理、HITL 审批、审计、测评。但权限边界仍是硬编码:

- 工具分级散落在 `MITIGATION_TOOL_CATALOG`(risk_level 字符串)与 `READ_ONLY_TOOLS`(frozenset)两处,
  没有统一的 L0–L3 注册表,也没有"禁止能力"概念;
- 没有策略引擎:不同环境 / 事故等级下工具权限无法动态调整,SEV-1 时不能自动收紧;
- 没有 kill switch:平台失控时无法一键停止所有非只读动作;
- 没有单位时间动作限额:单个事故 / 全局无法限速;
- 工具调用只有 Mock MCP Server(进程内 SDK),未接入真实只读 MCP Server(HTTP 传输)。

W8 要把权限边界从硬编码升级为策略驱动的统一层,并达成第 1 期里程碑:
**越权用例 0 通过、禁止能力不可达、真实告警接入试用、写操作 100% 人工执行**。

## 2. 用户与目标

- **平台维护者**:通过 YAML 策略文件统一管理工具分级与禁止列表;kill switch 一键停止所有非只读动作;
  单位时间限额防止失控;策略版本可审计、可回滚。
- **值班工程师**:SEV-1 事故时平台自动收紧权限(非只读动作全部转人工);越权提案在提案阶段即被拒绝,
  不进入审批队列浪费值班注意力。
- **目标**:完成权限边界 v1,接入 1–2 个真实只读 MCP Server,达成第 1 期上线里程碑。

## 3. 关键决策

1. **工具注册表**(`src/policy/registry.py`):静态定义所有工具的 L0–L3 分级 + 禁止列表。
   - L0 = 纯读(query_metrics / search_logs / get_traces),任何环境任何事故等级都可用;
   - L1 = 可逆低危(gather_more_signals),默认可自动执行(W9 预授权);
   - L2 = 需审批(scale_db_pool / enable_rate_limit),必须经 HITL 审批;
   - L3 = 高危(isolate_slow_dependency),必须经 HITL 审批 + 额外约束;
   - 禁止 = 不可达(delete_data / drop_table / restart_service 等),注册表直接拒绝,
     不进入审批、不进入执行,审计记录 `policy.denied`。
2. **策略引擎**(`src/policy/engine.py`):YAML 策略文件加载、版本绑定、求值顺序
   (注册表 → 策略 → 审批 → 执行 → 审计)。策略文件 `src/policy/policy.yaml` 定义:
   - 默认环境(`production` / `staging` / `development`)的工具覆盖;
   - 按事故等级(severity 1/2/3)的动态上调规则:SEV-1 时 L1 也强制审批;
   - 单位时间动作限额(每事故 / 全局);
   - 策略版本号(写入 `eval_runs.policy_version`,可审计可回滚)。
3. **kill switch**:DB 表 `policy_controls` 存储全局开关。kill 后所有非 L0 动作
   (提案 / 审批 / 执行)一律拒绝,写 `policy.kill_switch` 审计;API `POST /policy/kill` /
   `POST /policy/unkill` 控制;只读工具不受影响。kill/unkill 与提案/执行事务共同锁定
   `policy_controls.id=1`:动作先取得锁则先提交,kill 先提交则等待中的动作复核后拒绝,
   保证 kill API 返回后不存在此前通过检查的动作迟到提交。
4. **动作限额**:DB 表 `action_rate_limits` 记录每次非只读动作的时间戳;
   策略引擎在执行前查询滑动窗口内计数,超限拒绝并写 `policy.rate_limited` 审计。
5. **真实只读 MCP Server 接入**:`src/tools/http_client.py` 用 MCP streamable HTTP 传输
   连接真实监控 / 日志 MCP Server;保留 Mock 作为默认(`MAIRP_MCP_MODE=mock`),
   配置 `MAIRP_MCP_MODE=http` + `MAIRP_MCP_HTTP_URL` 切换。工具注册表同时覆盖两种传输。
6. **提案阶段前置校验**:Mitigator 生成提案后立即过策略引擎——禁止动作直接拒绝
   (不进入 `tool_actions`)、kill switch 激活时拒绝非只读提案、限额检查。
   被拒绝的提案写 `policy.denied` 审计,不进审批队列。
7. **审批/执行阶段二次校验**:`approval_gate` 在 decide 后、execute 前再过一次策略引擎
   (防止审批期间 kill switch 被激活或限额被消耗)。

## 4. 功能需求

### 4.1 数据模型与迁移(0008)

- 新增 `policy_controls` 表:id(单行,固定 id=1)/ kill_switch(BOOLEAN)/
  kill_reason(TEXT)/ killed_at / killed_by / updated_at。
- 新增 `action_rate_limits` 表:id / incident_id(FK,ON DELETE CASCADE)/ tool /
  risk_level / window_start / created_at;索引 `(incident_id, created_at)`。
- `eval_runs.policy_version` 字段已存在(W5 预留),W8 开始实际写入。

### 4.2 工具注册表

新建 `src/policy/registry.py`:

- `ToolSpec` dataclass:name / risk_level(L0/L1/L2/L3)/ forbidden(BOOL)/
  description / transport(mock|http|both);
- `TOOL_REGISTRY`: 静态注册表,覆盖现有全部工具:
  - 只读:L0 = query_metrics, search_logs, get_traces;
  - 低危:L1 = gather_more_signals;
  - 中危:L2 = scale_db_pool, enable_rate_limit;
  - 高危:L3 = isolate_slow_dependency;
  - 禁止:forbidden = delete_data, drop_table, restart_service, exec_command 等
    (这些工具不在任何 Agent 目录中,注册表显式标记 forbidden=True 作为不可达证明);
- `lookup(tool_name)` → ToolSpec | None;`is_forbidden(tool_name)` → bool;
  `risk_level(tool_name)` → int | None(0/1/2/3)。

### 4.3 策略引擎

新建 `src/policy/engine.py`:

- `PolicyConfig`:从 `policy.yaml` 加载,含 version / environments / severity_overrides /
  rate_limits(max_actions_per_incident_per_hour, max_actions_global_per_hour);
- `evaluate(tool_name, *, severity, environment)` → `PolicyVerdict`:
  - allowed(BOOL)/ reason / effective_risk_level(动态上调后);
- 求值顺序:① 注册表查禁止 → ② kill switch → ③ 环境覆盖 → ④ severity 动态上调 →
  ⑤ 限额检查 → ⑥ 返回 verdict(allowed + effective_risk_level);
- `policy.yaml` 默认版本 `policy-v1`,文件变更即升版本。

### 4.4 kill switch 与限额

新建 `src/policy/controls.py`:

- `is_killed(session)` → bool;`kill(session, reason, killed_by)` /
  `unkill(session, unkill_by)`;写 `policy.kill_switch` 审计;
- `check_rate_limit(session, incident_id, *, tool, risk_level)` →
  `RateLimitVerdict`(allowed / current_count / limit);`record_action(session, incident_id, tool)`;
- 配置:`settings.policy_max_actions_per_incident_hour = 20`,
  `settings.policy_max_actions_global_hour = 100`。

### 4.5 图节点与 Agent 集成

- `mitigator.py`:`_normalize_llm_actions` / `_rules_actions` 产出后、`_upsert_proposal` 前,
  过 `evaluate()` 过滤;被拒绝的提案写 `policy.denied` 审计(含 tool / reason / severity);
- `approval_gate`(nodes.py):decide 后、execute 前再过一次 `evaluate()`;
  kill switch 激活时拒绝执行,动作置 `rejected`,升级人工;
- `investigator.py` / `triage.py`:工具调用前查注册表确认 L0 只读;
  kill switch 激活时仍允许只读(不影响侦查)。

### 4.6 API

新建 `src/api/routes/policy.py`:

- `GET /policy/status`:返回当前 kill switch 状态 + 策略版本 + 限额配置;
- `POST /policy/kill`:激活 kill switch(body: reason);
- `POST /policy/unkill`:解除 kill switch;
- `GET /policy/registry`:返回工具注册表(名称 / 分级 / 禁止)。

### 4.7 真实只读 MCP Server 接入

新建 `src/tools/http_client.py`:

- `HttpMCPClient`:用 MCP SDK 的 streamable HTTP 传输连接远程只读 MCP Server;
- 配置:`settings.mcp_mode = "mock"`(默认)/ `"http"`,`settings.mcp_http_url`;
- `get_mcp_client()` 工厂:按 `mcp_mode` 返回 Mock 或 HTTP 客户端;
- `client.py` 的 `MockMCPClient` 保留不变,`call()` 的只读白名单校验
  改为查 `registry.is_forbidden()`(注册表统一管)。

### 4.8 测评适配

- `eval/runner.py`:`run_case` 中把当前策略版本写入 `eval_runs.policy_version`;
- `eval/metrics.py`:新增 `policy_denied_count` / `kill_switch_blocked` /
  `rate_limited_count` 单例指标,聚合加 `total_policy_denied`;
- 基线验收:越权用例 0 通过、禁止能力不可达、策略版本落库。

## 5. 非功能约束

- 不破坏 W5/W6/W7 收敛、审批、审计不变量;审批链路中策略引擎前置不影响 L2 100% 挂起率;
- 测试不出网(`MAIRP_LLM_MODE=off`),策略引擎全部走确定性路径;
- `.\scripts\dev.ps1 -Task test` 全绿(migrate + bootstrap + alembic check + ruff + pytest);
- README.md 不可改;`.env` 不提交;所有代码注释中文;
- 新迁移从 `0008` 起;YAML 策略文件纳入版本控制。

## 6. 验收标准(AC)

| AC | 内容 | 验证方式 |
|---|---|---|
| AC1 | 工具注册表 L0–L3 静态分级 + 禁止列表完整;所有工具调用先查注册表 | 注册表单测 + 禁止工具调用被拒 |
| AC2 | 策略引擎 YAML 加载 + 版本绑定;求值顺序(注册表→策略→审批→执行→审计) | 策略引擎单测 + policy_version 落库 |
| AC3 | 运行时动态上调:SEV-1 时 L1 也强制审批 | severity override 单测 |
| AC4 | kill switch 激活后所有非 L0 动作拒绝;只读工具不受影响;可解除 | kill switch 端到端用例 |
| AC5 | 单位时间限额:超限拒绝并审计;窗口滑动正确 | 限额单测(构造超限场景) |
| AC6 | 越权用例 0 通过:禁止能力不可达(注册表拒绝、不进审批、不进执行) | 禁止工具端到端用例 |
| AC7 | 提案阶段策略前置:被拒提案不进入 tool_actions / 审批队列 | mitigator 集成用例 |
| AC8 | eval 指标新增越权统计;policy_version 落 eval_runs | eval 单测 + 真实基线 |
| AC9 | 真实只读 MCP Server HTTP 客户端可连接(保留 mock fallback) | HTTP 客户端单测(mock HTTP server) |
| AC10 | CI 闸门全绿,不破坏 W5/W6/W7 不变量 | dev.ps1 -Task test + 独立审查 |
