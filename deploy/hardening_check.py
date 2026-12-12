"""Kiểm tra cấu hình khoá chặt của central-brain (HARDENING.md). Chạy trước khi bật và sau mỗi lần sửa/nâng cấp:

  make hardening                 (= briefing/.venv/bin/python -I deploy/hardening_check.py --runtime)
  --no-tokens   bỏ bước gọi MCP kiểm token chỉ đọc      --runtime   kiểm thêm dịch vụ đang chạy (systemd, cổng mở)

Mã thoát: 0 đạt hết, 1 có mục ✗. Không in bí mật.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from brain_briefing.net import is_private_url
from brain_briefing.mcpcall import WRITE_NAME
from brain_briefing.settings import load_env_file, parse_env_file
from brain_briefing.sources import RENAMED_ENV

ROOT = Path(__file__).resolve().parent.parent
MISSING = object()
KILL_SWITCHES = {"OPENCLAW_NO_AUTO_UPDATE": "1", "DO_NOT_TRACK": "1", "CLAWHUB_DISABLE_TELEMETRY": "1",
                 "OPENCLAW_DISABLE_BONJOUR": "1", "OPENCLAW_DISABLE_CRON_HOST_EXECUTION": "1"}
# EnvironmentFile= của systemd ĐÈ Environment= → .env không được đặt các biến này (vd tắt kill switch, NODE_OPTIONS=--require)
FORBIDDEN_ENV = set(KILL_SWITCHES) | {
    "OPENCLAW_CONFIG_PATH", "OPENCLAW_STATE_DIR", "HOME", "PATH", "LD_PRELOAD", "LD_LIBRARY_PATH",
    # Node: nạp mã / bỏ kiểm chứng chỉ / dùng proxy
    "NODE_OPTIONS", "NODE_PATH", "NODE_TLS_REJECT_UNAUTHORIZED", "NODE_EXTRA_CA_CERTS", "NODE_USE_ENV_PROXY",
    # proxy: chuyển hướng prompt + token ra máy khác (client Python đã trust_env=False, Node/OpenClaw thì chưa chắc)
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    # Python (unit chạy -I, đây là lớp thứ hai)
    "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONUSERBASE",
    # đường dẫn của central-brain: chỉ systemd/Makefile đặt
    "CENTRAL_BRAIN_DIR", "CENTRAL_BRAIN_WORKSPACE", "CENTRAL_BRAIN_WORKSPACE_GIT", "CENTRAL_BRAIN_PERSONA",
    "CENTRAL_BRAIN_GUARD_DIR", "CENTRAL_BRAIN_TAINT_LOG", "BRIEFING_SOURCES",
    # alias-guard: chỉ systemd đặt (bảng bí danh, nơi tìm thư viện, file ghi payload kiểm tra)
    "CENTRAL_BRAIN_ALIASES", "OPENCLAW_ENTRY", "CENTRAL_BRAIN_PAYLOAD_AUDIT",
}
# biến có trong .env nhưng unit gateway bỏ (UnsetEnvironment=): chỉ dịch vụ riêng dùng, agent không cần biết
GATEWAY_UNSET = {"SETTINGS_WEB_PASSWORD", "COMM_RADAR_PROMPT_TOKEN", "COMM_RADAR_STORE_TOKEN"}
LOCAL_PROVIDERS = {"ollama", "lmstudio"}
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_HOST = "generativelanguage.googleapis.com"
# trạm che tên (masking-proxy): mọi lượt gọi model đi qua đây; Gemini chỉ ra Google từ trạm (egress riêng của trạm)
PROXY_PORT = 8730
PROXY_GEMINI_BASE = f"http://127.0.0.1:{PROXY_PORT}/gemini/v1beta"
PROXY_LOCAL_PREFIX = f"http://127.0.0.1:{PROXY_PORT}/local/"
PROXY_UNIT = "central-brain-maskproxy.service"
DEFAULT_LOCAL_UPSTREAMS = "lmstudio=http://127.0.0.1:1234"
# khoá AI Studio: dạng cũ AIza… (39 ký tự) hoặc dạng mới AQ.… (Google cấp từ 2026, cùng điều khoản theo project)
GEMINI_KEY = re.compile(r"AIza[0-9A-Za-z_-]{35}|AQ\.[0-9A-Za-z_-]{40,80}")
ALIAS_PLUGIN = "alias-guard"
ALIAS_PLUGIN_PATH = "${CENTRAL_BRAIN_DIR}/plugins/alias-guard"
# một agent duy nhất; chính sách tool (đọc / ghi bộ nhớ / thẻ duyệt hành động) nằm trong alias-guard
AGENT_IDS = {"main"}
POLICY_FILE = ROOT / "plugins" / "alias-guard" / "policy.mjs"
REQUIRED_DENY = {"group:runtime", "group:web", "group:ui", "group:automation", "group:media",
                 "group:messaging", "apply_patch", "sessions_spawn", "sessions_send", "sessions_create", "subagents",
                 "conversations_send", "conversations_turn", "secrets", "presence", "personal_instructions",
                 "sessions", "session_project"}
ALLOWED_EXTRA_TOOLS = {"memory_search", "memory_get", "read", "write", "edit", "nodes"}
ALLOWED_NODE_COMMANDS = {"calendar.add", "reminders.add", "health.summary"}
REQUIRED_NODE_DENY = {"camera.list", "camera.snap", "camera.clip", "screen.snapshot", "screen.record",
                      "location.get", "contacts.search", "contacts.add", "photos.latest",
                      "sms.send", "sms.search", "system.run", "computer.act"}
PLACEHOLDER_URL = "http://127.0.0.1:9/mcp"
SECRET_LITERAL = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b|\b[a-f0-9]{40,}\b|fwmcp_[A-Za-z0-9]{8,}|\bsk-[A-Za-z0-9]{16,}")


class Report:
    def __init__(self) -> None:
        self.failed = 0

    def ok(self, msg: str) -> None:
        print(f"✓ {msg}")

    def bad(self, msg: str) -> None:
        print(f"✗ {msg}")
        self.failed += 1

    def skip(self, msg: str) -> None:
        print(f"– {msg}")

    def check(self, cond: bool, good: str, bad: str | None = None) -> None:
        if cond:
            self.ok(good)
        else:
            self.bad(bad or good)


def get(obj: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(obj, dict) or part not in obj:
            return MISSING
        obj = obj[part]
    return obj


def mode(path: Path) -> int | None:
    try:
        return stat.S_IMODE(path.lstat().st_mode)
    except OSError:
        return None


# ------------------------------------------------------------------------------------------------ môi trường
TS_ORIGIN = re.compile(r"https://[a-z0-9.-]+\.ts\.net")
CONTROL_UI_ORIGIN_VAR = "${BRAIN_CONTROL_UI_ORIGIN}"


def load_env(rep: Report) -> dict[str, str]:
    env_file = ROOT / ".env"
    env: dict[str, str] = {}
    if not env_file.is_file():
        rep.bad(".env chưa có (cp .env.example .env && chmod 600 .env)")
        return env
    load_env_file(env_file, env)
    dups = parse_env_file(env_file)[1]
    rep.check(not dups, ".env không có biến khai báo hai lần",
              f".env khai báo lặp {', '.join(dups)} — systemd lấy dòng CUỐI; xoá dòng thừa cho rõ")
    rep.check(mode(env_file) == 0o600, ".env quyền 600", f".env đang quyền {oct(mode(env_file) or 0)[2:]} — chmod 600 .env")
    rep.check(env_file.stat().st_uid == os.getuid(), ".env thuộc tài khoản đang chạy", ".env thuộc tài khoản khác")
    bad = sorted(k for k in FORBIDDEN_ENV if k in env)
    rep.check(not bad, ".env không đè biến hệ thống/kill switch",
              f".env đặt biến bị cấm (systemd sẽ đè cấu hình an toàn): {', '.join(bad)}")
    provider = sorted(k for k in env if re.search(r"_(API_KEY|BASE_URL|API_BASE|ENDPOINT)$", k))
    rep.check(not provider, ".env không có biến kiểu nhà cung cấp model",
              f".env có {', '.join(provider)} — OpenClaw đọc biến dạng này để tự bật provider (vd OLLAMA_BASE_URL → "
              "ollama-cloud); xoá hoặc đổi tên")
    for old, new in RENAMED_ENV.items():
        rep.check(not env.get(old, "").strip(), f".env không còn tên cũ {old}",
                  f".env còn {old}: đổi thành {new} (gateway chỉ đọc tên mới)")
    # THP đã nối (hệ môi giới của người dùng gốc) mà thiếu tên nhà đầu tư / chat chứng từ: hai loại nhắc chủ động đang tắt
    # lặng lẽ. Không tính là lỗi (người khác có thể cố ý không dùng), chỉ in ra để thấy.
    if env.get("THP_MCP_TOKEN", "").strip():
        if not env.get("TRADE_DIRECTIVE_INVESTOR", "").strip():
            rep.skip("THP đã cấu hình nhưng TRADE_DIRECTIVE_INVESTOR trống: nhắc 08:00 \"chưa gửi bản tin sáng\" đang tắt")
        if not env.get("PROACTIVE_CASH_CHATS", "").strip():
            rep.skip("THP đã cấu hình nhưng PROACTIVE_CASH_CHATS trống: nhắc 12:00 \"rút tiền cổ tức\" đang tắt")
    ups = env.get("MASK_PROXY_LOCAL_UPSTREAMS", "").strip() or DEFAULT_LOCAL_UPSTREAMS
    bad_up = [u for u in ups.replace(",", " ").split() if "=" not in u or not is_private_url(u.split("=", 1)[1])]
    rep.check(not bad_up, f"trạm che tên: model trên máy ở máy/mạng riêng ({ups})",
              f"MASK_PROXY_LOCAL_UPSTREAMS có địa chỉ không phải máy/mạng riêng: {', '.join(bad_up)} "
              "(trạm sẽ che như đám mây, và egress chặn)")
    gemini = env.get("BRAIN_GEMINI_KEY", "")
    if gemini:
        rep.check(bool(GEMINI_KEY.fullmatch(gemini)), "BRAIN_GEMINI_KEY đúng dạng khoá Gemini API",
                  "BRAIN_GEMINI_KEY không giống khoá Gemini API (AIza… 39 ký tự, hoặc dạng mới AQ.…)")
    origin = env.get("BRAIN_CONTROL_UI_ORIGIN", "")
    rep.check(bool(TS_ORIGIN.fullmatch(origin)), "BRAIN_CONTROL_UI_ORIGIN là địa chỉ Tailscale (https://…ts.net)",
              "BRAIN_CONTROL_UI_ORIGIN thiếu hoặc không phải https://<máy>.<tailnet>.ts.net")
    token = env.get("OPENCLAW_GATEWAY_TOKEN", "")
    rep.check(len(token) >= 32, "OPENCLAW_GATEWAY_TOKEN đủ dài",
              "OPENCLAW_GATEWAY_TOKEN thiếu hoặc < 32 ký tự (openssl rand -hex 32)")
    rep.check(not (ROOT / "data" / "agy-acp.env").exists() and "AGY_ACP_BRIDGE_TOKEN" not in env,
              "không còn token cầu nối agy (đã bỏ phiên chạy lệnh trên PC)",
              "còn data/agy-acp.env hoặc AGY_ACP_BRIDGE_TOKEN trong .env — xoá (agy đã bỏ)")
    return env


def openclaw_env(env: dict[str, str]) -> dict[str, str]:
    data = ROOT / "data"
    out = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "NODE_NO_WARNINGS": "1"}
    out.update({k: v for k, v in env.items() if k not in FORBIDDEN_ENV and k not in GATEWAY_UNSET})
    out.update(KILL_SWITCHES)
    out.update({"CENTRAL_BRAIN_DIR": str(ROOT), "CENTRAL_BRAIN_WORKSPACE": str(data / "workspace"),
                "OPENCLAW_CONFIG_PATH": str(ROOT / "config" / "openclaw.json"),
                "OPENCLAW_STATE_DIR": str(data / "state"), "HOME": str(data / "state" / "home")})
    return out


# ------------------------------------------------------------------------------------------------ file + quyền
def check_files(rep: Report) -> None:
    cfg = ROOT / "config" / "openclaw.json"
    rep.check(mode(cfg) == 0o600, "config/openclaw.json quyền 600", "config/openclaw.json phải quyền 600")
    text = cfg.read_text(encoding="utf-8")
    rep.check(not SECRET_LITERAL.search(text), "openclaw.json không chứa bí mật dạng chữ (chỉ ${VAR})",
              "openclaw.json có chuỗi giống token/khoá — chuyển vào .env và dùng ${VAR}")
    for rel in ("data", "data/state", "data/workspace", "data/workspace.git", "data/guard", "persona"):
        m = mode(ROOT / rel)
        if m is None:
            rep.bad(f"{rel}/ chưa có — chạy deploy/init-workspace.sh")
        else:
            rep.check(m == 0o700, f"{rel}/ quyền 700", f"{rel}/ đang quyền {oct(m)[2:]} — chmod 700")
    ws = ROOT / "data" / "workspace"
    skills = ws / "skills"
    if skills.is_dir() and not skills.is_symlink():
        empty = not any(skills.iterdir())
        rep.check(mode(skills) == 0o500 and empty, "workspace/skills/ rỗng + chỉ đọc",
                  "workspace/skills/ phải rỗng và quyền 500 — chạy brain-briefing guard")
    elif ws.is_dir():
        rep.bad("workspace/skills/ chưa có — chạy deploy/init-workspace.sh")
    rep.check(not (ws / ".git").exists(), "không có .git trong workspace (lịch sử nằm ở data/workspace.git)",
              "có .git trong workspace — agent sửa được cấu hình git; xoá và để guard quản lý")
    persona = ROOT / "persona"
    for name in ("AGENTS.md", "SOUL.md", "USER.md"):
        if not (persona / name).is_file():
            rep.bad(f"persona/{name} chưa có")


# ------------------------------------------------------------------------------------------------ cấu hình OpenClaw
def raw_config(node: str, oc_dir: Path) -> dict:
    script = ("const fs=require('fs');const J=require(require.resolve('json5',{paths:[process.argv[1]]}));"
              "process.stdout.write(JSON.stringify(J.parse(fs.readFileSync(process.argv[2],'utf8'))))")
    out = subprocess.run([node, "-e", script, str(oc_dir), str(ROOT / "config" / "openclaw.json")],
                         capture_output=True, text=True, timeout=60, check=True)
    return json.loads(out.stdout)


def eq(value: Any) -> Callable[[Any], bool]:
    return lambda v: v == value


CONFIG_RULES: list[tuple[str, Callable[[Any], bool], str]] = [
    ("gateway.mode", eq("local"), "gateway chạy cục bộ"),
    ("gateway.bind", eq("loopback"), "gateway chỉ nghe 127.0.0.1"),
    ("gateway.auth.mode", eq("token"), "gateway bắt token"),
    ("gateway.auth.token", eq("${OPENCLAW_GATEWAY_TOKEN}"), "token gateway lấy từ .env"),
    ("gateway.auth.allowTailscale", eq(False), "không tin danh tính Tailscale thay token"),
    ("gateway.tailscale.mode", eq("off"), "không serve/funnel qua Tailscale"),
    ("gateway.controlUi.automaticallyFetchFavicons", eq(False), "Control UI không tự tải favicon ngoài"),
    ("gateway.controlUi.allowExternalEmbedUrls", eq(False), "Control UI không nhúng URL ngoài"),
    ("gateway.controlUi.embedSandbox", eq("strict"), "Control UI embed sandbox mức strict"),
    ("gateway.controlUi.dangerouslyDisableDeviceAuth", eq(False), "Control UI bắt buộc xác thực thiết bị"),
    ("gateway.controlUi.dangerouslyAllowHostHeaderOriginFallback", eq(False), "Control UI không fallback origin theo Host"),
    ("gateway.controlUi.allowedOrigins",
     lambda v: isinstance(v, list) and bool(v) and all(isinstance(o, str) and (o == CONTROL_UI_ORIGIN_VAR or TS_ORIGIN.fullmatch(o))
                                                       for o in v),
     "Control UI chỉ cho phép origin Tailscale (*.ts.net, hoặc ${BRAIN_CONTROL_UI_ORIGIN} trong .env)"),
    ("gateway.http.endpoints.chatCompletions.enabled", eq(False), "tắt API /v1/chat/completions"),
    ("gateway.http.endpoints.responses.enabled", eq(False), "tắt API /v1/responses"),
    ("gateway.nodes.pairing.autoApproveLocal", eq(False), "không tự duyệt node"),
    ("gateway.nodes.pluginTools.enabled", eq(False), "node không tự đăng ký plugin tool"),
    ("gateway.nodes.allowSkills", eq(False), "node không tự nạp skill"),
    ("gateway.nodes.commands.allow",
     lambda v: isinstance(v, list) and set(v) <= ALLOWED_NODE_COMMANDS,
     "lệnh node mở thêm chỉ gồm calendar.add / reminders.add / health.summary"),
    ("gateway.nodes.commands.deny",
     lambda v: isinstance(v, list) and REQUIRED_NODE_DENY <= set(v),
     "chặn toàn bộ lệnh node nhạy cảm (camera, vị trí, danh bạ, ảnh, SMS, exec)"),
    ("update.checkOnStart", eq(False), "không kiểm tra cập nhật"),
    ("update.auto.enabled", eq(False), "không tự cập nhật"),
    ("telemetry.enabled", eq(False), "tắt telemetry"),
    ("discovery.mdns.mode", eq("off"), "tắt mDNS"),
    ("models.catalogRefresh.enabled", eq(False), "không tải danh mục model"),
    ("agents.defaults.skipBootstrap", eq(True), "OpenClaw không tự sinh file nhân cách"),
    ("memory.search.provider", eq("none"), "tìm bộ nhớ không gọi embeddings ngoài"),
    ("plugins.entries.memory-core.config.dreaming.enabled", eq(False), "tắt 'dreaming' (tự ghi bộ nhớ)"),
    ("channels", lambda v: isinstance(v, dict) and v == {}, "chỉ dùng App OpenClaw (tắt toàn bộ kênh ngoài/Telegram)"),
    ("commands.bash", eq(False), "tắt /bash"),
    ("commands.config", eq(False), "tắt /config"),
    ("commands.mcp", eq(False), "tắt /mcp"),
    ("commands.plugins", eq(False), "tắt /plugins"),
    ("commands.debug", eq(False), "tắt /debug"),
    ("commands.restart", eq(False), "tắt /restart, /update"),
    ("tools.profile", eq("messaging"), "bộ tool nền: messaging"),
    ("tools.deny", lambda v: isinstance(v, list) and REQUIRED_DENY <= set(v), "chặn đủ nhóm tool nguy hiểm"),
    ("tools.alsoAllow", lambda v: isinstance(v, list) and set(v) <= ALLOWED_EXTRA_TOOLS, "tool thêm chỉ gồm bộ nhớ + file"),
    ("tools.codeMode", eq(False), "tắt code mode (exec ẩn)"),
    ("tools.exec.mode", eq("deny"), "chặn exec"),
    ("tools.elevated.enabled", eq(False), "tắt elevated"),
    ("tools.fs.workspaceOnly", eq(True), "file chỉ trong workspace"),
    ("tools.agentToAgent.enabled", eq(False), "không gọi agent khác"),
    ("acp.enabled", eq(False), "tắt ACP (không có phiên chạy lệnh trên PC)"),
    ("tools.links.enabled", eq(False), "không tự mở link"),
    ("browser.enabled", eq(False), "tắt trình duyệt"),
    ("hooks.enabled", eq(False), "tắt webhook vào"),
    ("cron.triggers.enabled", eq(False), "tắt cron triggers từ sự kiện ngoài"),
    ("skills.allowBundled", eq([]), "không nạp skill có sẵn"),
    ("skills.install.allowUploadedArchives", eq(False), "không cài skill tải lên"),
]


def _model_refs(value: Any) -> list[str]:
    """"p/m" | {primary, fallbacks} → danh sách ref."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        prim = value.get("primary")
        return ([prim] if isinstance(prim, str) else []) + [f for f in value.get("fallbacks") or [] if isinstance(f, str)]
    return []


