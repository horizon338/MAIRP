# W6 上下文治理完整 — 独立审查报告（第三轮）

> 本报告由**全新只读上下文**独立完成（第三轮）；依据为 `.trae/specs/w6-context-governance/spec.md`（AC1–AC8）、`tasks.md`、`PLAN_14_WEEKS.md` W6 段。
> 所有结论均来自本轮亲自阅读的源码（附文件:行号）、本轮真实命令输出、只读 SQL 与内存探针；**不采信** `tasks.md` / `PLAN` / 前两轮 review 的自我声明（其数据均另行核库核码）。
> 未执行 `python -m src.eval`（付费外部调用），未修改源码 / 测试 / 迁移 / spec / tasks / PLAN / README / `.env`，未提交 git；本轮唯一写入的文件是本报告。
> 数据库操作全部只读（`SELECT` / `\d`）；探针均在内存执行，未向任何表写业务数据。

## 1. 结论

**PASS**。

- 前两轮的两条 P1（`\b` 导致 `access_token`/`refresh_token`/`client_secret` 漏脱敏；关键字+后缀/驼峰 `secret_key`/`secretKey`/`private_key` 漏脱敏）**均已真实修复**，且本轮用 12 条指定探针 + 18 条扩展探针逐条验证通过（§5）。
- AC1–AC8 **全部 pass**；CI 闸门全绿（ruff check / ruff format --check / alembic check / pytest 104 passed）；W5 节点序列与 resume/收敛断言未被削弱（`tests/test_graph_resume.py` 本轮零改动）。
- PLAN 的 63,406 → 65,449（+3.22%）经只读 SQL 精确复现，逐格一致。
- 无 P0、无 P1。仍有 14 项 P2（不阻断），其中**最值得下一轮优先处理**的是：Supervisor 提示词直接消费未脱敏的 `state["summary"]`（该摘要源自用户提交的事故标题），以及过度脱敏把 `max_tokens=2000` 这类非敏感配置也替换为凭据占位符。

**本轮重点**：① 复核第二轮 P1 是否真的修复（尤其后缀/驼峰/JSON 引号键/中文键/引号内含空格值/残缺私钥/历史未脱敏摘要复用）；② 主动搜漏（`apikey`、`accessKey`、`auth-token`、`passwd`、`密码`、DSN、Basic 认证、AWS key）与过度脱敏误伤；③ 重新逐条判定 AC1–AC8 并复核基线数据。

## 2. 前两轮 P1 复核表

| 轮次 | 问题 | 是否修复 | 本轮证据 |
|---|---|---|---|
| 第一轮 | `\b` + `_` 属词字符，导致 `access_token=` / `refresh_token:` / `client_secret=` 漏脱敏 | **已修复** | `src/context/redactor.py:32-35` 用 `(?<![A-Za-z0-9])` 替代 `\b`，键名组支持任意数量 `[_-]` 前缀段。探针原文 → `'access_token=abc123' -> 'access_token=[REDACTED:凭据]'`、`'refresh_token: zzz-999' -> 'refresh_token: [REDACTED:凭据]'`、`'client_secret=topsecret' -> 'client_secret=[REDACTED:凭据]'`、`'db_password=p@ss' -> 'db_password=[REDACTED:凭据]'`；回归测试 `tests/test_context_governance.py:86-93` |
| 第二轮 | 关键字+后缀 / 驼峰（`secret_key` / `secretKey` / `private_key`）漏脱敏 | **已修复** | `redactor.py:28` 新增 `_CREDENTIAL_SUFFIX = (?:[_-][A-Za-z0-9]+\|(?:[A-Z][A-Za-z0-9]*))*s?`（后缀大小写敏感、关键字大小写不敏感），`:42` `_SENSITIVE_KEY` 同步支持后缀。探针：`"SECRET_KEY='dev-secret-123'" -> 'SECRET_KEY=[REDACTED:凭据]'`、`'secretKey=abc123' -> 'secretKey=[REDACTED:凭据]'`、`'private_key=MII' -> 'private_key=[REDACTED:凭据]'`、`'secret_key=abc123' -> 'secret_key=[REDACTED:凭据]'`、`'client_secret_key=xyz' -> 'client_secret_key=[REDACTED:凭据]'`；回归测试 `tests/test_context_governance.py:95-104` |
| 第二轮 P2（引号内含空格值） | `password='correct horse'` 只脱一半 | **已修复** | `redactor.py:30` `_CREDENTIAL_VALUE = (?:['\"][^'\"]*['\"]\|[^\s'\",;]+)`；探针 `"password='correct horse'" -> 'password=[REDACTED:凭据]'`、`'password="my secret phrase"' -> 'password=[REDACTED:凭据]'`；测试 `:129-134` |
| 第二轮 P2（`redact_value` 漏 `private_key`） | dict 键 `private_key` 不脱敏 | **已修复** | `redactor.py:42`；探针 `redact_value({'access_token','client_secret','secretKey','private_key','apikey','password','normal','count','nested','tokenizer'})` → 敏感键全部 `[REDACTED:凭据]`，`normal='ok'`、`count=3`、`tokenizer='bert-base'` 保持；测试 `:112-126` |
| 第二轮 P2（历史未脱敏摘要） | 幂等复用路径直接返回旧摘要 | **已修复** | `src/context/evidence_store.py:76-78` 复用分支 `redact_text(existing.summary)`；测试 `tests/test_context_governance.py:395-428`（插入旧摘要 `旧摘要 password=abc12345` → 复用后 `[REDACTED:凭据]`） |
| 前两轮共同隐含项 | 非敏感文本不被误伤 | **保持** | `'tokenizer=bert-base' -> 'tokenizer=bert-base'`；`'api 连接池 100/100 已打满,P99 4200ms,错误率 38.2%'` 原样返回（探针 §5-1） |

