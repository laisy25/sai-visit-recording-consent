# 拜访录音的告知同意登记与上传前强制校验（S5-SAI-023）

会员空间平台 · Stage v AI 辅助工具 · 招商 AI。本仓库是可直接嵌入平台的 FastAPI 切片：
同意登记 / 撤回、录音上传闸门（412）、口头告知话术检测（前 120 秒）、撤回级联清理与审计。

- 后端：Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16（本地测试可用 SQLite）
- 统一字段：每张业务表都有 `id(UUID)`、`org_id`、`site_id`、`created_at`、`created_by`、`updated_at`、`deleted_at`
- 配置与密钥只从环境变量读取；不引入任何向境外发送数据的第三方 SDK
- 全部测试数据为虚构数据；仓库内不出现客户名称

## 快速开始（裸检出即可跑）

```bash
python -m pip install -r requirements.txt

# 1) 建库：生产/真库用迁移；裸跑也可以让应用自建表（SAI_AUTO_CREATE=1 默认）
export DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5432/sai_consent"
python -m alembic upgrade head

# 2) 跑测试（默认每个用例一个临时 SQLite；指向真 PG 时同一套用例跑在 PG 上）
#    注意：指向 PG 时请在**专用测试库**上跑——每个用例前后会 TRUNCATE 这 9 张表
export SAI_TEST_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5432/sai_consent"
export SAI_AUTO_CREATE=0
python -m pytest

# 3) 证据脚本
python scripts/run_tests_evidence.py     # -> evidence/tests.txt
python scripts/pg_migration_check.py     # -> evidence/pg-migration.txt（需要 DATABASE_URL 指向 PG）
python scripts/live_http_check.py        # -> evidence/http-smoke.txt（uvicorn 真端口 + httpx；
                                         #    DATABASE_URL 指向 PG 时冒烟跑在 PG 16 上，否则临时 SQLite）
python scripts/replay_check.py           # -> evidence/replay.txt（任意输入 + 标准答案复算）
```

本单实测（PostgreSQL 16.9；真库先 `alembic upgrade head`，再跑同一套用例）：

```
100 passed, 1 warning in 70.51s         # 含 8 个仅 PG 的用例（部分唯一索引 / JSONB / 迁移版本）
alembic upgrade head -> 9 张表列集合与模型完全一致，downgrade base 无残留（18 项 OK，含
                        consent_method CHECK 拒绝非法枚举值）
uvicorn + httpx 全链路 15 个断言 ALL OK（跑在 PostgreSQL 16.9 上）
replay_check -> 210 cases, 0 fail（独立 oracle 与生产函数逐例比对）
```

证据文件：`evidence/tests.txt`、`evidence/pg-migration.txt`、`evidence/http-smoke.txt`、`evidence/replay.txt`、
`evidence/acceptance-runs.txt`（四条验收逐条复跑的原始输出），
验收对照见 `docs/test-report.md`，错误码见 `docs/reason-codes.md`，
四个依赖工单的接口契约与失败降级见 `docs/integration-contracts.md`。

## 接口

| 方法 | 路径 | 作用 | 角色 |
| --- | --- | --- | --- |
| POST | `/api/sai/visits/{visit_id}/recording-consent` | 登记同意（勾选 + 告知方式 + 声明版本） | sai_sales / sai_manager |
| GET | `/api/sai/visits/{visit_id}/recording-consent` | 读当前有效同意 | 同上 + consent_admin |
| DELETE | `/api/sai/visits/{visit_id}/recording-consent` | 撤回同意并级联清理 | sai_sales / sai_manager |
| POST | `/api/sai/visits/{visit_id}/recordings` | 上传录音（未登记 → 412） | sai_sales / sai_manager |
| GET | `/api/sai/visits/{visit_id}/recordings` | 该拜访录音列表 | 读角色 |
| DELETE | `/api/sai/visits/{visit_id}/recordings/{recording_id}` | 挂起任务的两条出路之一：删录音 | sai_sales / sai_manager |
| GET | `/api/sai/visits/{visit_id}/recording-tasks` | 任务列表（状态/命中/失败原因） | 读角色 |
| GET | `/api/sai/recording-tasks/{task_id}` | 单个任务 | 读角色 |
| GET | `/api/sai/visits/{visit_id}/minutes` | 该拜访纪要 | 读角色 |
| GET | `/api/sai/review-queue` | 复核队列（撤回后自动移出） | 读角色 |
| POST | `/api/sai/statement-versions` | 新增同意声明版本（单活） | consent_admin |
| GET | `/api/sai/statement-versions`、`/active` | 版本列表 / 当前在用版本 | 读角色 |
| GET/PUT | `/api/sai/consent-config` | 组织级窗口秒数与话术词表 | 读 / consent_admin |
| GET | `/api/sai/audit-events` | 审计事件（按资源/动作过滤） | 读角色 |
| GET | `/api/sai/storage-objects?visit_id=` | 存储桩自证（撤回后为空） | 读角色 |
| GET | `/healthz` | 存活 + 表数量 | 无 |

