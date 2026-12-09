#!/usr/bin/env bash
# Cập nhật job cron "Bản tóm tắt buổi sáng" theo config/morning-cron-prompt.txt và danh sách tool cho phép bên dưới,
# rồi in lượt chạy kế tiếp để kiểm tra (sửa job có thể làm OpenClaw đẩy lượt kế sang hôm sau).
# Cách dùng: deploy/cron-morning.sh
set -euo pipefail
. "$(dirname "$0")/_env.sh"

JOB_ID="5e260a2a-5887-42f7-9b1a-21b81abce736"
TOOLS="health__get_upcoming_health,comm-radar__list_tasks,comm-radar__get_pending_requests,thp__get_portfolio_assistant,private-finance__get_upcoming,private-finance__get_credit_cards,phone__get_agenda"

oc_dir="$(env_get BRAIN_OPENCLAW_DIR "$ROOT/vendor/openclaw")"
[ -f "$oc_dir/openclaw.mjs" ] || die "không thấy $oc_dir/openclaw.mjs"
node_bin="$(env_get BRAIN_NODE_BIN)"
if [ -z "$node_bin" ]; then node_bin="$(command -v node || true)"; fi
[ -x "$node_bin" ] || die "không thấy node"
prompt_file="$ROOT/config/morning-cron-prompt.txt"
[ -s "$prompt_file" ] || die "không thấy $prompt_file"

# Token gateway đi qua biến môi trường (không qua dòng lệnh, nên không lộ trong ps).
python3 - "$ENV_FILE" "$ROOT" "$node_bin" "$oc_dir/openclaw.mjs" "$JOB_ID" "$prompt_file" "$TOOLS" <<'PY'
import os, subprocess, sys
from pathlib import Path

env_file, root, node_bin, oc_entry, job_id, prompt_file, tools = sys.argv[1:]
env = os.environ.copy()
for line in Path(env_file).read_text(encoding="utf-8").splitlines():
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1]
    env[k.strip()] = v
env.update({"CENTRAL_BRAIN_DIR": root, "CENTRAL_BRAIN_WORKSPACE": f"{root}/data/workspace",
            "OPENCLAW_CONFIG_PATH": f"{root}/config/openclaw.json", "OPENCLAW_STATE_DIR": f"{root}/data/state",
            "HOME": f"{root}/data/state/home", "NODE_NO_WARNINGS": "1"})
message = Path(prompt_file).read_text(encoding="utf-8").strip()
r = subprocess.run([node_bin, oc_entry, "cron", "edit", job_id, "--message", message, "--tools", tools], env=env)
sys.exit(r.returncode)
PY

python3 -I - "$ROOT/data/state/state/openclaw.sqlite" "$JOB_ID" <<'PY'
import datetime, json, sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
fmt = lambda ms: datetime.datetime.fromtimestamp(ms / 1000).strftime("%d/%m %H:%M") if ms else "—"
for job, state in db.execute("select job_json, state_json from cron_jobs"):
    j, s = json.loads(job), json.loads(state or "{}")
    if j.get("id") != sys.argv[2]:
        continue
    print(f"Job: {j.get('name')} — bật: {j.get('enabled')}")
    print(f"Tool cho phép: {', '.join(j.get('payload', {}).get('toolsAllow') or [])}")
    print(f"Lượt chạy kế tiếp: {fmt(s.get('nextRunAtMs'))}")
PY