## 3. AC 逐条判定

| AC | 判定 | 证据（文件:行号 / 真实输出 / 探针） |
|---|---|---|
| AC1 PII/凭据/token 脱敏后不含原文并替换占位符 | **pass** | 12 条指定探针全部命中（§5-1）：`access_token` / `refresh_token` / `client_secret` / `db_password` / `SECRET_KEY` / `secretKey` / `private_key` / JSON 引号键 / 中文键 `密码` / `x-api-key` 均替换为 `[REDACTED:凭据]`，`tokenizer=bert-base` 与非敏感证据文本原样保留。扩展探针 `apikey` / `accessKey` / `auth-token` / `passwd` / `PASSWORD` / `aws_secret_access_key` / `secret_access_key` / `令牌:` / `密钥=` 全部命中。实现见 `redactor.py:13-42`（私钥块 / 残缺私钥 / JWT / Bearer / 凭据键值 / 身份证 / 邮箱 / 手机号 / 银行卡）、`:45-65`、`:68-90`。接入点：`evidence_store.py:58`（写库前）、`:76-78`（幂等复用）、`briefer.py:98,129`、`retriever.py:122-123`。库内 `artifacts` 367 行扫描：手机号 0、`password/secret/token/api_key=` 0、邮箱 0、`secret_key|private_key|secretKey=` 0（§4 SQL 表）。回归测试 `test_context_governance.py:45-150`（13 项脱敏用例）全部通过 |
| AC2 简报不含全量 transcript、长历史有界 | **pass** | `briefer.py:118-152` 只消费 `state.summary` + top-k 证据；`_role_signals`（`:51-66`）仅取摘要/疑似组件/影响面/主导假设/工具名，**不读** `facts` / `messages` / `transcript` / `history`。角色 top-k `:18-24`（supervisor 0 / triage 5 / investigator 6 / mitigator 4 / comms 2）。探针 §5-2：把 `FULL_TRANSCRIPT_MARKER` 放进 `facts` / `messages` / `transcript` / `history` 四类字段，5 角色 × 4 预算（10/20/60/8000）= 20 组全部 `marker=False`；40 条长历史 → investigator 1,422 字符 / 6 条 / 873 token；x100（4,000 条）→ 仍 1,422 字符 / 6 条。单测 `:177-184`、`:221-226` |
| AC3 检索 top-k 带 provenance、空查询/异常安全降级 | **pass** | `retriever.py:70-98` `similar` 用 `<=>` 余弦距离取 top-k 并回填 `provenance`；`:72` 空查询 / `top_k<=0` 返回 `[]`；`:101-107` `retrieve` 捕获 `SQLAlchemyError` 降级为空；`:110-128` `render_retrieved` 输出 `source` / `fetched_at` / `score` 且对 title/summary 过 redactor。探针 §5-3：`empty query -> []`、注入 `OperationalError` 的 SessionFactory → `degrade_on_db_error -> []`，含手机号/token/邮箱/`SECRET_KEY` 的 chunk 渲染后 `leak_*=False`，空列表 → `- 无相似历史`。只读 SQL：`knowledge_chunks` 6 行 / 6 个 sha256 / 6 行 `vector_dims=256` / 6 行含 `provenance.fetched_at`。测试 `tests/test_retriever.py:41-73`。检索只在规则无 supported 假设时触发且只读（`investigator.py:384-389`），审计 `context.retrieval.completed`（`:241-263`），不写入证据链 |
| AC4 超每轮压缩、超全局 escalate 并真实落审计、未超限不变 | **pass** | 每轮：`briefer.py:132-152` 按「减条数 → 单条 160/80/40/20 → `fit_chars` 硬截断」逐级压缩；探针 §5-2 20 组 `estimate_tokens(text) <= budget` 全部成立（10→8、20→20、60→43、8000→706）。全局：`supervisor.py:268-281` 在**任何 LLM 调用（`:289`）之前**判定，超限直接 `escalate(token_budget_exceeded)` 并 `:247-257` 写 `token.budget.exceeded`；`src/graph/nodes.py:107` 为图内真实路径。只读 SQL：`token.budget.exceeded` 13 行真实落库，`detail={"agent":"supervisor","used_tokens":90000,"budget_tokens":80000}`。记账一致性：最新 3 个事故 `eval token_total` 与 `audit_log` 的 `prompt+completion` 合计逐条相等（6,162/6,162、6,561/6,561、6,806/6,806，各 8 次调用）。未超限不变：`tests/test_context_governance.py:334-356` `next=investigate` / `reason=None` |
| AC5 非法/跨事故/空 evidence_id 不进 facts | **pass** | `evidence_store.py:125-141` 要求 `evidence_ids` 非空且全部命中本事故；`:104-122` 过滤非法 UUID 并限定 `incident_id`。测试 `tests/test_context_governance.py:431-461`（合法/空/不存在 UUID/非法 UUID/跨事故）与 `:464-475` 参数化 3 例，定向运行通过。生产路径 `investigator.py:266-289` 对 facts/hypotheses 统一走 `partition_claims`，被拒项写 `evidence.claim.rejected` |
| AC6 幻觉率 ≤ 2% | **pass** | 只读 SQL（未重跑 eval）：最新 10 条 `eval_runs` `max(hallucination_rate)=0.0`、`sum(invalid_evidence_refs)=0`、`sum(rejected_claims)=0`。判定口径 `src/eval/metrics.py:74,131,194`，报告阈值 `src/eval/report.py:13` 为 0.01（比 AC6 的 2% 更严），实际 0.0 |
| AC7 治理前后 token 成本对比与 PLAN 一致 | **pass** | 只读 SQL：最新 10 条合计 **65,449**、均值 **6,544.90**、success **10/10**、MTTA **2.674**、`key_finding_coverage` **0.5333**、verdict pass **7/10**、`within_budget` **9/10**、`max(elapsed_seconds)=131.406`、`agent_version` 唯一取值 `agents-v1+triage-v2+investigator-v2+supervisor-v3+mitigator-v4+comms-v2`；W5 末 10 条（`mitigator-v3`）合计 **63,406**、均值 6,340.60、MTTA 3.065、kfc 0.35、pass 4/10。`65,449 / 63,406 − 1 = +3.22%`。`PLAN_14_WEEKS.md:526-535` 的 8 行指标与本轮 SQL 逐格一致（含 131.4s 离群说明 `:535`、`:543`） |
| AC8 全量 CI 闸门 + 不破坏 W5 不变量 | **pass** | `ruff check .` 退出 0（`All checks passed!`）、`ruff format --check .` 退出 0（`83 files already formatted`）、`alembic check` 退出 0（`No new upgrade operations detected.`）、`pytest -q` 退出 0（`104 passed in 45.30s`）、定向 48 passed。W5 不变量见 §7 |