身份由网关注入：`X-Actor-Id`、`X-Org-Id`、`X-Site-Id`、`X-Roles`（逗号分隔）。
所有查询按 `org_id` 过滤，跨组织数据不可见：按 `visit_id` 读同意/撤回返回 404，上传按「无有效同意」
返回 412（不泄露对方是否存在同意），列表/审计/队列按 `org_id` 过滤后为空。

## 规则实现

1. **勾选是登记的组成部分**：`acknowledged=true` 缺失即 422 `CONSENT_ACK_REQUIRED`，不落行。
2. **上传前强制校验**：`POST /recordings` 先做大小闸门（超过 `SAI_MAX_UPLOAD_BYTES` 直接 413，
   不把对象存储当缓冲区），随后查有效同意；没有（或已撤回）→ `412 CONSENT_REQUIRED`，
   body 带 `consent_state=missing|revoked` 便于前端提示。412 发生在写存储、写录音行、写任务之前，
   因此「未登记的录音」在任何表里都不存在，而不是事后清理。
3. **口头告知话术检测**：`consent_method=verbal_recorded` 时，用纯函数 `app/detection.py`
   扫描 `[0, 120)` 秒（左闭右开：从第 120 秒才开始的片段不算）。命中即 `minutes_ready` 并记录
   `keyword_hits`（词、段序号、`at_ms`=段首毫秒+句中字符偏移的定位提示、原句）；未命中 → 任务 `consent_check_failed`、
   `failure_reason=DISCLOSURE_NOT_FOUND`，不生成纪要、不进复核队列。
   词表与窗口双通道可配置：环境变量 `SAI_DISCLOSURE_KEYWORDS` / `SAI_DISCLOSURE_WINDOW_SECONDS`
   是部署默认；`PUT /api/sai/consent-config` 写组织级覆盖（`source=org`）。
4. **撤回是破坏性的**：`DELETE` 立即删对象存储里的录音与转写稿（`deleted_storage_keys` 可核），
   清空 `sai_transcript.segments`，录音行转墓碑（`storage_key=NULL`、`purged_at`），任务转
   `consent_revoked`，纪要 `status=consent_revoked`、`review_status=removed` 并移出复核队列。
   重复撤回幂等：`already_revoked=true`，不写第二条审计、不再删一次对象。
   撤回与复核的边界：撤回在同一事务里把该拜访所有纪要置为 `consent_revoked` + `removed`，
   队列读取（`GET /review-queue`）只返回 `queued`，因此撤回后自然为空。本切片**不提供复核提交接口**，
   复核员的提交动作属于复核工单；该工单应以 `review_status == queued` 为准拒绝旧页面，本单不实现这个 409。
   返回值里 `review_queue_size` 是该组织撤回后的队列长度，验收复跑时以它和 `GET /minutes` 的
   `review_status` 为准。
5. **挂起的两条出路**：登记 `written`/`message` 同意 → 任务恢复为 `minutes_ready`
   （`resolution=supplementary_consent`，`failure_reason` 清空，写 `sai.recording_task.resumed`）；
   或 `DELETE /recordings/{id}` → 任务转 `recording_deleted`，存储清零。
   纪要已生成后再删录音 → 409 `INVALID_STATE`（此时应走撤回）。