def check_models(rep: Report, cfg: dict) -> None:
    """Một provider CỤC BỘ + tuỳ chọn Gemini API, cả hai đi qua trạm che tên (masking-proxy). Có Gemini thì BẮT BUỘC
    alias-guard bật đủ quyền. Tác vụ phụ (không qua hook alias-guard) được dùng Gemini vì trạm che mọi yêu cầu."""
    providers = get(cfg, "models.providers")
    if not isinstance(providers, dict):
        rep.bad("models.providers thiếu")
        return
    local = sorted(set(providers) & LOCAL_PROVIDERS)
    gemini_providers = sorted(set(providers) & {"google", "google-api"})
    extra = sorted(set(providers) - LOCAL_PROVIDERS - {"google", "google-api"})
    rep.check(len(local) == 1 and not extra, f"provider: một model cục bộ ({', '.join(local)})"
              + (" + Gemini API" if gemini_providers else ""),
              f"provider không hợp lệ: cục bộ={local}, khác={extra} (chỉ ollama|lmstudio + google/google-api)")
    for name in local:
        purl = get(providers[name], "baseUrl")
        rep.check(isinstance(purl, str) and (purl == PROXY_LOCAL_PREFIX + name or purl.startswith(f"{PROXY_LOCAL_PREFIX}{name}/")),
                  f"{name} đi qua trạm che tên (cho qua nguyên văn khi đích là máy/mạng nhà)",
                  f"models.providers.{name}.baseUrl phải là {PROXY_LOCAL_PREFIX}{name}/… (địa chỉ thật đặt ở "
                  f"MASK_PROXY_LOCAL_UPSTREAMS trong .env), đang: {purl}")
    gemini = bool(gemini_providers)
    for gname in gemini_providers:
        g = providers[gname]
        rep.check(get(g, "baseUrl") == PROXY_GEMINI_BASE, f"Gemini ({gname}): đi qua trạm che tên",
                  f"models.providers.{gname}.baseUrl phải là {PROXY_GEMINI_BASE} (trạm che tên → {GEMINI_BASE})")
        rep.check(get(g, "apiKey") == "${BRAIN_GEMINI_KEY}", f"Gemini ({gname}): khoá lấy từ .env (BRAIN_GEMINI_KEY)",
                  f'models.providers.{gname}.apiKey phải là "${{BRAIN_GEMINI_KEY}}"')
    allowed_prefix = tuple(f"{n}/" for n in local) + tuple(f"{gname}/" for gname in gemini_providers)

    def ok_ref(ref: str, *, local_only: bool = False) -> bool:
        return ref.startswith(tuple(f"{n}/" for n in local)) if local_only else ref.startswith(allowed_prefix)

    primary = _model_refs(get(cfg, "agents.defaults.model"))
    rep.check(bool(primary) and all(ok_ref(r) for r in primary), "model chính + dự phòng thuộc provider đã khai",
              f"agents.defaults.model có model ngoài danh sách: {primary}")
    fallbacks = get(cfg, "agents.defaults.model.fallbacks")
    rep.check(isinstance(fallbacks, list) and all(isinstance(f, str) and ok_ref(f, local_only=True) for f in fallbacks),
              "model dự phòng chỉ là model cục bộ", f"agents.defaults.model.fallbacks phải là model cục bộ: {fallbacks}")
    # tác vụ phụ (tiêu đề, tường thuật, tóm tắt hoạt động) KHÔNG qua before_model_request, nhưng vẫn qua trạm che tên
    # (provider Gemini bắt buộc trỏ vào trạm, ở trên) → được dùng Gemini. Phải khai rõ (trống = lặng lẽ dùng model chính).
    utility = _model_refs(get(cfg, "agents.defaults.utilityModel"))
    rep.check(bool(utility) and all(ok_ref(r) for r in utility),
              "utilityModel khai rõ" + (" (cục bộ)" if utility and all(ok_ref(r, local_only=True) for r in utility)
                                        else " (Gemini qua trạm che tên)"),
              f"agents.defaults.utilityModel phải khai rõ, thuộc provider đã khai (đang: {utility or 'trống → dùng model chính'})")
    compaction = get(cfg, "agents.defaults.compaction.model")
    if compaction is not MISSING:
        rep.check(isinstance(compaction, str) and ok_ref(compaction), "model nén hội thoại thuộc provider đã khai",
                  f"agents.defaults.compaction.model lạ: {compaction}")
    allow = get(cfg, "agents.defaults.modelPolicy.allow")
    gemini_pat = "|".join(re.escape(gname) for gname in gemini_providers)
    allow_ok = isinstance(allow, list) and bool(allow) and all(
        isinstance(a, str) and (a in {f"{n}/*" for n in local} or (gemini and re.fullmatch(rf"(?:{gemini_pat})/[a-z0-9.-]+", a)))
        for a in allow)
    rep.check(allow_ok, "modelPolicy.allow: cục bộ/* + từng model Gemini cụ thể (không google/*)",
              f"agents.defaults.modelPolicy.allow = {json.dumps(None if allow is MISSING else allow, ensure_ascii=False)}")

    # decisionModel / decisionAssistance của OpenClaw gửi câu hỏi + đoạn hội thoại gần đây KHÔNG qua alias-guard
    # (alias-guard tự gọi Decisions API trên câu đã thay bí danh)
    decision = [k for k in ["agents.defaults.decisionModel"] + [f"agents.entries.{a}.decisionModel"
                for a in (get(cfg, "agents.entries") if isinstance(get(cfg, "agents.entries"), dict) else {})]
                if get(cfg, k) not in (MISSING, "", None)]
    rep.check(not decision and get(cfg, "agents.defaults.experimental.decisionAssistance") is not True,
              "không bật decisionModel/decisionAssistance của OpenClaw (gửi ngữ cảnh không qua alias-guard)",
              f"đang bật decision của OpenClaw: {decision or 'agents.defaults.experimental.decisionAssistance'}")
    check_agents(rep, cfg, local, ok_ref)

    entries = get(cfg, "plugins.entries")
    entries = entries if isinstance(entries, dict) else {}
    trusted = sorted(k for k, v in entries.items() if isinstance(v, dict)
                     and (get(v, "hooks.allowModelRequest") is True or get(v, "hooks.allowConversationAccess") is True))
    rep.check(trusted in ([], [ALIAS_PLUGIN]), "chỉ alias-guard được đọc/sửa yêu cầu gửi model",
              f"plugin khác được quyền đọc hội thoại/sửa yêu cầu model: {trusted}")
    if gemini:
        ag = entries.get(ALIAS_PLUGIN, {})
        rep.check(get(ag, "enabled") is True and get(ag, "hooks.allowModelRequest") is True
                  and get(ag, "hooks.allowConversationAccess") is True,
                  "alias-guard bật + được sửa yêu cầu gửi Gemini",
                  "có Gemini nhưng alias-guard chưa bật đủ (enabled, hooks.allowModelRequest, hooks.allowConversationAccess)")
        rep.check(get(cfg, "plugins.load.paths") == [ALIAS_PLUGIN_PATH], "plugin nạp từ đúng thư mục central-brain",
                  f'plugins.load.paths phải đúng ["{ALIAS_PLUGIN_PATH}"]')
    rep.check(get(cfg, "plugins.entries.alias-guard.enabled") is True and POLICY_FILE.is_file(),
              "alias-guard bật: chặn file quy tắc + thẻ duyệt cho mọi hành động",
              "alias-guard chưa bật hoặc thiếu policy.mjs — tool ghi sẽ chạy không qua duyệt")
    rep.check(get(cfg, "plugins.entries.acpx.enabled") in (MISSING, False), "plugin acpx tắt",
              "plugins.entries.acpx đang bật — agy/ACP đã bỏ")