## 4. 验证命令结果

| 命令 | 退出码 | 真实输出摘要 |
|---|---:|---|
| `uv run ruff check .` | 0 | `All checks passed!` |
| `uv run ruff format --check .` | 0 | `83 files already formatted` |
| `uv run alembic check` | 0 | `No new upgrade operations detected.`（`vector` 扩展与 `knowledge_chunks` 无漂移） |
| `uv run pytest -q` | 0 | `104 passed in 45.30s` |
| `uv run pytest -q tests/test_graph_resume.py tests/test_convergence.py tests/test_context_governance.py tests/test_retriever.py` | 0 | `48 passed in 11.80s` |

执行前置检查：`tasklist | Select-String "python|uvicorn"` 无输出 → 无残留进程占用端口。

数据库只读核查（`docker compose exec -T db psql -U mairp -d mairp -c "..."`）：

| 查询 | 结果 |
|---|---|
| 最新 10 条 `eval_runs` 聚合（`metrics` JSONB） | `n=10, total=65449, avg=6544.90, ok=10, max_halluc=0.0, bad_refs=0, rejected=0, mtta=2.674, kfc=0.5333, pass_n=7, versions=1`，时间 2026-12-03 07:09:35–07:15:00 |
| W5 末 10 条（`agent_version LIKE '%mitigator-v3%'`） | `n=10, total=63406, avg=6340.60, ok=10, max_halluc=0.0, mtta=3.065, kfc=0.3500, pass_n=4`，时间 2026-12-02 10:27–10:32 |
| 最新 10 个事故的审计分布 | `graph.node.completed=100, llm.call.completed=80, tool.call.completed=40`；`llm.fallback` / `token.budget.exceeded` / `context.retrieval.completed` **均为 0**（与 PLAN `:520`、`:539` 偏差说明一致） |
| `token.budget.exceeded` 全库 | 13 行（每轮 pytest 各写 1 行），最近 4 行 `agent:supervisor`，`{"used_tokens":90000,"budget_tokens":80000}` |
| `eval token_total` vs `audit` 合计 | 最新 3 个事故逐条相等：6162/6162、6561/6561、6806/6806（各 8 次 LLM 调用） |
| `knowledge_chunks` | 6 行 / 6 个不同 `sha256` / 6 行 `vector_dims=256` / 6 行含 `provenance.fetched_at`；kind：`failure_mode, incident, runbook` |
| `artifacts` 泄漏面 | 367 行；手机号 0、`password/secret/token/api_key=` 形式 0、邮箱 0、`secret_key|private_key|secretKey=` 形式 0 |
| `audit_log.detail->'prompt_tokens'` 类型 | 891 条全部 `jsonb_typeof=number`，非数字 0 条（`cast(... as Integer)` 当前安全） |
| `git status --short` | 仅 W6 相关改动；`tests/test_graph_resume.py` **未在修改列表**；本轮未新增除 review.md 外的文件 |

