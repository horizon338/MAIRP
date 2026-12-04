# W7 HITL 审批链路 — 规格说明

## 1. 问题与背景

W5/W6 已完成 Supervisor–Specialist 循环与上下文治理,但审批仍是 W2 的演示钩子:

- `approval_gate` 只在启动参数 `require_approval=true` 时中断,L2 提案本身不会触发挂起;
- `Command(resume)` 只回注一个自由文本决策,没有 approve / reject / edit 三路语义;
- 没有审批记录、超时、通知、执行与结果审计,「提案 → 审批 → 执行 → 结案」走不通;
- SSE 仍是心跳 stub,审批请求与决定无法实时推送。

W7 要把占位闸门替换为真实 HITL 链路,并保证不破坏 W5/W6 的收敛、升级与审计不变量。

## 2. 用户与目标

- **值班工程师**:高危提案在 API 上收到审批请求,可批准、驳回或编辑后批准;超时自动驳回并收到通知。
- **平台维护者**:每条 L2+ 提案 100% 挂起;审批、执行、结果全程 append-only 可还原;暂停/恢复/终止语义明确。
- **目标**:完成审批链路最小可用闭环,并给出一次完整事故的四段审计链证据。

## 3. 关键决策

1. **挂起条件**:`tool_actions` 中该事故存在 `status=proposed` 且 `risk_level >= 2` 的动作时,
   `approval_gate` 必须创建审批单并 `interrupt`;L1 提案不挂起(W8 策略引擎接管自动执行)。
2. **三路决策**:`approve` 批准原方案;`reject` 驳回并升级人工;`edit` 用编辑后的 `args` 覆盖后批准。
   另支持 `terminate`(终止并转人工),与 pause/resume 组成人工接管入口。
3. **执行层**:W7 用确定性 mock 执行器完成 L2 动作落地(无真实副作用),状态机
   `proposed → pending_approval → approved → executing → succeeded|failed`;
   驳回/超时/终止 → `rejected`。真实沙箱执行留到 W10。
4. **超时**:审批单带 `expires_at`;后台 sweeper 周期扫描,过期后原子驳回、写审计、
   经 mock IM 通知值班人,并向图回注 reject。
5. **审计四段**:提案(`action.proposed`,含 agent + prompt 版本)、审批(`approval.decided`,
   含审批人 + 编辑内容)、执行(`action.executed`)、结果(`action.result`),全部写 `audit_log`。
6. **回放**:eval runner 检测到 interrupt 后记录一次挂起,再以 `eval:auto-approver` 自动批准,
   保证基线可跑完;挂起率由审计 `approval.requested` 统计,不绕过 interrupt。
7. **暂停语义**:LangGraph 节点执行中不可抢占,`pause` 只在审批安全点生效
   (已挂起幂等返回,执行中返回 409),在 spec 中显式声明该约束。

## 4. 功能需求

### 4.1 数据模型与迁移(0007)

- `approvals` 增加:`incident_id`(FK incidents, ON DELETE CASCADE)、`requested_at`、
  `expires_at`、`status`(pending / approved / rejected / terminated),并建
  `(incident_id, status)` 索引。
- 新增 `notifications` 表:id / incident_id / channel / recipient / subject / body /
  status / created_at,用于 mock IM 通知留痕。

### 4.2 审批服务

新建 `src/approvals/`:

- `service.py`:
  - `request_approval(incident_id, actions)` → 创建审批单,动作置 `pending_approval`,写
    `approval.requested` 审计;
  - `decide_approval(approval_id, decision, approver, comment, edited)` → 原子状态迁移
    (仅 pending 可决定),approve/edit 将动作置 `approved` 并回写编辑内容,reject/terminate
    置 `rejected`;写 `approval.decided` 审计;幂等返回既有结果;
  - `pending_l2_actions(incident_id)` / `list_approvals(incident_id)`。
- `executor.py`:确定性 mock 执行器,只执行 `status=approved` 的动作,
  状态推进到 `executing → succeeded`,写 `action.executed` / `action.result`。
