# 测试报告（本单实跑）

环境：Windows / Python 3.14.0 / pytest 9.2.0 / PostgreSQL 16.9（先 `alembic upgrade head` 建表）
命令：`python -m pytest`（`SAI_TEST_DATABASE_URL` 指向真 PG；不设则每个用例一个临时 SQLite 文件）
结果：**100 passed**，0 failed，0 error（`evidence/tests.txt`）

套件是自洽的：指向 PG 时每个用例**前后**都 `TRUNCATE` 这 9 张表，因此不依赖「库原本是干净的」，
任意顺序、任意脏库重跑都一样（`tests/conftest.py::_truncate`）。反过来说，`SAI_TEST_DATABASE_URL`
必须指向专用测试库，别指向有数据的库。

不设 `SAI_TEST_DATABASE_URL` 时同一套用例退化为临时 SQLite：**92 passed, 8 skipped**（8 个仅 PG 用例跳过），
退出码 0；`evidence/tests.txt` 记录的是真 PG 16 的 100 passed 口径。

单条验收可独立复跑（同一真库，逐文件实跑）：

| 命令 | 实测输出 | 退出码 |
| --- | --- | --- |
| `python -m pytest tests/test_ac1_upload_gate.py -q` | 13 passed（14.64s） | 0 |
| `python -m pytest tests/test_ac2_disclosure_gate.py -q` | 12 passed（12.07s） | 0 |
| `python -m pytest tests/test_ac3_revocation_cascade.py -q` | 8 passed（9.07s） | 0 |
| `python -m pytest tests/test_ac4_audit_log.py -q` | 8 passed（7.77s） | 0 |

以上四条命令的完整原始输出（含环境与版本）见 `evidence/acceptance-runs.txt`。

| 验收原文 | 用例 | 断言要点 |
| --- | --- | --- |
| 未登记同意直接上传录音返回 412 CONSENT_REQUIRED（接口测试） | `tests/test_ac1_upload_gate.py` | 412 + `code=CONSENT_REQUIRED` + `consent_state`；录音/转写/任务/对象四张表零行；撤回后再次上传仍 412（`revoked`） |
| 虚构转写稿前 120 秒没有告知话术时，任务状态为 consent_check_failed | `tests/test_ac2_disclosure_gate.py` | `status=consent_check_failed`、`failure_reason=DISCLOSURE_NOT_FOUND`、无纪要、队列 0；命中 12 秒 → `minutes_ready`；仅在 300 秒出现 → 仍失败；120000ms 边界排除、119000ms 纳入；环境词表与组织级窗口/词表覆盖均生效 |
| 撤回同意后存储桩中查不到对应录音与转写稿，纪要标记 consent_revoked | `tests/test_ac3_revocation_cascade.py` | 两个对象键均 `storage.exists=False`、表内对象 0 行、转写 `segments=[]`、录音墓碑 `storage_key=NULL`；纪要 `consent_revoked/removed`、队列 0；重复撤回幂等；其他拜访/其他组织不受影响 |
| 审计日志中能查到同意登记与撤回两条记录 | `tests/test_ac4_audit_log.py` | 过滤 `sai_recording_consent` 恰好两条，动作集合 = {registered, revoked}，同一 resource_id，detail 含 visit/方式/职务/被删对象键；重复撤回不新增；跨组织不可见；审计表无 updated_at/deleted_at |

补充覆盖（同一套用例）：

| 主题 | 文件 | 用例数 |
| --- | --- | --- |
| 登记契约：勾选、声明版本单活/停用、职务脱敏、改登记替换、幂等、跨组织 | `tests/test_consent_registration.py` | 19 |
| 任务状态机：补书面证据恢复、再登记口头不恢复、删录音、已出纪要拒删、幂等键分组织 | `tests/test_task_states.py` | 11 |
| 检测纯函数：窗口开闭、乱序、大小写、坏输入、词表归一化 | `tests/test_detection_unit.py` | 16 |
| 平台约定：统一字段、无姓名字段、无金额字段、9 张表 | `tests/test_platform_conventions.py` | 5 |
| 仅 PG：迁移版本、部分唯一索引谓词、JSONB、并发有效同意被拒、中文回读 | `tests/test_pg_live.py` | 8 |

回放（任意输入 + 标准答案可复算）：

- `python scripts/replay_check.py`：内置 10 条边界样例 + 200 条定种子随机样例，共 **210/210** 与独立
  oracle 一致（`evidence/replay.txt`）。
- `python scripts/replay_check.py --cases-file your.jsonl`：每行 `{segments, keywords, window_seconds,
  expected}`，脚本重算并与 `expected` 比对，全部一致退出 0、任一不一致退出 1 并打印 diff。

迁移与 HTTP 证据：

- `evidence/pg-migration.txt`：9 张表列集合与模型一致、`uq_sai_consent_active_visit` 存在、
  九表各写一行、第二条有效同意被库拒绝（IntegrityError）、非法 `consent_method` 被 CHECK 拒绝
  （`ck_sai_recording_consent_method`）、`downgrade base` 无残留（18 项 OK）。
- `evidence/http-smoke.txt`：uvicorn 真实端口 + httpx（`trust_env=False`）跑完整链路：
  声明发布 → 412 → 登记 → 挂起 → 补证 → 入队 → 撤回 → 存储清零 → 纪要作废 → 审计 → 再上传 412，
  15 个断言全部 OK。`DATABASE_URL` 指向 PG 时这条链路跑在 **PostgreSQL 16.9** 上（脚本先重置 schema、
  再 `alembic upgrade head`），不设时退化为临时 SQLite 文件。
