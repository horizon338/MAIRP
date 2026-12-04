# W7 HITL 审批链路 — 任务队列

> 执行顺序:迁移/模型 → 审批服务 → 执行/通知/超时 → 图节点/路由 → API/SSE → 提案审计 → 测评适配 → 测试 → 基线/PLAN → 独立审查。
> 每个任务标注 Priority / Status,完成后填 Completion Evidence。

## Task 1:数据模型与 0007 迁移
**Priority**:high | **Status**:done

**实现**:
- `approvals` 增加 `incident_id` / `requested_at` / `expires_at` / `status` 与索引;
- 新增 `notifications` 表;
- 同步 `src/db/models.py`,保证 `alembic check` 无漂移。

**TR**:
- rule: 迁移可升级/降级;模型与迁移一致。
- rubric(AC1/AC5):审批单可按事故查询、通知可留痕(阈值≥1)。

**Completion Evidence**:迁移 `0007_hitl_approvals`:`approvals` 增加 `incident_id`(FK incidents ON DELETE CASCADE)、`request_id`、`requested_at`、`expires_at`、`status`(pending 默认)与 `(incident_id,status)` / `request_id` 索引;新增 `notifications`(channel=mock_im, recipient, subject, body, status=sent)。`alembic upgrade head` 与 `alembic check` 均无漂移。

---

## Task 2:审批服务与三路决策
**Priority**:high | **Status**:done

**实现**:
- 新建 `src/approvals/service.py`:`pending_l2_actions`、`request_approval`、
  `decide_approval`、`list_approvals`;
- 决策原子迁移(仅 pending 可决定),approve/edit 置动作 approved,reject/terminate 置 rejected;
- 写 `approval.requested` / `approval.decided` 审计,记录审批人与编辑内容。

**TR**:
- rule: 三路决策状态与审计正确;重复决策幂等;非法决策拒绝。
- rubric(AC2/AC9):三路 + 幂等 + 审计链(阈值≥1)。

**Completion Evidence**:`service.py` 以 `request_id` 分组,`decide_approval` 用 `SELECT ... FOR UPDATE` 保证整组只迁移一次;重复决策返回 `applied=False/idempotent=True`;`edit` 支持 `{"args": ...}` 与 `{"actions":[{"action_id","args"}]}`,执行前落库;`latest_request` 供 interrupt 重入复用同一请求,避免 LangGraph 节点重跑时生成第二份审批单。`tests/test_approvals.py` 覆盖 approve/edit/reject/terminate、幂等与审计细节。

---

## Task 3:mock 执行器、通知与超时 sweeper
**Priority**:high | **Status**:done

**实现**:
- 新建 `src/approvals/executor.py`:只执行 approved 动作,状态
  `approved → executing → succeeded`,写 `action.executed` / `action.result`;
- 新建 `src/approvals/notifier.py`:mock IM 通知落 `notifications` + `notification.sent`;
- 新建 `src/approvals/sweeper.py`:扫描过期 pending,原子驳回 + 通知 + 图回注 reject;
- `settings` 新增审批超时、扫描间隔、值班人配置;
- FastAPI lifespan 启动/停止 sweeper。

**TR**:
- rule: 未批准动作绝不执行;超时用例转 rejected 并通知。
- rubric(AC3/AC5):执行/结果审计 + 超时通知(阈值≥1)。

**Completion Evidence**:执行器只 select `status=approved`,mock 结果按工具名确定性返回并落 `action.executed`/`action.result`;通知写 `notifications`(recipient=oncall, channel=mock_im)与 `notification.sent`;sweeper 扫描 `pending + expires_at<=now`,整组原子驳回并回注 `reject`,单轮异常不断循环;`settings.approval_timeout_sec=900`、`approval_sweep_interval_sec=5`。`tests/test_approval_timeout.py` 两个用例通过(超时转 escalate + 通知;未过期不扫)。

---

## Task 4:图节点与路由改造
**Priority**:high | **Status**:done

**实现**:
- `approval_gate` 改为真实挂起:创建审批单 → interrupt → 按决策落库 → approve/edit 执行;
- `build.py` 增加 approval_gate 条件边:驳回/终止 → escalate;
- `runner.advance` 增加 `auto_approve` 循环(仅供回放/测试);
- `mitigator` 每条新提案写 `action.proposed` 审计(agent + prompt 版本 + analyzer)。

**TR**:
- rule: L2+ 必挂起;拒绝/终止升级;L1 不挂起。
- rubric(AC1/AC4):挂起率与升级路径(阈值≥1)。

**Completion Evidence**:`approval_gate` 先查 `status=proposed & risk>=2` 的动作,创建审批单后 `interrupt`;重入时经 `latest_request` 复用同一 `request_id` 取回 resume 值;approve/edit 调 mock 执行器,reject/terminate 置 `approval_rejected`/`approval_terminated` 并由条件边直接进 `escalate`。`advance(auto_approve=True)` 仅回放/测试使用。Mitigator 每条新提案写 `action.proposed`(含 `agent`、`prompt_version`、`analyzer`)。W5 节点序列在审批通过路径保持不变,受影响测试已按新语义改为“analyze 挂起 + resume 审批后完成”。

---

## Task 5:审批 API、pause/resume/terminate 与 SSE
**Priority**:high | **Status**:done

**实现**:
- `POST /incidents/{id}/approvals/{action_id}`、`GET /incidents/{id}/approvals`;
- `POST /pause`、`POST /resume`、`POST /terminate` 语义与 409 边界;
- SSE 改为审计增量推送审批/执行事件 + 心跳;
- `ResumeRequest` 决策与 edit 校验。