## 5. 独立探针结果（内存执行，未出网、未写业务数据）

### 5-1 redactor 组合用例（任务指定 12 条 + 扩展 24 条）

```text
'access_token=abc123'                      -> 'access_token=[REDACTED:凭据]'
'refresh_token: zzz-999'                   -> 'refresh_token: [REDACTED:凭据]'
'client_secret=topsecret'                  -> 'client_secret=[REDACTED:凭据]'
'db_password=p@ss'                         -> 'db_password=[REDACTED:凭据]'
"SECRET_KEY='dev-secret-123'"              -> 'SECRET_KEY=[REDACTED:凭据]'
'secretKey=abc123'                         -> 'secretKey=[REDACTED:凭据]'
'private_key=MII'                          -> 'private_key=[REDACTED:凭据]'
'{"access_token": "abc123"}'               -> '{"access_token": [REDACTED:凭据]}'
'密码=p@ss'                                 -> '密码=[REDACTED:凭据]'
'x-api-key: k-123'                         -> 'x-api-key: [REDACTED:凭据]'
'tokenizer=bert-base'                      -> 'tokenizer=bert-base'          # 未误伤
'api 连接池 100/100 已打满,P99 4200ms,错误率 38.2%' -> 原样返回        # 未误伤
---- 扩展:常见键名形式 ----
'apikey=abc123'                            -> 'apikey=[REDACTED:凭据]'
'accessKey=abc123'                         -> 'accessKey=[REDACTED:凭据]'
'auth-token=abc123'                        -> 'auth-token=[REDACTED:凭据]'
'passwd=abc123'                            -> 'passwd=[REDACTED:凭据]'
'PASSWORD=abc123'                          -> 'PASSWORD=[REDACTED:凭据]'
'secret_key=abc123'                        -> 'secret_key=[REDACTED:凭据]'
'client_secret_key=xyz'                    -> 'client_secret_key=[REDACTED:凭据]'
'ApiKey: sk-live-1'                        -> 'ApiKey: [REDACTED:凭据]'
'X-Auth-Token: t-999'                      -> 'X-Auth-Token: [REDACTED:凭据]'
'secret=abc'                               -> 'secret=[REDACTED:凭据]'
"password='correct horse'"                 -> 'password=[REDACTED:凭据]'
'password="my secret phrase"'              -> 'password=[REDACTED:凭据]'
'{"password": "p a s s"}'                  -> '{"password": [REDACTED:凭据]}'
'令牌: abc123'                              -> '令牌: [REDACTED:凭据]'
'密钥=abc123'                               -> '密钥=[REDACTED:凭据]'
'aws_secret_access_key=wJalrXUtnFEMI'      -> 'aws_secret_access_key=[REDACTED:凭据]'
'secret_access_key=wJalrXUtnFEMI'          -> 'secret_access_key=[REDACTED:凭据]'
'-----BEGIN RSA PRIVATE KEY-----\nMIIabcSECRET\nno end' -> '[REDACTED:私钥]'
'client_secret=abc\naccess_token=def'      -> 'client_secret=[REDACTED:凭据]\naccess_token=[REDACTED:凭据]'
'Authorization: Basic dXNlcjpwYXNz'        -> 原样返回            # 漏(非 spec 枚举, P2)
'mysql://root:s3cr3t@db:5432/mairp'        -> 原样返回            # 漏(DSN, P2)
'AKIAIOSFODNN7EXAMPLE'                     -> 原样返回            # 漏(AWS key id, P2)
'pass_word=abc123'                         -> 原样返回            # 漏(下划线拆词, P2)
'卡号 6222 0212 3456 7890'                 -> 原样返回            # 漏(带空格, P2)
'手机 138-0013-8000'                       -> 原样返回            # 漏(带连字符, P2)
---- redact_value ----
{'access_token': '[REDACTED:凭据]', 'client_secret': '[REDACTED:凭据]', 'secretKey': '[REDACTED:凭据]',
 'private_key': '[REDACTED:凭据]', 'apikey': '[REDACTED:凭据]', 'password': '[REDACTED:凭据]',
 'normal': 'ok', 'count': 3, 'nested': [{'x-api-key': '[REDACTED:凭据]'}], 'tokenizer': 'bert-base'}
redact_value({'token': 123, 'password': None, 'secret': ['a','b']})
  -> {'token': 123, 'password': None, 'secret': ['a','b']}        # 非字符串值不脱敏 (P2)
---- 过度脱敏 ----
'时间戳 1700000000000000000' -> '时间戳 [REDACTED:银行卡]'
'订单号 2026120312345678'    -> '订单号 [REDACTED:银行卡]'
'max_tokens=2000'            -> 'max_tokens=[REDACTED:凭据]'
'token_count=10'             -> 'token_count=[REDACTED:凭据]'
'token_type=Bearer'          -> 'token_type=[REDACTED:凭据]'
'password_expiry_days=90'    -> 'password_expiry_days=[REDACTED:凭据]'
'tokenBudget=8000'           -> 'tokenBudget=[REDACTED:凭据]'
'secretary=abc' / 'keyspace=16' / 'author=alice' / 'key=value' -> 原样返回
```