## 数据模型（9 张表）

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `sai_recording_consent` | 同意登记（含声明文本快照、对方职务、撤回信息） | 部分唯一索引 `uq_sai_consent_active_visit (org_id, visit_id) WHERE revoked_at IS NULL AND deleted_at IS NULL`；`consent_method` 三值 CHECK `ck_sai_recording_consent_method` |
| `sai_statement_version` | 同意声明版本，管理员维护 | `(org_id, version)` 唯一；`(org_id) WHERE is_active` 唯一（单活） |
| `sai_recording` | 录音元数据（墓碑行保留） | `(org_id, idempotency_key)` 唯一 |
| `sai_transcript` | 转写稿（段落 JSONB，撤回后清空） | — |
| `sai_recording_task` | 转写 + 告知检测任务 | 状态机见 `app/recording_flow.py` |
| `sai_minutes` | 纪要（复核队列位置） | — |
| `sai_storage_object` | S2-FILE 桩的对象元数据 | `(org_id, storage_key)` 唯一 |
| `sai_consent_config` | 组织级窗口/词表覆盖 | `(org_id)` 唯一 |
| `sai_audit_log` | 审计（append-only，无 `updated_at`/`deleted_at`） | — |

同意记录**不存对方姓名**：只有 `counterpart_role`（职务）+ `confirmed_by`（我方确认人）。
`counterpart_role` 含数字直接 422——手机号/工号不应借这个字段落库。

## 并发、幂等与失败处理（生产注意）

- **并发登记**：先 `SELECT ... FOR UPDATE` 锁该拜访的同意行，再由部分唯一索引兜底；
  并发失败方收到 `409 CONSENT_CONFLICT`，不会产生两条有效同意。
- **提交顺序**：写接口在返回响应前显式 `session.commit()`（不放在依赖 teardown 里），
  否则客户端拿到 201 后立刻读可能读不到——HTTP 冒烟就是这个顺序问题的回归测试。
- **上传幂等**：客户端带 `Idempotency-Key` → 同一组织下重复上传返回原录音（`created=false`），
  不产生第二个对象、第二个任务。
- **失败可见**：任务上的 `failure_reason`、`keyword_hits`、`checked_at`、`resolution` 都是可查询字段；
  挂起任务不会静默丢弃，也不会进复核队列。
- **降级**：S2-IAM 不可用 → 401（fail-closed，不放行）；S2-AUDIT 写入失败 → 业务事务回滚
  （审计与业务同库同事务，宁可不登记也不留无审计的同意）。
- **数据主权**：对象存储、数据库、ASR 全部在客户云账号内；本切片不含任何外发 SDK。

## 对接点（依赖工单）

| 依赖 | 现状（本单） | 生产替换点 |
| --- | --- | --- |
| S2-IAM | 信任网关注入的 header（`app/iam.py`） | 换成 introspection / JWKS 校验，claims 字段名不变 |
| S2-AUDIT | 写本库 `sai_audit_log`（`app/audit.py`） | 换成 S2-AUDIT 写接口，payload 结构不变 |
| S2-FILE / 对象存储 | `sai_storage_object` 元数据桩（`app/storage.py`） | 换成对象存储 SDK：`put`/`delete`/`exists` 签名不变 |
| ASR | 上传请求携带虚构转写段落，驱动检测 | 接 ASR 回调：回调写 `sai_transcript` 后调用 `app/recording_flow` 的检测分支 |
| CRM 拜访 | `visit_id` 为外部 UUID，本单不建拜访表 | 拜访详情页嵌入登记组件，读 `/recording-consent` 与 `/recording-tasks` |

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite+pysqlite:///./sai-consent.db` | 生产指向 PostgreSQL 16 |
| `SAI_AUTO_CREATE` | `1` | `0` 时只认迁移建表（测试与生产用 0/迁移） |
| `SAI_DISCLOSURE_KEYWORDS` | 录音,记录,同意,告知,纪要,留存,转写 | 告知话术词表（部署默认） |
| `SAI_DISCLOSURE_WINDOW_SECONDS` | `120` | 检测窗口秒数（部署默认） |
| `SAI_OPERATIONAL_ROLES` | `sai_sales,sai_manager` | 可登记/撤回/上传的角色 |
| `SAI_ADMIN_ROLES` | `consent_admin` | 维护声明文本与词表的角色 |
| `SAI_MAX_UPLOAD_BYTES` | `209715200` | 超过直接 413 |

## 已知边界（本单不含）

- 不做前端页面/小程序组件（只提供接口与语义），不含真实 ASR 与音频转码。
- 不提供复核提交接口（只提供队列读取与状态字段），复核动作与旧页面拦截归复核工单。
- 不做 S2-IAM / S2-AUDIT / S2-FILE 的真实联调（均为签名一致的桩）。
- 不做拜访表本身（CRM 拥有），不做录音加密与保留期策略（平台对象存储与合规策略负责）。
- 不做生产部署、云资源与压测。
