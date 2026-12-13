# 错误码与状态词表

所有错误响应形如：

```json
{"detail": {"code": "CONSENT_REQUIRED", "message": "...", "visit_id": "...", "consent_state": "missing"}}
```

前端按 `code` 分支，不解析 `message`。

## 错误码

| code | HTTP | 出现位置 | 含义 / 处置 |
| --- | --- | --- | --- |
| `CONSENT_REQUIRED` | 412 | POST /recordings | 该拜访没有有效同意（`consent_state=missing`），或已撤回（`revoked`）。先调登记接口 |
| `CONSENT_NOT_FOUND` | 404 | GET/DELETE consent | 该拜访从无同意记录（撤回过的拜访 GET 也是 404，但 `consent_state=revoked`） |
| `CONSENT_ACK_REQUIRED` | 422 | POST consent | 没勾「已告知对方本次沟通将录音并用于整理纪要，对方已同意」 |
| `CONSENT_CONFLICT` | 409 | POST consent | 并发登记竞争，唯一索引拒绝了后到的一方；重试即可 |
| `STATEMENT_VERSION_UNKNOWN` | 422 | POST consent | 声明版本号该组织没有维护 |
| `STATEMENT_VERSION_INACTIVE` | 409 | POST consent | 版本已停用，请对当前在用版本登记（历史同意仍保留旧文本） |
| `PAYLOAD_TOO_LARGE` | 413 | POST /recordings | 超过 `SAI_MAX_UPLOAD_BYTES` |
| `INVALID_STATE` | 409 | DELETE recording / POST statement | 纪要已生成时不允许直接删录音（走撤回）；重复版本号 |
| `FORBIDDEN_ROLE` | 403 | 写接口 | 角色不在允许集合；`roles` 字段回显调用方角色 |
| `UNAUTHENTICATED` / `BAD_IDENTITY` | 401 | 全部 | 网关未注入身份头 / 头不是 UUID |
| `NOT_FOUND` | 404 | 录音、任务、声明 | 不存在或不属于本组织 |

## 412 与 409 的响应体样例

上传闸门（HTTP 412）：

```json
{"detail": {"code": "CONSENT_REQUIRED",
            "message": "register recording consent (已告知对方并取得同意) before uploading audio",
            "visit_id": "0f2c...", "consent_state": "missing",
            "hint": "POST /api/sai/visits/{visit_id}/recording-consent"}}
```

`consent_state` 三态：`missing`（从未登记）/ `revoked`（登记过但已撤回）/ `active`（有有效同意，
此时不会返回 412，出现即说明上游数据不一致）。

两个 409 的区别：

| 场景 | code | 额外字段 | 处置 |
| --- | --- | --- | --- |
| 纪要已生成后直接删录音 | `INVALID_STATE` | `task_status=minutes_ready` | 改走撤回同意，不要删录音 |
| 并发登记被唯一索引拒绝 | `CONSENT_CONFLICT` | — | 重试即可，库里已有一条有效同意 |

## consent_method 与字段必填关系

| consent_method | 含义 | 上传后是否检测前 120 秒 | evidence_file_id | 其它必填 |
| --- | --- | --- | --- | --- |
| `verbal_recorded` | 录音开头口头告知 | **检测**，未命中任务挂起 | 可选（补证时建议填） | counterpart_role、statement_version、acknowledged=true |
| `written` | 书面同意 | 不检测，直接出纪要 | 可选 | 同上 |
| `message` | 消息确认（微信/短信） | 不检测，直接出纪要 | 可选 | 同上 |

`confirmed_by` 缺省取调用方 `X-Actor-Id`；`consent_at` 缺省取服务端当前时间（可回溯填）。

## 任务状态（`sai_recording_task.status`）

| 状态 | 含义 | 谁能进 | 下一步 |
| --- | --- | --- | --- |
| `consent_check_failed` | 口头告知录音的前 120 秒未检出告知话术，任务挂起 | 上传时检测未命中 | 补书面/消息同意 → `minutes_ready`；或删录音 → `recording_deleted` |
| `minutes_ready` | 检测通过或无需检测，纪要已生成 | 命中 / 非口头同意 / 补证恢复 | 撤回同意 → `consent_revoked` |
| `recording_deleted` | 挂起后选择删除录音 | DELETE /recordings/{id} | 终态 |
| `consent_revoked` | 同意被撤回，媒体与纪要已按规则处理 | DELETE consent | 终态 |

## 失败原因（`failure_reason`）

| 值 | 含义 |
| --- | --- |
| `DISCLOSURE_NOT_FOUND` | 窗口内没有命中任何告知话术关键词（`keyword_hits=[]`）；补证恢复为 `minutes_ready` 后清空 |

## 纪要状态（`sai_minutes`）

| status | review_status | 含义 |
| --- | --- | --- |
| `pending_review` | `queued` | 等待人工复核 |
| `consent_revoked` | `removed` | 对方撤回同意，纪要作废并移出复核队列（`consent_revoked_at` / `removed_from_queue_at`） |

## 审计动作（`sai_audit_log.action`）

| action | 触发 |
| --- | --- |
| `sai.recording_consent.registered` | 登记成功（含补证登记） |
| `sai.recording_consent.superseded` | 新登记替换了旧有效同意 |
| `sai.recording_consent.revoked` | 撤回（detail 含被删对象键、录音/转写/纪要/任务 id） |
| `sai.recording.uploaded` | 上传成功（闸门已过） |
| `sai.recording.deleted` | 挂起任务删录音 |
| `sai.recording_task.suspended` | 检测未命中导致挂起（detail 含窗口、词表来源、扫描段数） |
| `sai.recording_task.resumed` | 补证恢复 |
| `sai.minutes.created` / `sai.minutes.consent_revoked` | 纪要生成 / 撤回作废 |
| `sai.statement_version.published` | 管理员发布声明版本 |
| `sai.consent_config.updated` | 管理员改窗口或词表 |