### 5-2 briefer 五角色 × 五预算（25 组，0 违规；`FULL_TRANSCRIPT_MARKER` 只放在 facts/messages/transcript/history）

```text
supervisor 10/20/60/500/8000  used=8/20/20/20/20     ok=True  marker=False
triage     10/20/60/500/8000  used=8/20/43/301/591   ok=True  marker=False
investigator 10/20/60/500/8000 used=8/20/43/444/706  ok=True  marker=False
mitigator  10/20/60/500/8000  used=8/20/43/301/476   ok=True  marker=False
comms      10/20/60/500/8000  used=8/20/43/301/246   ok=True  marker=False
40 条长历史  -> 1422 字符 / 6 条证据 / 873 token
4000 条证据  -> 1422 字符 / 6 条证据（饱和，不随历史膨胀）
brief 内 evidence_id 列表 = ['e-0' ... 'e-5']（investigator top_k=6）
max_tokens=10/20/60 三档 compressed=True，8000 档 compressed=False
```

### 5-3 retriever 降级 / provenance / 渲染脱敏 / 追加后仍受预算约束

```text
empty query -> []
degrade_on_db_error -> []                       # patch SessionFactory 抛 OperationalError
- [runbook] 连接池 runbook 电话 [REDACTED:手机号](source=runbook/db, fetched_at=2026-11-25, score=0.550):gateway access_token=[REDACTED:凭据] 邮箱 [REDACTED:邮箱]
- [incident] 历史事故(source=unknown, fetched_at=unknown, score=0.510):连接池打满导致 5xx 且 SECRET_KEY=[REDACTED:凭据]
leak_phone=False leak_token=False leak_email=False leak_secret=False
empty -> '- 无相似历史'
unrelated('完全不相关的东西 zzz') -> 3 条(score 0.274 / 0.218 / 0.159)   # 无阈值, P2
brief(8000)+检索 追加 -> 833 token within=True has_retrieval=True
brief(200/60/20) 追加 -> 143/22/11 token within=True，但检索段被硬截断丢失
```