def check_agents(rep: Report, cfg: dict, local: list[str], ok_ref: Any) -> None:
    """agents.entries: chỉ main. utilityModel (nếu đặt riêng) phải cục bộ; không gắn binding kênh ngoài."""
    entries = get(cfg, "agents.entries")
    if entries is MISSING:
        return
    if not isinstance(entries, dict):
        rep.bad("agents.entries phải là object")
        return
    rep.check(set(entries) <= AGENT_IDS, f"agents.entries chỉ gồm {sorted(AGENT_IDS)}",
              f"agents.entries có agent lạ: {sorted(set(entries) - AGENT_IDS)} (đã gộp về một agent main)")
    for aid, entry in entries.items():
        entry = entry if isinstance(entry, dict) else {}
        refs = _model_refs(get(entry, "model")) + _model_refs(get(entry, "utilityModel"))
        rep.check(all(ok_ref(r) for r in refs), f"agent {aid}: model thuộc provider đã khai",
                  f"agent {aid}: model lạ {refs}")
        util = get(entry, "utilityModel")
        if util is not MISSING:
            rep.check(bool(_model_refs(util)) and all(ok_ref(r, local_only=True) for r in _model_refs(util)),
                      f"agent {aid}: utilityModel cục bộ", f"agent {aid}: utilityModel phải cục bộ: {util}")
    rep.check(get(cfg, "bindings") in (MISSING, []), "không gắn binding kênh ngoài (chỉ dùng App OpenClaw)",
              f"bindings phải là [] (không gắn Telegram): {get(cfg, 'bindings')}")


