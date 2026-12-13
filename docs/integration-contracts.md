# 对接契约与降级（S2-IAM / S2-AUDIT / S2-FILE / ASR）

本单依赖四个工单的能力，均以「签名一致、可替换」的桩实现。下面是生产替换时的
接口契约与失败行为，替换只动对应模块，状态词与错误码不变。

## 三条对外部依赖的交代（每行三件齐全）

| 依赖 | 本单不交付 | 替换 / 交接步骤 | 验收方一步判定 |
| --- | --- | --- | --- |
| S2-IAM | 不联调真实 introspection / JWKS，不建用户表 | 只改 `app/iam.py` 的 `get_principal`：用 `Authorization: Bearer` 调 introspection，把 `sub`/`org_id`/`site_id`/`roles` 映射为同名 claims；超时/5xx/`active=false` 一律 401（fail-closed） | `curl -s -o /dev/null -w '%{http_code}' -X POST http://127.0.0.1:8000/api/sai/visits/$VISIT/recording-consent -H 'X-Actor-Id: 33333333-3333-4333-8333-333333333333' -H 'X-Org-Id: 11111111-1111-4111-8111-111111111111' -H 'X-Site-Id: aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' -H 'X-Roles: consent_admin' -H 'content-type: application/json' -d '{"consent_method":"written","acknowledged":true,"counterpart_role":"园区行政主管","statement_version":"v1"}'` → `403`（注：若 `-d '{}'`，请求体先被 schema 校验挡下，返回 `422` 而不是 `403`）；删掉四个身份头 → `401` |
| S2-AUDIT | 不写远端审计服务，本单写本库 `sai_audit_log` | 只改 `app/audit.py` 的 `record`：payload 原样 POST 到 S2-AUDIT，与业务同库同事务（失败回滚 + 5xx，不做「审计丢、业务成」） | `curl -s 'http://127.0.0.1:8000/api/sai/audit-events?resource_type=sai_recording_consent' \| jq .total` → 登记+撤回后为 `2` |
| S2-FILE | 不接真实对象存储 SDK，用 `sai_storage_object` 元数据桩 | 只改 `app/storage.py` 的 `put` / `delete` / `exists` / `purge_visit`，签名不变；撤回先删对象再改库，删失败则回滚 | 撤回后 `curl -s 'http://127.0.0.1:8000/api/sai/storage-objects?visit_id=$VISIT' \| jq .total` → `0` |
| ASR | 不带真实转写与音频转码，转写稿由上传请求携带的虚构段落驱动 | ASR 回调写 `sai_transcript` 后调用 `app/recording_flow.py` 的同一检测分支；空转写按 `DISCLOSURE_NOT_FOUND` 挂起 | `curl -s 'http://127.0.0.1:8000/api/sai/visits/$VISIT/recording-tasks' \| jq -r '.items[0].status'` → `minutes_ready`（命中）或 `consent_check_failed`（未命中） |

## S2-IAM：身份、角色与数据范围

替换点：`app/iam.py` 的 `get_principal`。

契约（生产期望的 introspection 响应）：

```json
{"active": true, "sub": "<actor-uuid>", "org_id": "<uuid>", "site_id": "<uuid>",
 "roles": ["sai_sales"], "exp": 1800000000}
```

- 本单从 claims 取 `sub`、`org_id`、`site_id`、`roles`，与网关注入的
  `X-Actor-Id` / `X-Org-Id` / `X-Site-Id` / `X-Roles` 一一对应。
- 角色语义：`sai_sales` / `sai_manager` 可登记、撤回、上传；`consent_admin` 维护声明文本与词表；
  读接口对两类角色都开放。管理员不能代替业务员登记同意（写接口不认 `consent_admin`）。
- 失败降级：introspection 超时、5xx、`active=false`、缺 claim 一律 401（fail-closed），
  不放行、不缓存失败结果；令牌过期同样 401。超时预算 800ms，重试 1 次（幂等 GET）。
- 数据范围：`org_id` 来自令牌而非请求体；跨组织数据不可见——按 `visit_id` 读同意/撤回返回 404，
  上传按「该拜访无有效同意」返回 412，列表/审计按 `org_id` 过滤后为空；不返回「存在但无权」的信号。

## S2-AUDIT：审计写入