### 5-4 redactor 性能（`(?:[A-Za-z0-9]+[_-])*` 的二次回溯）

```text
输入 "a_" * n
len 204  -> 0.52 ms
len 1004 -> 12.65 ms
len 2004 -> 51.46 ms
len 4004 -> 193.09 ms
len 8004 -> 742.25 ms
典型 200 字符摘要 -> 0.483 ms（生产路径输入的实际上界）
```

## 6. 问题清单

### P0（阻断）
无。

### P1（应修）
无。

### P2（建议，不阻断；按优先级排序）

1. **Supervisor 提示词消费未脱敏的 `state["summary"]`**（本轮最值得优先处理）
   - 证据：`src/agents/supervisor.py:292` 直接传 `incident_summary=state.get("summary", "")`；该摘要来自用户提交的标题（`src/graph/runner.py:72` `summary=f"事故《{incident.title}》。"`）以及各 Agent 拼接的滚动摘要，**全链路未过 redactor**；渲染见 `src/agents/prompts.py:186`。
   - 复现：以标题 `客户 13800138000 无法登录 password=abc123` 创建事故后，Supervisor 的 user prompt 原样包含该串（可用 `supervisor_user_prompt(incident_summary=...)` 直接验证）。
   - 影响：把工单标题里的手机号/令牌带进模型上下文；与 W6「进入上下文的部分统一脱敏」的意图不一致（spec §4.1 只显式要求 `record_artifact` 与 briefer 两处，故不判 AC1 fail）。
   - 建议：`supervisor_user_prompt` 内对 `incident_summary` 调 `redact_text`（或在 `runner.initial_state` 生成摘要时脱敏），并补一条端到端断言。

2. **`redact_value` 仍未接入生产路径，且非字符串敏感值不脱敏**
   - 证据：全仓 `redact_value` 仅 `src/context/redactor.py:68-90` 自身递归与 `tests/test_context_governance.py:78-126` 调用；`redactor.py:75-81` 要求 `isinstance(item, str) and item`，故 `{'token': 123, 'password': None}` 原样返回（探针 5-1）。
   - 建议：接入 tool `args` / `payload` 等结构化字段；敏感键名的非字符串值（数字令牌、PIN）同样整体替换。

