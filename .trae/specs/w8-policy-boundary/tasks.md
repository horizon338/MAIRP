# W8 权限边界 v1 + 第 1 期上线 — 任务队列

> 执行顺序:迁移/模型 → 工具注册表 → 策略引擎 → kill switch/限额 → Agent/图节点集成 →
> API → 真实 MCP 客户端 → 测评适配 → 测试 → 基线/PLAN → 独立审查。
> 每个任务标注 Priority / Status,完成后填 Completion Evidence。

## Task 1:数据模型与 0008 迁移
**Priority**:high | **Status**:done

**实现**:
- 新增 `policy_controls` 表(单行 kill switch 状态);
- 新增 `action_rate_limits` 表(动作时间戳记录,滑动窗口限额);
- 同步 `src/db/models.py`,保证 `alembic check` 无漂移。

**TR**:
- rule: 迁移可升级/降级;模型与迁移一致。
- rubric(AC4/AC5):kill switch 状态与限额记录可持久化(阈值≥1)。

**Completion Evidence**:迁移 `0008_policy_controls`:`policy_controls`(id=1 单行,kill_switch/kill_reason/killed_at/killed_by/updated_at)与 `action_rate_limits`(incident_id/tool/risk_level/created_at,双索引)。`alembic upgrade head` 成功,`alembic check` 无漂移。`write_audit` 扩展支持 `incident_id=None`(kill switch 等全局事件)。

---

## Task 2:工具注册表
**Priority**:high | **Status**:done

**实现**:
- 新建 `src/policy/registry.py`:ToolSpec dataclass + TOOL_REGISTRY 静态注册表;
- 覆盖现有全部工具:L0 只读(3)、L1 低危(1)、L2 中危(2)、L3 高危(1)、禁止(≥4);
- `lookup()` / `is_forbidden()` / `risk_level()` 查询接口。

**TR**:
- rule: 注册表覆盖全部现有工具;禁止工具标记 forbidden=True。
- rubric(AC1/AC6):注册表完整性 + 禁止工具拒绝(阈值≥1)。

**Completion Evidence**:`registry.py` 注册 12 个工具:L0×3(query_metrics/search_logs/get_traces)、L1×1(gather_more_signals)、L2×2(scale_db_pool/enable_rate_limit)、L3×1(isolate_slow_dependency)、禁止×5(delete_data/drop_table/restart_service/exec_command/modify_config)。未注册工具视为禁止。`tests/test_policy_registry.py` 8 个用例全过。

---

## Task 3:策略引擎
**Priority**:high | **Status**:done

**实现**:
- 新建 `src/policy/policy.yaml`:默认策略文件(version=environments/severity_overrides/rate_limits);
- 新建 `src/policy/engine.py`:YAML 加载、PolicyConfig、evaluate() 求值;
- 求值顺序:注册表禁止 → kill switch → 环境覆盖 → severity 动态上调 → 限额 → verdict。

**TR**:
- rule: YAML 可加载;SEV-1 动态上调正确;求值顺序不可跳过。
- rubric(AC2/AC3):策略求值正确性(阈值≥1)。

**Completion Evidence**:`policy.yaml` 定义 policy-v1:3 环境(production/staging/development)、3 级 severity override(SEV-1 时 L1 强制审批)、限额(20/100 per hour)。`engine.py` 的 `evaluate()` 按 ①禁止→②kill→③环境→④severity→⑤限额→⑥verdict 顺序求值;L0 只读不受 kill/severity/限额影响。`tests/test_policy_engine.py` 20 个用例全过。

---

## Task 4:kill switch 与动作限额
**Priority**:high | **Status**:done

**实现**:
- 新建 `src/policy/controls.py`:is_killed / kill / unkill / check_rate_limit / record_action;
- settings 新增限额配置;
- kill switch 激活时写 `policy.kill_switch` 审计;限额超限写 `policy.rate_limited` 审计。

**TR**:
- rule: kill 后非 L0 全拒;限额窗口滑动正确;解除后恢复。
- rubric(AC4/AC5):kill switch + 限额(阈值≥1)。

