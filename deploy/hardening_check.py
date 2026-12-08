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

from brain_briefing.llm import is_private_url
from brain_briefing.mcpcall import WRITE_NAME, WRITE_VERBS
from brain_briefing.settings import load_env_file, parse_env_file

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
    "CENTRAL_BRAIN_GUARD_DIR", "BRIEFING_SOURCES",
    # alias-guard: chỉ systemd đặt (bảng bí danh, nơi tìm thư viện, file ghi payload kiểm tra)
    "CENTRAL_BRAIN_ALIASES", "OPENCLAW_ENTRY", "CENTRAL_BRAIN_PAYLOAD_AUDIT",
}
LOCAL_PROVIDERS = {"ollama", "lmstudio"}
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_HOST = "generativelanguage.googleapis.com"
# khoá AI Studio: dạng cũ AIza… (39 ký tự) hoặc dạng mới AQ.… (Google cấp từ 2026, cùng điều khoản theo project)
GEMINI_KEY = re.compile(r"AIza[0-9A-Za-z_-]{35}|AQ\.[0-9A-Za-z_-]{40,80}")
ALIAS_PLUGIN = "alias-guard"
ALIAS_PLUGIN_PATH = "${CENTRAL_BRAIN_DIR}/plugins/alias-guard"
# chia tầng model (plugins/alias-guard): model tầng "nhanh" đọc thẳng từ router.mjs để không lệch; agent chỉ-cục-bộ của /noibo
ROUTER_FILE = ROOT / "plugins" / "alias-guard" / "router.mjs"
LOCAL_AGENT = "noibo"
ACP_AGENT = "agy"
AGENT_IDS = {"main", LOCAL_AGENT, ACP_AGENT}
ACP_PROXY_CMD = "${CENTRAL_BRAIN_DIR}/plugins/agy-acp-proxy/proxy.mjs"
ACP_ALLOWED_ENV = {"AGY_ACP_BRIDGE_TOKEN", "AGY_ACP_BRIDGE_PORT"}


def router_fast_model() -> str | None:
    try:
        m = re.search(r'export const FAST_MODEL = "([^"]+)"', ROUTER_FILE.read_text(encoding="utf-8"))
    except OSError:
        return None
    return m.group(1) if m else None
REQUIRED_DENY = {"group:runtime", "group:web", "group:ui", "group:automation", "group:media",
                 "group:messaging", "apply_patch", "sessions_spawn", "sessions_send", "sessions_create", "subagents",
                 "conversations_send", "conversations_turn", "secrets", "presence", "personal_instructions",
                 "sessions", "session_project"}
# lớp 2 cho MCP: chặn tool ghi theo động từ (config/openclaw.json, tên tool MCP = <server>__<tool>)
MCP_WRITE_DENY = {p for verb in WRITE_VERBS for p in (f"*__{verb}_*", f"*__{verb}")}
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
    gemini = env.get("BRAIN_GEMINI_KEY", "")
    if gemini:
        rep.check(bool(GEMINI_KEY.fullmatch(gemini)), "BRAIN_GEMINI_KEY đúng dạng khoá Gemini API",
                  "BRAIN_GEMINI_KEY không giống khoá Gemini API (AIza… 39 ký tự, hoặc dạng mới AQ.…)")
    token = env.get("OPENCLAW_GATEWAY_TOKEN", "")
    rep.check(len(token) >= 32, "OPENCLAW_GATEWAY_TOKEN đủ dài",
              "OPENCLAW_GATEWAY_TOKEN thiếu hoặc < 32 ký tự (openssl rand -hex 32)")
    agy_token = env.get("AGY_ACP_BRIDGE_TOKEN", "")
    rep.check(len(agy_token) >= 32, "AGY_ACP_BRIDGE_TOKEN đủ dài",
              "AGY_ACP_BRIDGE_TOKEN thiếu hoặc < 32 ký tự (chạy install-units.sh để tự sinh)")
    agy_env = ROOT / "data" / "agy-acp.env"
    if agy_env.exists():
        rep.check(mode(agy_env) == 0o600, "data/agy-acp.env quyền 600",
                  f"data/agy-acp.env đang quyền {oct(mode(agy_env) or 0)[2:]} — chmod 600 data/agy-acp.env")
    return env