- `notifier.py`:mock IM 通知,写 `notifications` 行 + `notification.sent` 审计。
- `sweeper.py`:周期扫描过期 pending 审批,原子驳回 + 通知值班人 + 回注 reject。

### 4.3 图节点与路由

- `approval_gate`:存在 pending L2+ 动作(或显式 `require_approval`)时创建审批单、
  写状态 `pending_approval`、`interrupt(payload)`;resume 后按决策落库,approve/edit
  执行动作,reject/terminate 置升级原因。
- `build.py`:approval_gate 增加条件边——审批驳回/终止 → `escalate`,其余 → `supervisor`。
- `runner.py`:`advance` 增加 `auto_approve`(仅供回放/测试),循环处理 interrupt;
  `submit_resume` 继续作为唯一回注通道。
- `mitigator.py`:每条新提案写 `action.proposed` 审计,带 agent、prompt 版本、analyzer。

### 4.4 API 与 SSE

- `POST /incidents/{id}/approvals/{action_id}`:按动作 id 定位审批单,提交
  `{decision, approver, comment, edited}`;无待审动作返回 409。
- `GET /incidents/{id}/approvals`:列出审批单与决策。
- `POST /incidents/{id}/pause`:已挂起幂等返回;执行中 409。
- `POST /incidents/{id}/resume`:沿用 `Command(resume)`;决策限定三路 + terminate。
- `POST /incidents/{id}/terminate`:挂起中以 terminate 回注并转人工;已完成幂等返回。
- `GET /incidents/{id}/stream`:轮询 `audit_log` 增量推送 `approval.requested` /
  `approval.decided` / `action.executed` / `action.result` 等事件,空闲发心跳。

### 4.5 超时与通知

- `settings` 新增 `approval_timeout_sec`、`approval_sweep_interval_sec`、`oncall_recipient`。
- FastAPI lifespan 启动 sweeper 后台任务,关闭时取消;测试直接调用 `sweep_expired_approvals`。

### 4.6 测评

- eval runner 在 interrupt 时记录挂起并自动批准,eval 指标增加
  `approval_requested` / `approval_decided` / `executed_actions` / `approval_suspended`。
- 基线验收:`L2 提案挂起率 = 100%`,高成功率与幻觉率不劣化。

## 5. 非功能约束

- 不破坏 W5/W6 收敛、升级、拓扑不变量;W5 节点序列按“审批通过后”语义更新并说明。
- 测试不出网(`MAIRP_LLM_MODE=off`),审批、执行、超时全部走确定性 rules 路径。
- `.\scripts\dev.ps1 -Task test` 全绿(migrate + bootstrap + alembic check + ruff + pytest)。
- README.md 不可改;`.env` 不提交;所有代码注释中文。

## 6. 验收标准(AC)

| AC | 内容 | 验证方式 |
|---|---|---|
| AC1 | 存在 L2+ 提案时图 100% 在 approval_gate 挂起;重启后仍保持挂起 | 端到端挂起用例 + 新连接池 aget_state |
| AC2 | approve / reject / edit 三路生效;edit 后的 args 进入执行;非法决策被拒 | API 三路用例 + 参数校验 |
| AC3 | 批准后 mock 执行器推进动作状态并写执行/结果审计 | 查询 tool_actions + audit_log |
| AC4 | 驳回/终止不执行动作,事故升级人工且不写 resolved_at | 端到端驳回/终止用例 |
| AC5 | 审批超时自动驳回、通知值班人、图转升级 | sweeper 单测 + 通知表/审计断言 |
| AC6 | SSE 推送审批请求与决定事件 | 真实 uvicorn 流式用例 |
| AC7 | pause / resume / terminate 语义明确且幂等边界正确 | API 用例(409/200) |
| AC8 | 回放中 L2 提案 100% 挂起,自动批准后基线可跑完 | eval 指标 + 真实基线 |
| AC9 | 一次完整事故的四段审计链可按顺序还原 | 审计链用例(proposed→requested→decided→executed→result) |
| AC10 | CI 闸门全绿,不破坏 W5/W6 不变量 | dev.ps1 -Task test |