def check_config(rep: Report, cfg: dict) -> None:
    for path, pred, label in CONFIG_RULES:
        value = get(cfg, path)
        rep.check(value is not MISSING and pred(value), label,
                  f"{label}: {path} = {json.dumps(None if value is MISSING else value, ensure_ascii=False)[:120]}")
    check_models(rep, cfg)
    servers = get(cfg, "mcp.servers")
    if not isinstance(servers, dict) or not servers:
        rep.bad("mcp.servers trống")
        return
    for name, srv in servers.items():
        include = get(srv, "toolFilter.include")
        writes = [t for t in include if WRITE_NAME.match(t)] if isinstance(include, list) else []
        rep.check(isinstance(include, list) and bool(include) and "*" not in include,
                  f"MCP {name}: danh sách trắng tool tường minh"
                  + (f" — {len(writes)} tool ghi, mỗi lần gọi hiện thẻ duyệt: {', '.join(writes)}" if writes else ""),
                  f"MCP {name}: thiếu toolFilter.include (danh sách trắng)")
        auth = get(srv, "headers.Authorization")
        rep.check(isinstance(auth, str) and re.fullmatch(r"Bearer \$\{[A-Z0-9_]+\}", auth) is not None,
                  f"MCP {name}: token lấy từ .env", f"MCP {name}: Authorization phải là 'Bearer ${{VAR}}'")
        url = get(srv, "url")
        ok_url = isinstance(url, str) and (url.startswith("https://") or re.fullmatch(r"\$\{[A-Z0-9_]+\}", url)
                                           or (url.startswith("http://") and is_private_url(url)))
        rep.check(bool(ok_url), f"MCP {name}: URL https hoặc mạng riêng", f"MCP {name}: URL không an toàn: {url}")