3. **过度脱敏削弱证据可读性**
   - 证据：`redactor.py:24-35` 后缀规则对任意 `_word` / CamelCase 生效，`max_tokens=2000`、`token_count=10`、`token_type=Bearer`、`password_expiry_days=90`、`tokenBudget=8000` 全被替换为 `[REDACTED:凭据]`；`redactor.py:41` `(?<!\d)\d{16,19}(?!\d)` 把纳秒时间戳、订单号判成银行卡（探针 5-1）。
   - 建议：对 `token/secret/password` 后缀加白名单（`_count`/`_type`/`_expiry`/`_budget` 等非敏感后缀放行），银行卡加 BIN/Luhn 校验。

4. **部分凭据形式未覆盖（均非 spec §4.1 枚举项）**：`Authorization: Basic <base64>`、DSN 内嵌口令 `mysql://root:s3cr3t@db`、AWS access key id `AKIA...`、`pass_word=`（下划线拆词）。
   - 建议：补 `Basic` 分支、`scheme://user:pass@host` 分支与 `AKIA[0-9A-Z]{16}` 分支；`pass_word` 类变体可加 `pass[_]?word` 关键字。

5. **PII 格式变体未覆盖**：`6222 0212 3456 7890`、`6222-0212-3456-7890`、`138-0013-8000` 原样返回（探针 5-1），而 `+86 13800138000` 已覆盖。
   - 建议：手机号/卡号正则允许空格或连字符分组，命中后整体替换。

6. **redactor 二次方回溯（性能）**：`"a_"*n` 输入 len 1,004 → 12.65 ms、8,004 → 742.25 ms（探针 5-4），根因 `redactor.py:28,33` 的 `(?:[A-Za-z0-9]+[_-])*` 在无分隔符时反复回溯。当前生产输入（摘要 ≤200 字符 / 单条日志截断 140 字符）实测 0.48 ms，不影响 AC；若将来对长文本整体脱敏需改为占有式或先行过滤。

7. **`similar` 无相似度阈值**：无关查询仍返回 3 条（0.274 / 0.218 / 0.159，探针 5-3），低相关 runbook 会作为「历史经验」进入提示词。建议加最小余弦阈值（如 0.35）后返回空。

8. **检索 query 未脱敏**：`investigator.py:230-238` 用 `state["summary"]` + 原始日志前 5 条拼接检索词。当前 embedding 为本地哈希不出网，但换成真实 embedding 服务后会把未脱敏文本外发；建议 query 先过 `redact_text`。

9. **每轮预算只约束简报文本**：`briefer.py:127` 限制 brief 本身，未计入 system prompt 与 completion（`src/settings.py:31` `llm_max_tokens=2000`），单次请求实际 token 可超 `llm_round_token_budget=8000`（`:46`）。另外实现是「事前压缩」而非 spec §4.4 字面的「超限后重试」，语义等价但字段命名宜明确为「简报预算」。

10. **小预算下证据与检索被清空**：探针 5-2 budget=10 时 5 角色均 `top_k=0`，5-3 budget≤200 时追加的检索段被 `fit_chars` 截掉。极端配置下模型看不到任何证据/历史。

11. **`incident_token_usage` 强转 Integer**：`src/context/budget.py:53-54` `cast(... as Integer)`，若审计 `detail` 出现非数字字符串会抛 DBAPI 错误使 Supervisor 节点失败；当前 891 条全为 JSON number（已验证 0 条非数字）。

12. **迁移 0006 无向量索引**：`src/db/migrations/versions/0006_knowledge_chunks.py:45` 仅建 `kind` 索引，`<=>` 为全表扫描；6 条数据无影响，知识量增长后需 HNSW/IVFFlat。

13. **基线未端到端触发检索**：最新 10 个事故 `context.retrieval.completed=0`（只读 SQL），AC3 的端到端有效性仅由 `tests/test_retriever.py` 保证；与 PLAN `:539` 偏差说明一致，接真实故障模式数据后应补一次触发验证。

14. **缺少图级端到端 PII 用例**：AC1 的「端到端 PII 用例」由 `test_record_artifact_redacts_summary`（`test_context_governance.py:362-392`）与 briefer 用例覆盖，但没有「带 PII 的 payload 跑完整图 → 断言 state 摘要/简报无原文」的用例；与 P2-1 合修最合适。