def openclaw_env(env: dict[str, str]) -> dict[str, str]:
    data = ROOT / "data"
    out = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "NODE_NO_WARNINGS": "1"}
    out.update({k: v for k, v in env.items() if k not in FORBIDDEN_ENV})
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
     lambda v: isinstance(v, list) and bool(v) and all(isinstance(o, str) and re.fullmatch(r"https://[a-z0-9.-]+\.ts\.net", o) for o in v),
     "Control UI chỉ cho phép origin Tailscale (*.ts.net)"),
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
    ("agents.defaults.compaction.memoryFlush.enabled", eq(False), "không tự ghi bộ nhớ khi nén hội thoại"),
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
    ("tools.deny", lambda v: isinstance(v, list) and MCP_WRITE_DENY <= set(v), "chặn tool MCP ghi theo động từ"),
    ("tools.alsoAllow", lambda v: isinstance(v, list) and set(v) <= ALLOWED_EXTRA_TOOLS, "tool thêm chỉ gồm bộ nhớ + file"),
    ("tools.codeMode", eq(False), "tắt code mode (exec ẩn)"),
    ("tools.exec.mode", eq("deny"), "chặn exec"),
    ("tools.elevated.enabled", eq(False), "tắt elevated"),
    ("tools.fs.workspaceOnly", eq(True), "file chỉ trong workspace"),
    ("tools.agentToAgent.enabled", eq(False), "không gọi agent khác"),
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
    """Một provider CỤC BỘ (ở máy/mạng riêng) + tuỳ chọn Gemini API. Có Gemini thì BẮT BUỘC alias-guard bật đủ quyền,
    và mọi đường gửi model không đi qua hook (tác vụ phụ) phải ở cục bộ."""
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
        rep.check(isinstance(purl, str) and is_private_url(purl), f"{name} ở máy/mạng riêng",
                  f"{name}.baseUrl không phải máy/mạng riêng: {purl}")
    gemini = bool(gemini_providers)
    for gname in gemini_providers:
        g = providers[gname]
        rep.check(get(g, "baseUrl") == GEMINI_BASE, f"Gemini ({gname}): đúng địa chỉ API chính thức",
                  f"models.providers.{gname}.baseUrl phải là {GEMINI_BASE}")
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
    # tác vụ phụ (tiêu đề, tường thuật, tóm tắt hoạt động) KHÔNG qua before_model_request → bắt buộc cục bộ
    utility = _model_refs(get(cfg, "agents.defaults.utilityModel"))
    rep.check(bool(utility) and all(ok_ref(r, local_only=True) for r in utility),
              "utilityModel cục bộ (tác vụ phụ không qua alias-guard)",
              f"agents.defaults.utilityModel phải là model cục bộ (đang: {utility or 'trống → dùng model chính'})")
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
    if gemini:
        fast = router_fast_model()
        rep.check(bool(fast) and isinstance(allow, list) and fast in allow,
                  f"tầng nhanh của alias-guard ({fast}) có trong modelPolicy.allow",
                  f"modelPolicy.allow thiếu model tầng nhanh {fast} (plugins/alias-guard/router.mjs FAST_MODEL)")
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


def check_acp(rep: Report, cfg: dict) -> None:
    """Kiểm tra khoá chặt phiên ACP cho Antigravity CLI: chỉ agent agy, đọc tự duyệt, ghi/lệnh hỏi duyệt,
    tắt cầu nối MCP/tool OpenClaw và chặn truyền biến bí mật sang tiến trình con."""
    if get(cfg, "acp") is MISSING:
        return
    rep.check(get(cfg, "acp.enabled") is True and get(cfg, "acp.backend") == "acpx",
              "ACP bật đúng backend acpx", "acp.enabled phải true và acp.backend = acpx")
    rep.check(get(cfg, "acp.defaultAgent") == ACP_AGENT and get(cfg, "acp.allowedAgents") == [ACP_AGENT],
              f"ACP chỉ cho phép agent {ACP_AGENT}",
              f"acp.defaultAgent/allowedAgents phải chỉ gồm {ACP_AGENT}")
    acpx = get(cfg, "plugins.entries.acpx")
    rep.check(isinstance(acpx, dict) and get(acpx, "enabled") is True,
              "plugin acpx bật", "plugins.entries.acpx chưa bật")
    rep.check(get(acpx, "config.permissionMode") in ("approve-reads", "approve-all")
              and get(acpx, "config.nonInteractivePermissions") == "deny",
              f"acpx: permissionMode hợp lệ ({get(acpx, 'config.permissionMode')}), nonInteractivePermissions=deny",
              f"acpx permissionMode/nonInteractivePermissions sai: {get(acpx, 'config.permissionMode')}/{get(acpx, 'config.nonInteractivePermissions')}")
    rep.check(get(acpx, "config.openClawToolsMcpBridge") is False
              and get(acpx, "config.pluginToolsMcpBridge") is False,
              "acpx: tắt cầu nối MCP/tool OpenClaw (không lộ MCP riêng tư sang ACP)",
              "acpx phải đặt openClawToolsMcpBridge=false và pluginToolsMcpBridge=false")
    native = get(acpx, "config.nativeAgents")
    rep.check(isinstance(native, dict) and bool(native) and all(v is False for v in native.values()),
              "acpx: tắt toàn bộ nativeAgents khác",
              f"acpx.config.nativeAgents còn agent bật: {native}")
    agents = get(acpx, "config.agents")
    rep.check(isinstance(agents, dict) and set(agents) == {ACP_AGENT}
              and get(agents, f"{ACP_AGENT}.command") == ACP_PROXY_CMD,
              f"acpx: chỉ định tuyến {ACP_AGENT} qua cầu nối cục bộ",
              f"acpx.config.agents phải chỉ gồm {ACP_AGENT} trỏ tới {ACP_PROXY_CMD}: {agents}")
    allow_env = get(acpx, "config.agentProcessEnvAllow")
    rep.check(isinstance(allow_env, list) and bool(allow_env) and set(allow_env) <= ACP_ALLOWED_ENV,
              "acpx: chỉ truyền biến cầu nối sang proxy (không truyền bí mật MCP/Gemini)",
              f"acpx.config.agentProcessEnvAllow rộng quá: {allow_env}")