替换点：`app/audit.py` 的 `record`。

契约（生产写入体）：

```json
{"action": "sai.recording_consent.revoked", "resource_type": "sai_recording_consent",
 "resource_id": "<uuid>", "actor_id": "<uuid>", "org_id": "<uuid>", "site_id": "<uuid>",
 "detail": {"visit_id": "<uuid>", "deleted_storage_keys": ["..."], "minutes_ids": []},
 "occurred_at": "2027-02-18T10:00:00Z"}
```

- 动作词表见 `docs/reason-codes.md`；`detail` 结构由本单定义，S2-AUDIT 原样存储。
- 一致性：本单把审计写在与业务同库同事务里（`session.flush()`），撤回/登记失败则一起回滚，
  不会出现「同意已生效但没有审计」的状态。
- 失败降级：生产切换为远程写入后，写审计失败按 **业务失败** 处理（回滚 + 5xx），
  由网关重试；不做「审计失败但业务成功」的降级，因为同意记录的可追溯性是本单的验收点。

## S2-FILE / 对象存储

替换点：`app/storage.py` 的 `put` / `delete` / `exists` / `purge_visit`。

契约：

- `put(session, *, org_id, site_id, visit_id, key, kind, size_bytes, actor_id) -> object`
- `delete(session, org_id, key) -> bool`（不存在返回 `false`，不抛异常）
- `exists(session, org_id, key) -> bool`
- `purge_visit(session, org_id, visit_id, kinds=("recording","transcript")) -> list[str]`（返回被删键；`session` 用于本单的元数据桩，生产实现保留该参数）

对象键规范：`sai/{org_id}/{visit_id}/recording/{uuid}.m4a`、`.../transcript/{uuid}.json`。

对接时需要接收方（客户云账号）提供：

| 项目 | 说明 / 环境变量名 |
| --- | --- |
| bucket | 录音与转写稿存放的桶名，建议按环境分（`SAI_STORAGE_BUCKET`） |
| 前缀 | 桶内根前缀，默认 `sai/`（`SAI_STORAGE_PREFIX`），多环境共用桶时用它隔离 |
| 区域 / endpoint | 私有化部署给 endpoint；公有云给 region（`SAI_STORAGE_REGION` / `SAI_STORAGE_ENDPOINT`） |
| 凭据 | 只从环境变量或实例角色读取：`SAI_STORAGE_ACCESS_KEY` / `SAI_STORAGE_SECRET_KEY`（或 IAM role），不入库、不进镜像 |
| 生命周期 | 建议对 `sai/*/recording/*` 设保留期规则；撤回是主动删除，不依赖生命周期兜底 |
| 加密 | 服务端加密（SSE）由桶策略负责；本切片只传 key 与 size，不碰密钥 |

- 撤回语义：先删对象再改库；若对象删除失败，事务回滚，撤回报 5xx，由操作员重试
  （宁可撤回未完成，也不留「库里说已删、存储里还在」的状态）。
- 超时与重试：单对象删除超时 3s、重试 2 次（DELETE 幂等）；批量清理按对象逐个删，
  部分成功时返回已删键并在审计 detail 里可见，下一次重试会补齐。
- 录音上传大小上限由 `SAI_MAX_UPLOAD_BYTES` 在进入存储前拦截（413），
  不让对象存储充当校验层。

## ASR（语音转写）

替换点：`app/recording_flow.py` 中的检测分支；生产由 ASR 回调触发。

契约（回调写入 `sai_transcript`）：

```json
{"recording_id": "<uuid>", "segments": [{"start_ms": 0, "end_ms": 6000, "text": "..."}]}
```

- `segments` 必须按 `start_ms` 单调（服务端会排序），`start_ms`/`end_ms` 为毫秒整数。
- 写完转写后调用同一检测分支：`verbal_recorded` 走 `app/detection.py`，其余方式直接出纪要。
- 失败降级：ASR 超时或返回空转写时，任务停在 `consent_check_failed`（`failure_reason=DISCLOSURE_NOT_FOUND`），
  业务员可补书面同意或删录音；不做「空转写也算通过」的降级。
- 幂等：同一 `recording_id` 的重复回调覆盖 `segments` 但复用已有任务与纪要，不重复入队。