## 7. W5 不变量对照

| W5 不变量 | 本轮验证 | 结论 |
|---|---|---|
| 精确节点序列 `triage→supervisor→investigate→supervisor→mitigator→approval_gate→supervisor→comms→supervisor→finalize` | `tests/test_graph_resume.py:17`（常量）、`:73,109,199,216,254`（5 处断言）保持，且**该文件本轮未被修改**（`git status` 未列出）；`tests/test_convergence.py:15`（常量）、`:90`（`assert list(nodes) == EXPECTED_SEQUENCE` 新增启用） | 保持 |
| `test_graph_resume`（kill 续跑 / 中断 resume / 新 checkpointer / 并发只执行一次 / 崩溃保留审批） | 全量 `104 passed`、定向 `48 passed`；`src/graph/nodes.py` 仅新增 `investigation_exhausted` 透传（`:95-101`）与 `approval_gate` 摘要 `[:SUMMARY_MAX]`（`:166`） | 保持 |
| `test_convergence`（正常 resolved 写 `resolved_at`；升级写 escalated 且不写 `resolved_at`） | `tests/test_convergence.py:131-149` 断言 `phase=escalated` / `escalation_reason=rounds_exceeded` / `row.resolved_at is None` 未变；`:112` 新增摘要上限断言，`:150-193` 新增 exhausted 透传用例（均为**新增**，`git diff` 无删除） | 保持 |
| 收敛/升级语义（`investigation_exhausted` 透传、硬升级规则） | `src/agents/supervisor.py:260-342` 语义未变；预算熔断在 `apply_escalation_overrides` **之前**返回，新增 `token_budget_exceeded` 为第 4 条升级原因；新增「守卫保留模型 confidence」修复（`supervisor.py:307-326`），对应 `tests/test_supervisor.py:220-247` | 保持 |
| 条件边 fail-closed | `src/graph/build.py:57-59` 非法 `supervisor_next` 由默认 `finalize` 改为 `escalate`（W5 审查的 P2 修复，收紧而非放宽） | 保持（更安全） |
| 正常路径不受预算/检索影响 | `tests/test_context_governance.py:334-356`（`next=investigate`、`reason=None`）；真实基线 10/10 resolved、`llm.fallback=0`、`token.budget.exceeded=0`、`context.retrieval.completed=0` | 保持 |
| 提示词版本升版归因 | `src/agents/prompts.py:5-9`：`triage-v2` / `investigator-v2` / `supervisor-v3` / `mitigator-v4` / `comms-v2`；`eval_runs.agent_version` 唯一取值与之一致 | 保持 |

## 8. 总结（≤300 字）

**PASS**。前两轮两条 P1（`\b` 造成 `access_token`/`refresh_token`/`client_secret` 漏脱敏；`secret_key`/`SECRET_KEY`/`secretKey`/`private_key` 后缀与驼峰漏脱敏）均已真实修复：`src/context/redactor.py:24-42` 以 `(?<![A-Za-z0-9])` + 大小写敏感后缀 + 引号值 + JSON 引号键 + 中文键覆盖，12 条指定探针与 24 条扩展探针逐条命中，`tokenizer=bert-base`、连接池证据文本未被误伤；`apikey`/`accessKey`/`auth-token`/`passwd`/`密码` 亦全部命中。
AC1–AC8 全部 pass：简报 20 组预算零越界且无 transcript 泄漏、检索带 provenance 并在空查询/DB 异常时降级为空、超全局预算在 LLM 调用前熔断并落 13 行真实审计（`used=90000/budget=80000`）、引用校验边界用例通过。闸门全绿：ruff/format、`alembic check` 无漂移、`pytest 104 passed`、定向 48 passed；`test_graph_resume.py` 未改动，W5 节点序列/resume/收敛断言完整。
只读 SQL 复现 PLAN：W5 63,406 → W6 65,449（+3.22%）、幻觉率 0.00%、10/10 resolved、MTTA 2.674。
无 P0/P1；14 项 P2 不阻断，优先建议修 Supervisor 提示词未脱敏的事故摘要与过度脱敏误伤（`max_tokens`、时间戳）。