def check_agents(rep: Report, cfg: dict, local: list[str], ok_ref: Any) -> None:
    """agents.entries: chỉ main + noibo + agy. noibo CHỈ model cục bộ; agy CHỈ ACP và chặn mọi tool OpenClaw/MCP.
    Nhiều agent → định tuyến tường minh: systemAgent = main, không còn binding Telegram."""
    entries = get(cfg, "agents.entries")
    if entries is MISSING:
        return
    if not isinstance(entries, dict):
        rep.bad("agents.entries phải là object")
        return
    rep.check(set(entries) <= AGENT_IDS, f"agents.entries chỉ gồm {sorted(AGENT_IDS)}",
              f"agents.entries có agent lạ: {sorted(set(entries) - AGENT_IDS)}")
    for aid, entry in entries.items():
        entry = entry if isinstance(entry, dict) else {}
        refs = _model_refs(get(entry, "model")) + _model_refs(get(entry, "utilityModel"))
        rep.check(all(ok_ref(r) for r in refs), f"agent {aid}: model thuộc provider đã khai",
                  f"agent {aid}: model lạ {refs}")
        util = get(entry, "utilityModel")
        if util is not MISSING and aid != LOCAL_AGENT:  # noibo: kiểm chặt hơn bên dưới
            rep.check(bool(_model_refs(util)) and all(ok_ref(r, local_only=True) for r in _model_refs(util)),
                      f"agent {aid}: utilityModel cục bộ", f"agent {aid}: utilityModel phải cục bộ: {util}")
    local_globs = [f"{n}/*" for n in local]
    nb = entries.get(LOCAL_AGENT)
    if isinstance(nb, dict):
        model = get(nb, "model")
        rep.check(isinstance(model, dict) and isinstance(model.get("primary"), str)
                  and ok_ref(model["primary"], local_only=True) and model.get("fallbacks") == [],
                  f"agent {LOCAL_AGENT}: model cục bộ, không dự phòng",
                  f"agent {LOCAL_AGENT}.model phải là {{primary: <cục bộ>, fallbacks: []}}: {model}")
        util = _model_refs(get(nb, "utilityModel"))
        rep.check(bool(util) and all(ok_ref(r, local_only=True) for r in util), f"agent {LOCAL_AGENT}: utilityModel cục bộ",
                  f"agent {LOCAL_AGENT}.utilityModel phải cục bộ: {util}")
        rep.check(get(nb, "modelPolicy.allow") == local_globs, f"agent {LOCAL_AGENT}: modelPolicy chỉ {local_globs}",
                  f"agent {LOCAL_AGENT}.modelPolicy.allow phải là {local_globs}: {get(nb, 'modelPolicy.allow')}")
        deny = get(nb, "tools.deny")
        rep.check(isinstance(deny, list) and {"write", "edit"} <= set(deny), f"agent {LOCAL_AGENT}: không ghi bộ nhớ",
                  f"agent {LOCAL_AGENT}.tools.deny phải có write, edit (MEMORY.md dùng chung → tới Gemini)")
    agy = entries.get(ACP_AGENT)
    if isinstance(agy, dict):
        rep.check(get(agy, "runtime.type") == "acp"
                  and get(agy, "runtime.acp.agent") == ACP_AGENT
                  and get(agy, "runtime.acp.backend") == "acpx",
                  f"agent {ACP_AGENT}: chạy runtime ACP riêng (acpx/{ACP_AGENT})",
                  f"agent {ACP_AGENT}.runtime phải là acp/acpx/{ACP_AGENT}")
        rep.check(get(agy, "tools.deny") == ["*"],
                  f"agent {ACP_AGENT}: chặn toàn bộ tool OpenClaw/MCP riêng tư",
                  f"agent {ACP_AGENT}.tools.deny phải là ['*']: {get(agy, 'tools.deny')}")
    if len(entries) > 1:
        rep.check(get(cfg, "agents.ownership") == "explicit" and get(cfg, "agents.defaults.systemAgent.agentId") == "main",
                  "nhiều agent: main là agent hệ thống (ownership explicit)",
                  "nhiều agent cần agents.ownership = \"explicit\" và agents.defaults.systemAgent.agentId = \"main\"")
        rep.check(get(cfg, "bindings") == [],
                  "không gắn binding kênh ngoài (chỉ dùng App OpenClaw)",
                  f"bindings phải là [] (không gắn Telegram): {get(cfg, 'bindings')}")


