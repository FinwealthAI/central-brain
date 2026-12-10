// Chính sách gọi tool của central-brain (hook before_tool_call). Phân loại mỗi lần gọi thành:
//   allow   — đọc dữ liệu, ghi bộ nhớ/tính cách (không phải hành động: báo cáo cuối ngày, không hỏi)
//   block   — file quy tắc (AGENTS/TOOLS/BOOTSTRAP/HEARTBEAT), skills/, cấu hình git, ngoài workspace
//   approve — mọi HÀNH ĐỘNG (giai đoạn 1: chủ duyệt tất cả trên App bằng thẻ requireApproval)
// Hai lý do luôn phải hỏi, kể cả khi sau này nới giai đoạn 1:
//   B1 ra ngoài / không rút lại được: gửi cho người khác, xoá, tiền   → severity "critical"
//   B2 người lạ xui khiến: trong CÙNG lượt, agent đã đọc nội dung do người khác viết (comm-radar, tin tức)
import path from "node:path";

// File quy tắc: agent không được sửa (chặn trước; guard vẫn khôi phục nếu lọt)
export const LOCKED_FILES = new Set(["agents.md", "tools.md", "bootstrap.md", "heartbeat.md"]);
const GIT_NAMES = new Set([".git", ".gitattributes", ".gitignore", ".gitmodules"]);

// Tool nội bộ của OpenClaw chỉ đọc / hỏi lại chủ
export const SAFE_TOOLS = new Set([
  "read",
  "memory_search",
  "memory_get",
  "sessions_list",
  "sessions_history",
  "sessions_search",
  "session_status",
  "sessions_yield",
  "conversations_list",
  "ask_user",
  "decision_evaluate",
]);
const FILE_WRITE_TOOLS = new Set(["write", "edit"]);

// Lệnh iPhone (tool nodes, action=invoke) chỉ đọc
export const NODE_READ_COMMANDS = new Set(["calendar.events", "reminders.list", "health.summary"]);
const NODE_READ_ACTIONS = /^(status|list|describe|info|pending)/i;
// Ghi lên CHÍNH iPhone của chủ, tự xoá được, không gửi ai: chạy thẳng nếu lượt chưa đọc dữ liệu người khác (B2 vẫn duyệt)
export const NODE_SELF_WRITE_COMMANDS = new Set(["reminders.add", "calendar.add"]);

// Nội dung do NGƯỜI KHÁC viết → lượt chạy bị "nhiễm" (B2). null = mọi tool của server, trừ danh sách except.
export const TAINT_SOURCES = {
  "comm-radar": { tools: null, except: new Set(["get_radar_health"]) },
  phone: { tools: new Set(["get_agenda"]) }, // lời mời lịch do người lạ gửi được
  finwealth: { tools: new Set(["get_market_news", "get_finwealth_briefs"]) },
};

const READ_MCP = /^(get|list|search|find|read|fetch|check|show|view|count|describe|query)(_|$)/i;
// B1: hành động ra ngoài hoặc không rút lại được
const OUTSIDE = /(send|reply|forward|post|publish|share|email|mail|sms|message|notify|delete|remove|purge|drop|xoa|transfer|pay|chuyen|withdraw|order|trade|buy|sell|mua|ban)/i;

export function splitMcp(toolName) {
  const i = String(toolName).indexOf("__");
  return i > 0 ? { server: toolName.slice(0, i), tool: toolName.slice(i + 2) } : null;
}

export function taintSource(toolName) {
  const m = splitMcp(toolName);
  const src = m && TAINT_SOURCES[m.server];
  if (!src) return null;
  if (src.except?.has(m.tool)) return null;
  return src.tools === null || src.tools.has(m.tool) ? m.server : null;
}

// Đường dẫn file trong tham số write/edit → đường dẫn tương đối trong workspace ("" nếu không có, null nếu ra ngoài)
export function workspacePath(params, workspace, derived = []) {
  const raw = [params?.path, params?.file_path, params?.filePath, ...(Array.isArray(derived) ? derived : [])].filter(
    (p) => typeof p === "string" && p.trim(),
  );
  if (!raw.length) return [];
  return raw.map((p) => {
    const abs = path.isAbsolute(p) ? path.normalize(p) : path.join(workspace || "/", p);
    const rel = workspace ? path.relative(workspace, abs) : p;
    return rel.startsWith("..") || path.isAbsolute(rel) ? null : rel.split(path.sep).join("/");
  });
}

// Vì sao một đường dẫn bị chặn (undefined = không chặn)
export function lockedReason(rel) {
  const parts = rel.split("/").filter(Boolean);
  const lower = parts.map((s) => s.toLowerCase());
  if (lower.some((s) => GIT_NAMES.has(s))) return "cấu hình git";
  // skills/ ở gốc hoặc trong thư mục agent (main/skills/): OpenClaw nạp skill từ đây
  if (lower[0] === "skills" || lower[1] === "skills") return "thư mục skills";
  const base = lower.at(-1) || "";
  if (LOCKED_FILES.has(base) && parts.length <= 2) return `file quy tắc ${parts.at(-1)}`;
  return undefined;
}