**TR**:
- rule: API 路径与 README 一致;幂等/冲突边界正确;SSE 可收到审批事件。
- rubric(AC2/AC6/AC7):API 三路 + SSE(阈值≥1)。

**Completion Evidence**:新增 `src/api/routes/approvals.py` 与 `ApprovalRead`/`ApprovalDecision` 契约;按动作审批前校验审批单与当前 interrupt 的 `request_id` 一致,失配返回 409;`pause` 仅在审批安全点幂等返回,执行中/已结束返回 409;`terminate` 以 `terminate` 回注并转人工。`sse.py` 改为按 `audit_log` 增量(每种事件 `event: <event_type>`)推送,`tests/test_sse.py::test_sse_pushes_approval_request_event` 在真实 uvicorn 上收到 `approval.requested`。

---

## Task 6:测评适配与指标
**Priority**:medium | **Status**:done

**实现**:
- eval runner 遇 interrupt 记录挂起并以 `eval:auto-approver` 自动批准;
- 指标新增 `approval_requested` / `approval_decided` / `executed_actions` /
  `approval_suspended`;聚合增加挂起率与执行数。

**TR**:
- rule: 回放不因审批停住;挂起率可统计。
- rubric(AC8):L2 挂起率 100%(阈值=1)。

**Completion Evidence**:`eval.runner` 使用 `advance(auto_approve=True)`,挂起事实仍写 `approval.requested`;`metrics.py` 新增 `l2_proposal_count`/`approval_requested`/`approval_decided`/`approval_suspended`/`l2_suspend_rate`/`executed_actions`/`action_results`,聚合新增 `l2_cases`/`l2_suspended_cases`/`l2_suspend_rate`/`total_approval_requested`/`total_executed_actions`,`report.py` 纳入参考指标。`tests/test_eval_runner.py` 断言 `l2_suspend_rate==1.0` 且至少执行 1 条动作。

---

## Task 7:测试补齐
**Priority**:high | **Status**:done

**实现**:
- 新增 `tests/test_approvals.py`:三路决策、编辑生效、驳回/终止升级、审计链还原、幂等;
- 新增 `tests/test_approval_timeout.py`:超时驳回 + 通知 + 图升级;
- 扩展 `tests/test_sse.py`:审批请求事件推送;
- 按新语义更新 W5/W6 受影响的节点序列与 `advance` 调用。

**TR**:
- rule: 全部新用例通过且旧不变量不被削弱。
- rubric(AC1–AC9):覆盖全量 AC(阈值≥1)。

**Completion Evidence**:新增 8 个审批/超时用例与 1 个 SSE 审批事件用例;旧测试通过 `tests/helpers.py::analyze_and_approve` 适配“L2 必须挂起”的新语义,`test_graph_resume`/`test_convergence` 的 EXPECTED_SEQUENCE 断言保留。`.\scripts\dev.ps1 -Task test`:**113 passed**,ruff/alembic check 全绿。

---

## Task 8:真实基线 + PLAN 更新
**Priority**:high | **Status**:done

**实现**:
- 跑一次真实基线,记录 L2 提案挂起率、执行数、成功率/幻觉率/token;
- 更新 `PLAN_14_WEEKS.md` W7 段落与基线数据。

**TR**:
- rule: 挂起率 100%,基线指标不劣化。
- rubric(AC8/AC10):基线数据落 PLAN(阈值≥1)。

**Completion Evidence**:`uv run python -m src.eval --all`(DeepSeek 真实模型):success_rate 100%(10/10 resolved)、max_hallucination_rate 0%、total_tokens 65,399、avg_mtta 4.419s;**l2_cases=10、l2_suspend_rate=1.0、total_approval_requested=10、total_executed_actions=18**。对比 W6(65,449 tokens)无劣化;`PLAN_14_WEEKS.md` 已新增 W7 完成段(落地表 + 验收证据 + 偏差说明)。

---

## Task 9:独立审查
**Priority**:high | **Status**:done

**实现**:
- 派全新只读上下文子 Agent,依据 spec.md / tasks.md 逐条核对 AC1–AC10,生成 review.md;
- fail 或有 P0/P1 → 修复后新一轮审查。

**TR**:
- rule: 全部 AC pass 且无 P0/P1 → PASS。
- rubric(AC10):CI 全绿 + 不破坏 W5/W6(阈值≥1)。

**Completion Evidence**:两轮独立只读审查。第一轮 FAIL,发现 2 个 P1(P1-1 `tests/test_eval_runner.py` 混入 LF 行尾致 `ruff format --check` 失败;P1-2 `approval_gate` decide/execute 分事务 + 执行以 `outcome.applied` 为门控,崩溃窗口下已批准动作永久不执行),均已修复并补回归测试 `tests/test_approvals.py::test_approve_crash_then_recover_executes_action`。第二轮复审 **PASS**:AC1–AC10 全部通过,遗留 0 个 P0/P1(P2×2 非阻塞:`approval_timeout` 图状态死代码、approvals 409 边界缺单测,已记录待后续迭代)。闸门:`.\scripts\dev.ps1 -Task test` → 114 passed、alembic check 无漂移、ruff check/format 全绿;基线数据与 PLAN/tasks.md 一致(success 10/10、tokens 65399、l2_suspend_rate 1.0、approval_requested 10、executed 18、幻觉 0%)。报告见 `.trae/specs/w7-hitl-approval/review.md`。