def check_config(rep: Report, cfg: dict) -> None:
    for path, pred, label in CONFIG_RULES:
        value = get(cfg, path)
        rep.check(value is not MISSING and pred(value), label,
                  f"{label}: {path} = {json.dumps(None if value is MISSING else value, ensure_ascii=False)[:120]}")
    check_models(rep, cfg)
    check_acp(rep, cfg)
    servers = get(cfg, "mcp.servers")
    if not isinstance(servers, dict) or not servers:
        rep.bad("mcp.servers trống")
        return
    for name, srv in servers.items():
        include = get(srv, "toolFilter.include")
        writes = [t for t in include if WRITE_NAME.match(t)] if isinstance(include, list) else []
        rep.check(isinstance(include, list) and bool(include) and not writes,
                  f"MCP {name}: lọc tool tường minh, không tool ghi",
                  f"MCP {name}: thiếu toolFilter.include hoặc có tool ghi {writes}")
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


def check_resolved_urls(rep: Report, env: dict[str, str], url_vars: set[str] | None = None) -> None:
    keys = (url_vars or set()) | {"PRIVATE_FINANCE_MCP_URL", "HEALTH_MCP_URL", "THP_MCP_URL"}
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
        if env.get("BRAIN_GEMINI_KEY"):
            hosts.append(GEMINI_HOST)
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

    units = ["central-brain-guard.path", "central-brain-guard.timer", "agy-acp-bridge.service"]
    if env.get("BACKUP_DIR"):
        units.append("central-brain-backup.timer")
    for unit in units:
        state = systemd_props(unit, ["ActiveState"]).get("ActiveState")
        rep.check(state == "active", f"{unit} đang bật", f"{unit}: {state}")

    if Path("/etc/systemd/system/agy-acp-bridge.service").exists():
        ap = systemd_props("agy-acp-bridge.service",
                           ["User", "NoNewPrivileges", "InaccessiblePaths", "MainPID"])
        rep.check(ap.get("User") not in ("", "root") and ap.get("NoNewPrivileges") == "yes",
                  f"agy-acp-bridge chạy bằng tài khoản thường ({ap.get('User')}), NoNewPrivileges=yes",
                  "agy-acp-bridge thiếu User thường hoặc NoNewPrivileges=yes")
        inacc = ap.get("InaccessiblePaths", "")
        must_block = [".env", "health-finwealth", "private_finance", "thp", "comm-radar/config", ".ssh"]
        missing_block = [m for m in must_block if m not in inacc]
        rep.check(not missing_block,
                  "agy-acp-bridge: InaccessiblePaths chặn đủ .env, SSH và dữ liệu tài chính/sức khoẻ",
                  f"agy-acp-bridge thiếu InaccessiblePaths: {', '.join(missing_block)}")
        apid = ap.get("MainPID", "0")
        amine = [ln for ln in listen.splitlines() if f"pid={apid}," in ln] if apid not in ("", "0") else []
        apub = []
        for ln in amine:
            local = ln.split()[4]
            host = local.rsplit(":", 1)[0].strip("[]").split("%")[0]
            try:
                if not ipaddress.ip_address(host).is_loopback:
                    apub.append(local)
            except ValueError:
                apub.append(local)
        rep.check(bool(amine) and not apub, f"agy-acp-bridge chỉ mở cổng trên loopback ({len(amine)} socket)",
                  f"agy-acp-bridge mở cổng ngoài loopback: {apub}" if apub else "không thấy socket của agy-acp-bridge")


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
