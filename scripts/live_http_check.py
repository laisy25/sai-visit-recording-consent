"""Real-socket HTTP smoke test: uvicorn + httpx over 127.0.0.1, then cleanup.

    python scripts/live_http_check.py

Drives the whole consent -> upload -> suspend -> supplement -> revoke chain through
real HTTP (not the in-process TestClient) and writes ``evidence/http-smoke.txt``.
The loopback client passes ``trust_env=False`` so no proxy environment variable can
hijack the request.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx
import sqlalchemy as sa
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import db as db_module  # noqa: E402

LINES: list[str] = []
FAILURES = 0


def record(ok: bool, label: str, detail: str = "") -> None:
    global FAILURES
    if not ok:
        FAILURES += 1
    LINES.append(f"{'OK  ' if ok else 'FAIL'}  {label}{('  — ' + detail) if detail else ''}")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _prepare_database() -> tuple[str, Path | None]:
    """Point the app at a throw-away database.

    ``DATABASE_URL`` pointing at PostgreSQL 16 -> reset ``public``, migrate with the
    real Alembic chain, run the smoke on the real engine (the platform's target DB).
    Otherwise -> a temporary SQLite file, so the script still runs on a bare machine.
    """
    configured = os.environ.get("DATABASE_URL", "")
    if configured.startswith("postgresql"):
        engine = sa.create_engine(configured, future=True)
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))
        engine.dispose()
        env = dict(os.environ, DATABASE_URL=configured, PYTHONIOENCODING="utf-8")
        migrated = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                                  cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT)
        if migrated.returncode != 0:
            raise SystemExit("alembic upgrade head failed:\n"
                             + migrated.stdout.decode("utf-8", "replace"))
        os.environ["SAI_AUTO_CREATE"] = "0"      # schema comes from the migration
        db_module.configure(configured)
        return configured, None

    tmpdir = Path(tempfile.mkdtemp(prefix="sai-http-"))
    url = f"sqlite+pysqlite:///{(tmpdir / 'http.db').as_posix()}"
    os.environ["DATABASE_URL"] = url
    os.environ["SAI_AUTO_CREATE"] = "1"
    db_module.configure(url)
    db_module.create_all()
    return url, tmpdir


def main() -> int:
    port = free_port()
    url, tmpdir = _prepare_database()

    from app.main import create_app

    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port,
                            log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)

    base = f"http://127.0.0.1:{port}"
    sales = {"X-Actor-Id": str(uuid.uuid4()), "X-Org-Id": "11111111-1111-4111-8111-111111111111",
             "X-Site-Id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "X-Roles": "sai_sales"}
    admin = {**sales, "X-Actor-Id": str(uuid.uuid4()), "X-Roles": "consent_admin"}
    visit = uuid.uuid4()

    LINES.append("# 真实 HTTP 冒烟（uvicorn 真实端口 + httpx，trust_env=False）")
    LINES.append(f"base_url : {base}")
    LINES.append(f"database : {url}")
    LINES.append(f"visit_id : {visit}")
    LINES.append("")
    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            health = client.get(f"{base}/healthz")
            record(health.status_code == 200 and health.json()["tables"] == 9,
                   "GET /healthz", f"{health.status_code} {health.text.strip()}")

            statement = client.post(f"{base}/api/sai/statement-versions", headers=admin, json={
                "version": "v1",
                "statement_text": "虚构声明：本次沟通将录音，仅用于整理拜访纪要，对方已同意。",
                "activate": True})
            record(statement.status_code == 201, "POST /statement-versions（管理员维护声明）",
                   f"{statement.status_code} v1")

            blocked = client.post(f"{base}/api/sai/visits/{visit}/recordings", headers=sales, json={
                "original_filename": "visit-2027-0218.m4a", "duration_seconds": 900,
                "size_bytes": 4718592, "transcript_segments": []})
            detail = blocked.json().get("detail", {})
            record(blocked.status_code == 412 and detail.get("code") == "CONSENT_REQUIRED",
                   "POST /recordings（未登记同意）",
                   f"{blocked.status_code} {detail.get('code')} state={detail.get('consent_state')}")

            active = client.get(f"{base}/api/sai/statement-versions/active", headers=sales)
            record(active.status_code == 200
                   and active.json()["statement"]["version"] == "v1",
                   "GET /statement-versions/active", f"{active.status_code} v1")

            registered = client.post(f"{base}/api/sai/visits/{visit}/recording-consent",
                                     headers=sales, json={
                                         "consent_method": "verbal_recorded",
                                         "acknowledged": True,
                                         "counterpart_role": "园区行政主管",
                                         "statement_version": "v1"})
            record(registered.status_code == 201, "POST /recording-consent（口头告知）",
                   f"{registered.status_code} method=verbal_recorded")

            silent = [
                {"start_ms": 0, "end_ms": 6000, "text": "王经理您好，感谢您抽时间。"},
                {"start_ms": 20000, "end_ms": 26000, "text": "今天想聊聊园区今年的招商计划。"},
            ]
            uploaded = client.post(f"{base}/api/sai/visits/{visit}/recordings", headers=sales,
                                   json={"original_filename": "visit-2027-0218.m4a",
                                         "duration_seconds": 900, "size_bytes": 4718592,
                                         "transcript_segments": silent})
            body = uploaded.json()
            record(uploaded.status_code == 201
                   and body["task"]["status"] == "consent_check_failed"
                   and body["minutes_id"] is None,
                   "POST /recordings（前 120 秒无告知话术）",
                   f"{uploaded.status_code} task={body['task']['status']} "
                   f"reason={body['task']['failure_reason']}")

            queue = client.get(f"{base}/api/sai/review-queue", headers=sales)
            record(queue.json()["total"] == 0, "GET /review-queue（挂起不入队）",
                   f"total={queue.json()['total']}")

            supplement = client.post(f"{base}/api/sai/visits/{visit}/recording-consent",
                                     headers=sales, json={
                                         "consent_method": "written",
                                         "acknowledged": True,
                                         "counterpart_role": "园区行政主管",
                                         "statement_version": "v1",
                                         "evidence_file_id": str(uuid.uuid4())})
            record(supplement.status_code == 201
                   and len(supplement.json()["resumed_task_ids"]) == 1,
                   "POST /recording-consent（补充书面证据）",
                   f"{supplement.status_code} resumed={len(supplement.json()['resumed_task_ids'])}")

            minutes = client.get(f"{base}/api/sai/visits/{visit}/minutes", headers=sales).json()
            record(minutes["items"][0]["status"] == "pending_review"
                   and client.get(f"{base}/api/sai/review-queue",
                                  headers=sales).json()["total"] == 1,
                   "GET /minutes（恢复后进复核队列）",
                   f"status={minutes['items'][0]['status']} queue=1")

            objects = client.get(f"{base}/api/sai/storage-objects", headers=sales,
                                 params={"visit_id": str(visit)}).json()
            record(objects["total"] == 2, "GET /storage-objects（撤回前）",
                   f"kinds={sorted(i['kind'] for i in objects['items'])}")

            revoked = client.delete(f"{base}/api/sai/visits/{visit}/recording-consent",
                                    headers=sales, params={"reason": "对方电话撤回"})
            rev = revoked.json()
            record(revoked.status_code == 200 and len(rev["deleted_storage_keys"]) == 2
                   and rev["review_queue_size"] == 0,
                   "DELETE /recording-consent（撤回级联）",
                   f"{revoked.status_code} purged_keys={len(rev['deleted_storage_keys'])} "
                   f"minutes={len(rev['revoked_minutes_ids'])}")

            after = client.get(f"{base}/api/sai/storage-objects", headers=sales,
                               params={"visit_id": str(visit)}).json()
            record(after["total"] == 0, "GET /storage-objects（撤回后查不到录音与转写稿）",
                   f"total={after['total']}")

            minutes_after = client.get(f"{base}/api/sai/visits/{visit}/minutes",
                                       headers=sales).json()["items"][0]
            record(minutes_after["status"] == "consent_revoked"
                   and minutes_after["review_status"] == "removed",
                   "GET /minutes（纪要标记 consent_revoked 并移出队列）",
                   f"{minutes_after['status']}/{minutes_after['review_status']}")

            audit = client.get(f"{base}/api/sai/audit-events", headers=sales,
                               params={"resource_type": "sai_recording_consent"}).json()
            actions = sorted(item["action"] for item in audit["items"])
            record(audit["total"] == 4
                   and actions.count("sai.recording_consent.registered") == 2
                   and actions.count("sai.recording_consent.revoked") == 1
                   and "sai.recording_consent.superseded" in actions,
                   "GET /audit-events（两次登记 + 被替换 + 撤回）",
                   f"total={audit['total']} {actions}")

            again = client.post(f"{base}/api/sai/visits/{visit}/recordings", headers=sales, json={
                "original_filename": "visit-2027-0218b.m4a", "duration_seconds": 60,
                "size_bytes": 1024, "transcript_segments": []})
            record(again.status_code == 412
                   and again.json()["detail"]["consent_state"] == "revoked",
                   "POST /recordings（撤回后再次上传）",
                   f"{again.status_code} state={again.json()['detail']['consent_state']}")
    except Exception as exc:  # noqa: BLE001 - evidence script
        record(False, "HTTP 冒烟异常", f"{type(exc).__name__}: {exc}")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        db_module.dispose_engine()
        if tmpdir is not None:
            for child in tmpdir.glob("*"):
                try:
                    child.unlink()
                except OSError:
                    pass
            try:
                tmpdir.rmdir()
            except OSError:
                pass

    LINES.append("")
    LINES.append(f"RESULT: {'ALL OK' if FAILURES == 0 else f'{FAILURES} FAILED'}")
    path = ROOT / "evidence" / "http-smoke.txt"
    path.parent.mkdir(exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(LINES) + "\n")
    print("\n".join(LINES))
    print(f"\nwrote {path}")
    return 0 if FAILURES == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