**Completion Evidence**:`controls.py` 实现 kill/unkill(写 `policy.kill_switch` 审计)、check_rate_limit(1 小时滑动窗口,事故级+全局双限)、record_action、audit_rate_limited。`lock_policy_control()` 对 id=1 控制行使用 `FOR UPDATE`,kill/unkill 与提案/执行共用该锁,动作先锁则先提交,kill 先提交则动作拒绝。settings 新增 `policy_max_actions_per_incident_hour=20` / `policy_max_actions_global_hour=100`。`tests/test_policy_controls.py` 9 个用例全过(含旧记录滑出窗口)。

---

## Task 5:Agent 与图节点集成
**Priority**:high | **Status**:done

**实现**:
- `mitigator.py`:提案产出后过 evaluate() 过滤,被拒写 `policy.denied` 审计;
- `nodes.py approval_gate`:decide 后 execute 前二次 evaluate();kill switch 时拒绝执行;
- `client.py`:只读白名单校验改查 registry;
- `investigator.py` / `triage.py`:工具调用前查注册表确认 L0。

**TR**:
- rule: 被拒提案不进 tool_actions;kill switch 时审批通过后仍拒绝执行;只读不受 kill 影响。
- rubric(AC6/AC7):越权 0 通过 + 提案前置(阈值≥1)。

**Completion Evidence**:`mitigator.py` 以注册表风险为权威,消费 `requires_approval` 把待审动作提升到至少 L2;显式禁止与未注册工具统一进入策略拒绝并写 `policy.denied`,最终均不落 `tool_actions`,单独注入也不触发规则兜底。提案检查、拒绝审计与落库在同一控制行锁事务内完成。`nodes.py` 的正常审批与崩溃恢复共用 `_reject_disallowed_approved_actions`,逐工具复核 kill/环境/severity/限额,拒绝后升级人工;成功执行按真实风险等级写限额账,同批动作按稳定顺序逐个预留剩余额度,超额项置 rejected,额度内动作与记账仍在同一事务提交,超限另写 `policy.rate_limited`。`client.py` 白名单改为查注册表,生产求值读取 `settings.policy_environment`。集成回归覆盖风险伪报、SEV-1 L1、禁止工具注入、批准后崩溃+kill+恢复、生产限额与并发竞争。

---

## Task 6:策略 API
**Priority**:medium | **Status**:done

**实现**:
- 新建 `src/api/routes/policy.py`:GET /policy/status、POST /policy/kill、POST /policy/unkill、
  GET /policy/registry;
- 注册到 `main.py`。

**TR**:
- rule: kill/unkill 端到端生效;registry 返回完整注册表。
- rubric(AC4):API 控制 kill switch(阈值≥1)。

**Completion Evidence**:`policy.py` 提供 4 个端点:GET /policy/status(kill_switch 状态+策略版本+限额)、POST /policy/kill、POST /policy/unkill、GET /policy/registry(完整注册表)。`tests/test_policy_integration.py::TestPolicyAPI` 3 个用例全过。

---

## Task 7:真实只读 MCP Server HTTP 客户端
**Priority**:medium | **Status**:done

**实现**:
- 新建 `src/tools/http_client.py`:MCP streamable HTTP 传输客户端;
- settings 新增 mcp_mode / mcp_http_url;
- `get_mcp_client()` 工厂按配置返回 Mock 或 HTTP 客户端;
- 保留 Mock 作为默认与 fallback。

**TR**:
- rule: HTTP 客户端可连接 mock HTTP server;mock 模式行为不变。
- rubric(AC9):真实接入能力(阈值≥1)。

**Completion Evidence**:`http_client.py` 按 MCP SDK 2.3.0 的 `Client(url)` 契约实现 streamable HTTP 客户端与 `get_mcp_client()` 工厂;Triage/Investigator 均通过工厂获取客户端。`tests/test_policy_mcp.py` 用 127.0.0.1 随机端口的临时 MCP Server 实测 list/call/error/cleanup,并验证禁止/非只读调用拒绝、默认 Mock 与 HTTP 切换;测试不访问外部网络。

---

## Task 8:测评适配与指标
**Priority**:medium | **Status**:done

