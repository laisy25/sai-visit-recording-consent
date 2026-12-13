"""Run the suite and store its raw output as ``evidence/tests.txt`` (UTF-8, LF).

    python scripts/run_tests_evidence.py

``pytest`` is invoked without ``-q`` on purpose: the evidence file keeps the
per-module progress line and the final ``N passed`` summary the platform reads.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = os.getenv("SAI_TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or "sqlite (per-test temp file)"


def main() -> int:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUTF8", "1")
    result = subprocess.run([sys.executable, "-m", "pytest"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = result.stdout.decode("utf-8", "replace")
    head = [
        "# test run evidence",
        f"at        : {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"python    : {sys.version.split()[0]}",
        f"database  : {DB.split('@')[-1] if '@' in DB else DB}",
        "command   : python -m pytest",
        "",
    ]
    path = ROOT / "evidence" / "tests.txt"
    path.parent.mkdir(exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(head) + output.replace("\r\n", "\n"))
    print(output[-2000:])
    print(f"\nwrote {path}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