const clip = (s, n) => (s.length <= n ? s : `${s.slice(0, n - 1)}…`);

export function describeParams(params, max = 300) {
  try {
    return clip(JSON.stringify(params ?? {}), max);
  } catch {
    return "(không đọc được tham số)";
  }
}

// Trạng thái "nhiễm" theo từng lượt chạy (runId)
export class RunTaint {
  constructor(now = () => Date.now(), ttlMs = 2 * 60 * 60 * 1000) {
    this.now = now;
    this.ttlMs = ttlMs;
    this.runs = new Map(); // runId → { sources: Set, at }
  }

  mark(runId, source) {
    if (!runId || !source) return;
    const t = this.now();
    for (const [k, v] of this.runs) if (t - v.at > this.ttlMs) this.runs.delete(k);
    const cur = this.runs.get(runId) ?? { sources: new Set(), at: t };
    cur.sources.add(source);
    cur.at = t;
    this.runs.set(runId, cur);
  }

  sources(runId) {
    return runId ? [...(this.runs.get(runId)?.sources ?? [])] : [];
  }
}

// Quyết định cho một lần gọi tool. taint = danh sách nguồn đã đọc trong lượt này (TRƯỚC lần gọi này).
// Trả { kind: "allow" | "block" | "approve", reason?, title?, severity?, taintsWith?, fileWrites? }
export function decide(toolName, params, { workspace = "", taint = [], derivedPaths = [] } = {}) {
  const name = String(toolName ?? "");
  const tainted = taint.length > 0;
  const why = tainted ? `Lượt này đã đọc dữ liệu do người khác viết (${taint.join(", ")}).` : "";

  if (SAFE_TOOLS.has(name)) return { kind: "allow" };

  if (FILE_WRITE_TOOLS.has(name)) {
    const rels = workspacePath(params, workspace, derivedPaths);
    if (!rels.length) {
      return { kind: "approve", title: `Ghi file (không rõ đường dẫn)`, severity: "warning", reason: why };
    }
    for (const rel of rels) {
      if (rel === null) return { kind: "block", reason: "ghi ra ngoài workspace" };
      const locked = lockedReason(rel);
      if (locked) return { kind: "block", reason: `không được sửa ${locked} (chủ sửa ở persona/)` };
    }
    // bộ nhớ / tính cách / ghi chú: không hỏi, báo cuối ngày (đánh dấu ⚠ nếu lượt bị nhiễm)
    return { kind: "allow", fileWrites: rels };
  }

  if (name === "nodes") {
    const action = String(params?.action ?? "");
    if (action === "invoke") {
      const cmd = String(params?.invokeCommand ?? params?.command ?? "");
      if (NODE_READ_COMMANDS.has(cmd)) return { kind: "allow" };
      if (NODE_SELF_WRITE_COMMANDS.has(cmd) && !tainted) return { kind: "allow" };
      return { kind: "approve", title: `iPhone: ${cmd || "lệnh không rõ"}`, severity: "warning", reason: why };
    }
    if (NODE_READ_ACTIONS.test(action)) return { kind: "allow" };
    return { kind: "approve", title: `iPhone: ${action || "thao tác không rõ"}`, severity: "warning", reason: why };
  }

  const mcp = splitMcp(name);
  if (mcp) {
    if (READ_MCP.test(mcp.tool)) return { kind: "allow", taintsWith: taintSource(name) };
    const outside = OUTSIDE.test(mcp.tool);
    return {
      kind: "approve",
      title: `${mcp.server}: ${mcp.tool}`,
      severity: outside ? "critical" : "warning",
      reason: [outside ? "Hành động ra ngoài hoặc không rút lại được." : "", why].filter(Boolean).join(" "),
    };
  }

  // tool khác của OpenClaw: giai đoạn 1 hỏi hết
  return { kind: "approve", title: `Tool ${name || "không tên"}`, severity: "warning", reason: why };
}

// Thẻ duyệt hiển thị trên App (tiêu đề ≤ 80, mô tả ≤ 512 ký tự)
export function approvalRequest(decision, params, { toNames = (s) => s } = {}) {
  const detail = toNames(describeParams(params));
  const description = clip([decision.reason, `Tham số: ${detail}`].filter(Boolean).join("\n"), 512);
  return {
    title: clip(toNames(decision.title || "Hành động"), 80),
    description,
    severity: decision.severity || "warning",
    allowedDecisions: ["allow-once", "deny"],
    timeoutMs: 10 * 60 * 1000,
  };
}