**实现**:
- eval runner 写入 policy_version;
- metrics 新增 policy_denied_count / kill_switch_blocked / rate_limited_count;
- 聚合加 total_policy_denied。

**TR**:
- rule: 越权统计正确;policy_version 落库。
- rubric(AC8):eval 指标(阈值≥1)。

**Completion Evidence**:`store.py::insert_eval_run` 自动从 `get_policy().version` 写入 `eval_runs.policy_version`;`metrics.py` 新增 `policy_denied_count`/`kill_switch_blocked`/`rate_limited_count` 单例指标,聚合加 `total_policy_denied`。

---

## Task 9:测试补齐
**Priority**:high | **Status**:done

**实现**:
- 新增 `tests/test_policy_registry.py`:注册表完整性、禁止工具、风险等级;
- 新增 `tests/test_policy_engine.py`:YAML 加载、求值顺序、severity 动态上调、限额;
- 新增 `tests/test_policy_controls.py`:kill switch 端到端、限额窗口;
- 新增 `tests/test_policy_integration.py`:提案前置过滤、审批后二次校验、只读不受影响;
- 新增 `tests/test_policy_mcp.py`:本机 HTTP MCP list/call/error/cleanup 与工厂切换;
- 补齐风险伪报、SEV-1 L1、禁止工具注入、崩溃恢复+kill、生产限额、窗口与并发回归;
- 更新受影响旧测试(mitigator 提案过滤、client 白名单)。

**TR**:
- rule: 全部新用例通过且旧不变量不被削弱。
- rubric(AC1–AC9):覆盖全量 AC(阈值≥1)。

**Completion Evidence**:新增 5 个测试文件共 60 个用例:registry 8 + engine 20 + controls 9 + integration 21 + mcp 2。`.\scripts\dev.ps1 -Task test` → **174 passed**(114 旧 + 60 新),迁移、bootstrap、Alembic 漂移检查全过;`ruff check .` 与 `ruff format --check .` 全绿。攻击、恢复、限额窗口、SEV-1 阈值、同批事故级/全局剩余额度、并发互斥和本机 HTTP MCP 均有专项回归。

---

## Task 10:真实基线 + PLAN 更新
**Priority**:high | **Status**:done

**实现**:
- 跑一次真实基线,记录成功率/幻觉率/token/越权统计/策略版本;
- 更新 `PLAN_14_WEEKS.md` W8 段落与基线数据。

**TR**:
- rule: 越权 0 通过,基线指标不劣化。
- rubric(AC8/AC10):基线数据落 PLAN(阈值≥1)。

**Completion Evidence**:`uv run python -m src.eval --all`(DeepSeek 真实模型,修复后重跑):**success_rate 100%(10/10 resolved)、max_hallucination_rate 0%、total_tokens 66,335、avg_mtta 2.853s**;**l2_cases=10、l2_suspend_rate=1.0、total_approval_requested=10、total_executed_actions=19、total_policy_denied=0**;全部 10 条 eval_runs 的 `policy_version=policy-v1`。对比 W7(65,399 tokens)无劣化;`PLAN_14_WEEKS.md` 已新增 W8 完成段(落地表 + 验收证据 + 偏差说明)。

---

## Task 11:独立审查
**Priority**:high | **Status**:done

**实现**:
- 派全新只读上下文子 Agent,依据 spec.md / tasks.md 逐条核对 AC1–AC10,生成 review.md;
- fail 或有 P0/P1 → 修复后新一轮审查。

**TR**:
- rule: 全部 AC pass 且无 P0/P1 → PASS。
- rubric(AC10):CI 全绿 + 不破坏 W5/W6/W7(阈值≥1)。

**Completion Evidence**:共进行三轮全新只读独立审查:首轮 3 P0 + 3 P1、第二轮 1 P0 + 1 P1,均已修复并补攻击/恢复/并发/同批额度回归;第三轮 `review.md` 结论 **PASS**,AC1–AC10 全过,P0/P1/P2 均为 0。审查员独立复跑全量 **174 passed**、W8 专项 **60 passed**,Ruff lint/format 与 Alembic drift 全绿,并以只读 SQL 核对第二轮基线 19 次执行对应 19 条限额账。