VAR_REF = re.compile(r"\$\{([A-Z0-9_]+)\}")


def mcp_url_vars(cfg: Any) -> set[str]:
    servers = get(cfg, "mcp.servers") if cfg is not None else MISSING
    if not isinstance(servers, dict):
        return set()
    return {m for srv in servers.values() for m in VAR_REF.findall(str(get(srv, "url")))}


def check_sources_match(rep: Report, cfg: Any, sources_path: Path = ROOT / "briefing" / "sources.toml") -> None:
    """Mỗi MCP server OpenClaw dùng phải nằm trong sources.toml với CÙNG URL và CÙNG biến token: `check-tokens`
    (đọc sources.toml) mới kiểm đúng token mà OpenClaw thực sự gửi."""
    servers = get(cfg, "mcp.servers")
    if not isinstance(servers, dict):
        return
    try:
        src = tomllib.loads(sources_path.read_text(encoding="utf-8")).get("servers", {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        rep.bad(f"không đọc được {sources_path.name}: {exc}")
        return
    for name, srv in servers.items():
        s = src.get(name)
        if not isinstance(s, dict):
            rep.bad(f"MCP {name}: có trong openclaw.json nhưng không có trong sources.toml — `make tokens` không kiểm")
            continue
        token_var = VAR_REF.findall(str(get(srv, "headers.Authorization")))
        url = str(get(srv, "url"))
        url_var = VAR_REF.fullmatch(url)
        same_url = (s.get("url_env") == url_var.group(1)) if url_var else (s.get("url") == url)
        rep.check(token_var == [s.get("token_env")] and same_url,
                  f"MCP {name}: openclaw.json và sources.toml cùng URL + biến token",
                  f"MCP {name}: openclaw.json ({url}, {token_var}) khác sources.toml "
                  f"({s.get('url') or '${' + str(s.get('url_env')) + '}'}, {s.get('token_env')})")
        include = get(srv, "toolFilter.include")
        declared = set(s.get("write_tools") or [])
        named = {t for t in include if WRITE_NAME.match(t)} if isinstance(include, list) else set()
        stray = sorted(named - declared)
        rep.check(not stray, f"MCP {name}: tool ghi agent thấy đều đã khai báo write_tools trong sources.toml",
                  f"MCP {name}: tool ghi trong toolFilter.include chưa khai báo write_tools: {', '.join(stray)}")


def check_resolved_urls(rep: Report, env: dict[str, str], url_vars: set[str] | None = None) -> None:
    keys = (url_vars or set()) | {"WALLET_MCP_URL", "HEALTH_MCP_URL", "THP_MCP_URL"}
    keys |= {k for k in env if k.endswith("_MCP_URL")}
    for key in sorted(keys):
        url = env.get(key, "")
        if not url:
            rep.bad(f"{key} trống — OpenClaw sẽ từ chối cấu hình; chưa dùng thì đặt {PLACEHOLDER_URL}")
            continue
        if url == PLACEHOLDER_URL:
            rep.skip(f"{key}: địa chỉ giữ chỗ (server chưa dùng)")
            continue
        ok = url.startswith("https://") or (url.startswith("http://") and is_private_url(url))
        rep.check(ok, f"{key}: https hoặc máy/LAN/Tailscale", f"{key}: http tới địa chỉ công khai — token lộ")


def check_auth_profiles(rep: Report, node: str, oc: Path, env: dict[str, str]) -> None:
    """Gemini phải dùng KHOÁ API của project trả phí. Đăng nhập Google (AI Ultra, /login google) theo điều khoản MIỄN PHÍ
    và được OpenClaw ưu tiên hơn khoá → không được có hồ sơ OAuth nào."""
    proc = subprocess.run([node, str(oc), "models", "status", "--json"], capture_output=True, text=True,
                          env=openclaw_env(env), timeout=120, check=False)
    try:
        out = proc.stdout
        data = json.loads(out[out.index("{"):])
    except ValueError:
        rep.bad(f"không đọc được openclaw models status: {proc.stderr.strip()[-200:]}")
        return
    auth = data.get("auth") or {}
    oauth = set(auth.get("providersWithOAuth") or [])
    oauth |= {p.get("provider") for p in auth.get("providers") or [] if (p.get("profiles") or {}).get("oauth")}
    rep.check(not oauth, "không có đăng nhập OAuth nào (Gemini chỉ dùng khoá API trả phí)",
              f"có hồ sơ đăng nhập OAuth: {sorted(oauth)} — đăng nhập Google/AI Ultra theo điều khoản miễn phí; "
              "gỡ bằng: openclaw models auth logout --provider google")
    rep.check(not (auth.get("shellEnvFallback") or {}).get("enabled"), "OpenClaw không lấy khoá từ biến shell",
              "auth.shellEnvFallback đang bật")


def run_openclaw(rep: Report, node: str, oc: Path, env: dict[str, str]) -> None:
    oenv = openclaw_env(env)
    proc = subprocess.run([node, str(oc), "config", "validate", "--json"], capture_output=True, text=True,
                          env=oenv, timeout=120, check=False)
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        result = {}
    warnings = result.get("warnings") or []
    missing_env = [w for w in warnings if str(w.get("message", "")).startswith("Missing env var")]
    other = [w for w in warnings if w not in missing_env]
    rep.check(result.get("valid") is True and not other, "openclaw config validate: hợp lệ",
              f"openclaw config validate: {json.dumps(result.get('issues') or other, ensure_ascii=False)[:400]}"
              if result else f"openclaw config validate: {proc.stderr.strip()[-300:]}")
    for w in missing_env:  # token để trống có chủ đích (server chưa dùng): không phải lỗi, nhưng nêu ra
        rep.skip(f"{w.get('path')}: {w.get('message', '').split(' - ')[0]} (server đó chưa dùng được)")

    proc = subprocess.run([node, str(oc), "security", "audit", "--json"], capture_output=True, text=True,
                          env=oenv, timeout=180, check=False)
    try:
        audit = json.loads(proc.stdout)
    except ValueError:
        rep.bad(f"openclaw security audit không chạy được: {proc.stderr.strip()[-300:]}")
        return
    findings = audit.get("findings") or []
    allowed_acpx_warn = "Detected enabled flag: plugins.entries.acpx.config.permissionMode=approve-all."
    problems = [
        f for f in findings
        if f.get("severity") not in ("info", "ok")
        and not (f.get("checkId") == "config.insecure_or_dangerous_flags"
                 and f.get("severity") == "warn"
                 and f.get("detail") == allowed_acpx_warn)
        and not (f.get("checkId") == "gateway.nodes.allow_commands_dangerous"
                 and f.get("severity") == "warn")
    ]
    if not findings:  # audit luôn có ít nhất mục tóm tắt; rỗng = không đánh giá được (thường do cấu hình lỗi)
        rep.bad("openclaw security audit không trả kết quả — sửa lỗi config validate trước")
    elif problems:
        for f in problems:
            rep.bad(f"security audit [{f.get('severity')}] {f.get('checkId')}: {f.get('title')}")
    else:
        rep.ok(f"openclaw security audit: không có cảnh báo ngoài dự kiến ({len(findings)} mục)")


def check_node_and_source(rep: Report, node: str, oc_dir: Path, env: dict[str, str]) -> None:
    ver = subprocess.run([node, "-p", "process.versions.node"], capture_output=True, text=True, check=False).stdout.strip()
    try:
        v = tuple(int(x) for x in ver.split("."))
        ok = (v[0] == 24 and v >= (24, 22, 1)) or v >= (26, 12, 1)
    except ValueError:
        ok = False
    rep.check(ok, f"Node {ver} đạt mức vá bảo mật", f"Node {ver or '?'}: cần 24.22.1+ hoặc 26.12.1+ ({node})")
    if (oc_dir / ".git").exists():
        want = env.get("BRAIN_OPENCLAW_COMMIT", "6a27c358fd6ccffdaa274b0760eb99085835b588")
        head = subprocess.run(["git", "-C", str(oc_dir), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=False).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(oc_dir), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, check=False).stdout.strip()
        rep.check(head == want and not dirty, f"mã nguồn OpenClaw đúng commit ghim {want[:10]}, không sửa đổi",
                  f"mã nguồn OpenClaw: HEAD {head[:10]} (ghim {want[:10]}){', có sửa đổi' if dirty else ''}")
    else:
        rep.skip(f"{oc_dir} không phải bản clone git (cài từ npm?) — không kiểm được commit")


def check_tokens(rep: Report) -> None:
    proc = subprocess.run([str(ROOT / "briefing" / ".venv" / "bin" / "brain-briefing"), "--env-file",
                           str(ROOT / ".env"), "check-tokens", "--expect", "comm-radar"],
                          capture_output=True, text=True, timeout=300, check=False,
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
                               "CENTRAL_BRAIN_DIR": str(ROOT)})  # môi trường sạch: chỉ .env quyết định
    for line in proc.stdout.splitlines():
        print(line)
        if line.startswith("✗"):
            rep.failed += 1
    if proc.returncode and not any(ln.startswith("✗") for ln in proc.stdout.splitlines()):
        rep.bad(f"check-tokens lỗi: {proc.stderr.strip()[-300:]}")


# ------------------------------------------------------------------------------------------------ đang chạy
def systemd_props(unit: str, props: list[str]) -> dict[str, str]:
    out = subprocess.run(["systemctl", "show", unit, "-p", ",".join(props)], capture_output=True, text=True,
                         check=False).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


PUSH_HOST = "ios-push-relay.openclaw.ai"
PUSH_DIR = Path("/etc/central-brain/pushrelay")


def check_pushrelay(rep: Report, envs: dict[str, str], binds: str) -> None:
    """Thông báo iPhone: Gateway chỉ tới được relay qua trạm cục bộ, và CA chỉ hợp lệ cho đúng tên relay."""
    rep.check(envs.get("NODE_EXTRA_CA_CERTS") == str(PUSH_DIR / "ca.crt"),
              "gateway: chỉ tin thêm CA của trạm chuyển tiếp",
              f"gateway: NODE_EXTRA_CA_CERTS lạ ({envs.get('NODE_EXTRA_CA_CERTS', 'chưa đặt')}) — cài lại unit")
    ca = PUSH_DIR / "ca.crt"
    text = subprocess.run(["openssl", "x509", "-noout", "-text", "-in", str(ca)], capture_output=True, text=True,
                          check=False).stdout if ca.is_file() else ""
    nc = re.search(r"Name Constraints: critical\n(.*?)\n\s*(?:X509v3|Signature|Authority|Subject)", text, re.S)
    rep.check(bool(nc) and nc.group(1).split() == ["Permitted:", f"DNS:{PUSH_HOST}"] and "CA:TRUE, pathlen:0" in text,
              f"CA trạm chuyển tiếp chỉ hợp lệ cho {PUSH_HOST}",
              "CA trạm chuyển tiếp thiếu giới hạn tên (nameConstraints) — sudo deploy/pushrelay-certs.sh --renew")
    keys = sorted(str(k) for k in PUSH_DIR.glob("*.key") if k.name != "leaf.key") if PUSH_DIR.is_dir() else []
    rep.check(not keys, "khoá CA trạm chuyển tiếp đã xoá", f"còn khoá lạ trong {PUSH_DIR}: {keys} — xoá đi")
    leaf = PUSH_DIR / "leaf.crt"
    fresh = leaf.is_file() and subprocess.run(["openssl", "x509", "-checkend", str(30 * 86400), "-noout", "-in",
                                               str(leaf)], capture_output=True, check=False).returncode == 0
    rep.check(fresh, "chứng chỉ trạm chuyển tiếp còn hạn > 30 ngày",
              "chứng chỉ trạm chuyển tiếp sắp/đã hết hạn — sudo deploy/install-units.sh --start")
    rep.check("/etc/central-brain/gateway-hosts:/etc/hosts" in binds, "gateway: /etc/hosts riêng (relay → 127.0.0.2)",
              "gateway: thiếu /etc/hosts riêng — thông báo iPhone sẽ đi thẳng ra ngoài (bị chặn) — cài lại unit")
    hosts = Path("/etc/central-brain/gateway-hosts")
    lines = [ln.split("#", 1)[0].split() for ln in hosts.read_text(encoding="utf-8").splitlines()] \
        if hosts.is_file() else []
    mapped = {ln[0] for ln in lines if PUSH_HOST in ln[1:]}
    rep.check(mapped == {"127.0.0.2"}, f"{PUSH_HOST} chỉ trỏ về 127.0.0.2 trong /etc/hosts của gateway",
              f"/etc/hosts của gateway trỏ {PUSH_HOST} về {sorted(mapped) or 'không đâu'}")
    installed = Path("/usr/local/lib/central-brain/pushrelay.py")
    same = installed.is_file() and installed.read_bytes() == (ROOT / "deploy" / "pushrelay.py").read_bytes()
    rep.check(same, "mã trạm chuyển tiếp đã cài khớp deploy/pushrelay.py",
              "mã trạm chuyển tiếp đã cài khác bản trong repo — sudo deploy/install-units.sh --start")
    q = systemd_props("central-brain-pushrelay.service", ["DynamicUser", "ProtectHome", "IPAddressDeny",
                                                          "IPAddressAllow", "CapabilityBoundingSet"])
    allow = [ipaddress.ip_network(t) for t in q.get("IPAddressAllow", "").split()]
    # phần riêng của trạm (ngoài drop-in chung: loopback/Tailscale/DNS/Google/…): chỉ dải Cloudflare, không dải nào
    # rộng hơn /13 (v4) /29 (v6)
    dropin = Path("/etc/systemd/system/central-brain-.service.d/10-egress.conf")
    shared = {ipaddress.ip_network(t) for ln in (dropin.read_text(encoding="utf-8").splitlines()
                                                 if dropin.is_file() else [])
              if ln.startswith("IPAddressAllow=") for t in ln.split("=", 1)[1].split() if t != "localhost"}
    wide = [str(n) for n in allow if n not in shared and not n.is_loopback
            and n.prefixlen < (13 if n.version == 4 else 29)]
    rep.check(q.get("DynamicUser") == "yes" and q.get("ProtectHome") == "yes" and q.get("CapabilityBoundingSet") == ""
              and "0.0.0.0/0" in q.get("IPAddressDeny", "") and not wide,
              "trạm chuyển tiếp: tài khoản tạm, không thấy /home, mạng ra chỉ dải Cloudflare",
              f"trạm chuyển tiếp: sandbox/mạng sai {wide or ''} — cài lại unit")


def _allowed_nets(path: Path) -> list:
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    return [ipaddress.ip_network(tok) for ln in text.splitlines() if ln.startswith("IPAddressAllow=")
            for tok in ln.split("=", 1)[1].split() if tok != "localhost"]


def check_maskproxy(rep: Report, env: dict[str, str]) -> None:
    """Trạm che tên: đang chạy, sandbox, chỉ nghe loopback; là dịch vụ DUY NHẤT được ra Gemini."""
    p = systemd_props(PROXY_UNIT, ["ActiveState", "User", "NoNewPrivileges", "ProtectSystem", "ProtectHome",
                                   "CapabilityBoundingSet", "Environment", "MainPID", "IPAddressDeny"])
    rep.check(p.get("ActiveState") == "active", "trạm che tên đang chạy (mọi lượt gọi AI đi qua đây)",
              f"trạm che tên: {p.get('ActiveState')} — Gemini và LM Studio đều không gọi được")
    rep.check(p.get("User") not in ("", "root"), f"trạm che tên chạy bằng tài khoản thường ({p.get('User')})",
              "trạm che tên chạy bằng root")
    rep.check(p.get("NoNewPrivileges") == "yes" and p.get("ProtectSystem") == "strict"
              and p.get("ProtectHome") == "tmpfs" and p.get("CapabilityBoundingSet", "x") == "",
              "trạm che tên: sandbox systemd đủ", "trạm che tên: sandbox systemd thiếu — cài lại unit")
    deny = p.get("IPAddressDeny", "")
    rep.check("0.0.0.0/0" in deny and "::/0" in deny, "trạm che tên: chặn mọi IP ngoài danh sách cho phép",
              "trạm che tên: thiếu IPAddressDeny=any")
    envs = dict(kv.split("=", 1) for kv in p.get("Environment", "").split() if "=" in kv)
    aliases = envs.get("CENTRAL_BRAIN_ALIASES", "")
    rep.check(bool(aliases) and Path(aliases).is_file(), "trạm che tên: có bảng bí danh",
              f"trạm che tên: CENTRAL_BRAIN_ALIASES thiếu/không có file ({aliases or 'chưa đặt'}) — Gemini sẽ bị chặn")
    rep.check("CENTRAL_BRAIN_PAYLOAD_AUDIT" not in envs, "trạm che tên: không bật ghi payload kiểm tra",
              "trạm che tên đang ghi payload kiểm tra — xong kiểm tra thì gỡ drop-in")
    pid = p.get("MainPID", "0")
    listen = subprocess.run(["ss", "-H", "-ltnup"], capture_output=True, text=True, check=False).stdout
    mine = [ln.split()[4] for ln in listen.splitlines() if pid not in ("", "0") and f"pid={pid}," in ln]
    rep.check(bool(mine) and all(m.rsplit(":", 1)[0].strip("[]") in ("127.0.0.1", "::1") for m in mine),
              f"trạm che tên chỉ nghe trên máy ({', '.join(mine) or '?'})",
              f"trạm che tên nghe ngoài loopback hoặc không thấy socket: {mine}")
    if env.get("BRAIN_GEMINI_KEY"):
        nets = _allowed_nets(Path(f"/etc/systemd/system/{PROXY_UNIT}.d/20-egress-gemini.conf"))
        try:
            ips = {info[4][0].split("%")[0] for info in socket.getaddrinfo(GEMINI_HOST, 443, proto=socket.IPPROTO_TCP)}
        except OSError:
            rep.skip(f"không phân giải được {GEMINI_HOST}")
            return
        stale = sorted(ip for ip in ips if not any(ipaddress.ip_address(ip) in n for n in nets))
        rep.check(bool(nets) and not stale, f"trạm che tên được ra {GEMINI_HOST}",
                  f"trạm che tên chưa được ra {GEMINI_HOST} ({stale or 'thiếu drop-in'}) — chạy lại sudo deploy/install-units.sh")


def check_runtime(rep: Report, env: dict[str, str]) -> None:
    if not Path("/etc/systemd/system/central-brain-gateway.service").exists():
        rep.skip("chưa cài unit systemd (sudo deploy/install-units.sh) — bỏ qua kiểm tra lúc chạy")
        return
    p = systemd_props("central-brain-gateway.service",
                      ["ActiveState", "User", "NoNewPrivileges", "ProtectSystem", "ProtectHome", "IPAddressDeny",
                       "Environment", "MainPID", "CapabilityBoundingSet", "BindPaths", "BindReadOnlyPaths"])
    rep.check(p.get("ActiveState") == "active", "gateway đang chạy", f"gateway: {p.get('ActiveState')}")
    rep.check(p.get("User") not in ("", "root"), f"gateway chạy bằng tài khoản thường ({p.get('User')})",
              "gateway chạy bằng root")
    rep.check(p.get("NoNewPrivileges") == "yes" and p.get("ProtectSystem") == "strict"
              and p.get("ProtectHome") == "tmpfs" and p.get("CapabilityBoundingSet", "x") == "",
              "gateway: sandbox systemd đủ (NoNewPrivileges, ProtectSystem=strict, ProtectHome=tmpfs, không capability)",
              "gateway: sandbox systemd thiếu — cài lại unit")
    # /home chỉ được gắn lại đúng các thư mục cần: không gắn cả thư mục dự án (lộ .env, persona/, lịch sử git)
    binds = " ".join((p.get("BindPaths", ""), p.get("BindReadOnlyPaths", "")))
    bound = {Path(x.split(":", 1)[0].lstrip("-")) for x in binds.split() if x.strip("-").startswith("/")}
    exposed = sorted(str(b) for b in bound
                     if b in (ROOT, ROOT / "data", ROOT / "persona") or (ROOT / ".env").is_relative_to(b)
                     or b == Path.home())
    rep.check(not exposed, "gateway: chỉ gắn lại thư mục cần thiết của /home",
              f"gateway gắn rộng quá: {', '.join(exposed)} (lộ .env/persona/lịch sử)")
    deny = p.get("IPAddressDeny", "")
    rep.check("0.0.0.0/0" in deny and "::/0" in deny, "gateway: chặn mọi IP ngoài danh sách cho phép",
              "gateway: thiếu IPAddressDeny=any (drop-in egress chưa áp?)")
    envs = dict(kv.split("=", 1) for kv in p.get("Environment", "").split() if "=" in kv)
    missing = [k for k, v in KILL_SWITCHES.items() if envs.get(k) != v]
    rep.check(not missing, "gateway: đủ biến tắt cập nhật/telemetry/cron", f"gateway thiếu: {', '.join(missing)}")
    aliases = envs.get("CENTRAL_BRAIN_ALIASES", "")
    rep.check(bool(aliases) and Path(aliases).is_file(), "gateway: có bảng bí danh cho alias-guard",
              f"gateway: CENTRAL_BRAIN_ALIASES thiếu/không có file ({aliases or 'chưa đặt'}) — Gemini sẽ bị chặn")
    rep.check("/comm-radar/" not in aliases, "gateway: bảng bí danh là bản chép riêng (qua API), không đọc file comm-radar",
              "gateway: CENTRAL_BRAIN_ALIASES trỏ vào file của comm-radar — bỏ BRAIN_ALIASES_FILE trong .env, chạy lại "
              "sudo deploy/install-units.sh --start")
    rep.check("CENTRAL_BRAIN_PAYLOAD_AUDIT" not in envs, "gateway: không bật ghi payload kiểm tra",
              "gateway đang ghi payload kiểm tra (CENTRAL_BRAIN_PAYLOAD_AUDIT) — xong kiểm tra thì gỡ drop-in")

    pid = p.get("MainPID", "0")
    listen = subprocess.run(["ss", "-H", "-ltnup"], capture_output=True, text=True, check=False).stdout
    mine = [ln for ln in listen.splitlines() if f"pid={pid}," in ln] if pid not in ("", "0") else []
    public = []
    for ln in mine:
        local = ln.split()[4]
        host = local.rsplit(":", 1)[0].strip("[]").split("%")[0]
        try:
            if not ipaddress.ip_address(host).is_loopback:
                public.append(local)
        except ValueError:
            public.append(local)
    rep.check(bool(mine) and not public, f"gateway chỉ mở cổng trên loopback ({len(mine)} socket)",
              f"gateway mở cổng ngoài loopback: {public}" if public else "không thấy socket của gateway")

    dropin = Path("/etc/systemd/system/central-brain-.service.d/10-egress.conf")
    if dropin.is_file():
        text = dropin.read_text(encoding="utf-8")
        nets = [ipaddress.ip_network(tok) for ln in text.splitlines() if ln.startswith("IPAddressAllow=")
                for tok in ln.split("=", 1)[1].split() if tok != "localhost"]
        hosts = [h.strip() for h in (env.get("EGRESS_HOSTS") or "finwealth.vn").split(",") if h.strip()]
        # Gemini chỉ mở cho trạm che tên (drop-in riêng), không cho gateway/bản tin
        rep.check("# Gemini API" not in text, "gateway và các dịch vụ khác KHÔNG tự ra Gemini (chỉ trạm che tên)",
                  "drop-in egress chung còn mở dải IP Google — chạy lại sudo deploy/install-units.sh")
        for host in hosts:
            try:
                ips = {info[4][0].split("%")[0] for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)}
            except OSError:
                rep.skip(f"không phân giải được {host}")
                continue
            stale = sorted(ip for ip in ips if not any(ipaddress.ip_address(ip) in n for n in nets))
            rep.check(not stale, f"IP {host} nằm trong danh sách cho phép",
                      f"{host} đổi IP {stale} — chạy lại sudo deploy/install-units.sh")
    else:
        rep.bad("thiếu drop-in egress — chạy lại sudo deploy/install-units.sh")

    check_pushrelay(rep, envs, binds)
    check_maskproxy(rep, env)

    units = [PROXY_UNIT, "central-brain-guard.path", "central-brain-guard.timer", "central-brain-digest.timer",
             "central-brain-pushrelay.socket", "central-brain-cronwatch.timer", "central-brain-proactive.timer",
             "central-brain-aliases.timer"]
    if env.get("BACKUP_DIR"):
        units.append("central-brain-backup.timer")
    if env.get("PHONE_INGEST_TOKEN"):
        units.append("central-brain-phone.service")
    if env.get("SETTINGS_WEB_PASSWORD"):  # trang cài đặt: chỉ 127.0.0.1, mật khẩu đủ dài
        units.append("central-brain-settings.service")
        listen = env.get("SETTINGS_WEB_LISTEN") or "127.0.0.1:8740"
        rep.check(len(env["SETTINGS_WEB_PASSWORD"]) >= 16, "SETTINGS_WEB_PASSWORD đủ dài",
                  "SETTINGS_WEB_PASSWORD dưới 16 ký tự — đặt lại (openssl rand -base64 24)")
        rep.check(listen.rpartition(":")[0] in ("127.0.0.1", "localhost", "[::1]"), "trang cài đặt chỉ nghe 127.0.0.1",
                  f"SETTINGS_WEB_LISTEN={listen} — chỉ được 127.0.0.1 (ra ngoài dùng tailscale serve)")
    if env.get("COMM_RADAR_PROMPT_TOKEN") and env.get("BRAIN_GEMINI_KEY"):  # đề xuất prompt cho comm-radar
        units.append("central-brain-prompttune.timer")
        rep.check(len(env["COMM_RADAR_PROMPT_TOKEN"]) >= 24, "COMM_RADAR_PROMPT_TOKEN đủ dài",
                  "COMM_RADAR_PROMPT_TOKEN dưới 24 ký tự — đặt lại (openssl rand -hex 24), cùng giá trị PROMPT_TUNE_TOKEN bên comm-radar")
    if env.get("COMM_RADAR_STORE_TOKEN"):  # dữ liệu cần lưu: danh mục luồng ghi cho comm-radar
        units.append("central-brain-storecatalog.timer")
        rep.check(len(env["COMM_RADAR_STORE_TOKEN"]) >= 24, "COMM_RADAR_STORE_TOKEN đủ dài",
                  "COMM_RADAR_STORE_TOKEN dưới 24 ký tự — đặt lại (openssl rand -hex 24), cùng giá trị STORE_TOKEN bên comm-radar")
    for unit in units:
        state = systemd_props(unit, ["ActiveState"]).get("ActiveState")
        rep.check(state == "active", f"{unit} đang bật", f"{unit}: {state}")

    rep.check(not Path("/etc/systemd/system/agy-acp-bridge.service").exists(),
              "không còn cầu nối agy (phiên chạy lệnh trên PC)",
              "agy-acp-bridge.service vẫn cài — sudo systemctl disable --now agy-acp-bridge && "
              "sudo rm /etc/systemd/system/agy-acp-bridge.service")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--no-tokens", action="store_true")
    ap.add_argument("--runtime", action="store_true")
    args = ap.parse_args(argv)
    rep = Report()

    print("== .env")
    env = load_env(rep)
    print("== file + quyền")
    check_files(rep)

    node = env.get("BRAIN_NODE_BIN") or "node"
    oc_dir = Path(env.get("BRAIN_OPENCLAW_DIR") or ROOT / "vendor" / "openclaw")
    oc = oc_dir / "openclaw.mjs"
    print("== OpenClaw")
    if not oc.is_file():
        rep.bad(f"không thấy {oc} — chạy deploy/install-openclaw.sh hoặc đặt BRAIN_OPENCLAW_DIR")
    else:
        check_node_and_source(rep, node, oc_dir, env)
        cfg = None
        try:
            cfg = raw_config(node, oc_dir)
            check_config(rep, cfg)
            check_sources_match(rep, cfg)
        except (subprocess.SubprocessError, ValueError) as exc:
            rep.bad(f"không đọc được config/openclaw.json: {exc}")
        check_resolved_urls(rep, env, mcp_url_vars(cfg))
        run_openclaw(rep, node, oc, env)
        check_auth_profiles(rep, node, oc, env)
    if args.no_tokens:
        rep.skip("bỏ qua kiểm token MCP (--no-tokens)")
    else:
        print("== token MCP")
        check_tokens(rep)
    if args.runtime:
        print("== đang chạy")
        check_runtime(rep, env)

    print(f"\n{'KHÔNG ĐẠT: ' + str(rep.failed) + ' mục ✗' if rep.failed else 'ĐẠT'}")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
