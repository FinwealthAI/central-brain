// node --test (trong plugins/alias-guard): chính sách gọi tool (policy.mjs) + hook before_tool_call của plugin.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import plugin from "./index.mjs";
import { RunTaint, approvalRequest, decide, lockedReason, taintSource, workspacePath } from "./policy.mjs";

process.env.OPENCLAW_ENTRY ||= new URL("../../vendor/openclaw/openclaw.mjs", import.meta.url).pathname;
const WS = "/srv/cb/data/workspace";

test("đọc: tool nội bộ, MCP get_/list_/search_, lệnh iPhone chỉ đọc → cho qua", () => {
  for (const [name, params] of [
    ["read", { path: "MEMORY.md" }],
    ["memory_search", { query: "x" }],
    ["comm-radar__list_tasks", {}],
    ["health__get_upcoming_health", { days: 14 }],
    ["thp__get_portfolio_assistant", {}],
    ["nodes", { action: "invoke", node: "iPhone", invokeCommand: "calendar.events" }],
    ["nodes", { action: "status" }],
  ]) {
    assert.equal(decide(name, params, { workspace: WS }).kind, "allow", name);
  }
});

test("ghi bộ nhớ / tính cách / ghi chú: cho qua, không hỏi (kể cả lượt bị nhiễm)", () => {
  for (const p of ["MEMORY.md", "main/MEMORY.md", "memory/2026-12-08.md", "SOUL.md", "USER.md", `${WS}/main/notes.md`]) {
    const d = decide("write", { path: p, content: "x" }, { workspace: WS, taint: ["comm-radar"] });
    assert.equal(d.kind, "allow", p);
    assert.equal(d.fileWrites.length, 1);
  }
});

test("chặn: file quy tắc, skills/, cấu hình git, ngoài workspace — mọi cách viết hoa/thường", () => {
  for (const p of ["AGENTS.md", "agents.MD", "main/AGENTS.md", "HEARTBEAT.md", "TOOLS.md", "BOOTSTRAP.md",
    "skills/x/SKILL.md", "main/skills/x/SKILL.md", "memory/.git/HEAD", ".gitattributes", "../.env", "/etc/passwd",
    `${WS}/AGENTS.md`]) {
    assert.equal(decide("edit", { path: p }, { workspace: WS }).kind, "block", p);
  }
  // đường dẫn ẩn trong derivedPaths cũng bị xét
  assert.equal(decide("write", { path: "notes.md" }, { workspace: WS, derivedPaths: ["SKILLS/a"] }).kind, "block");
  assert.equal(lockedReason("notes/agents.md/x"), undefined); // chỉ file quy tắc ở gốc hoặc thư mục agent
});

test("ghi không rõ đường dẫn → hỏi", () => {
  assert.equal(decide("write", { content: "x" }, { workspace: WS }).kind, "approve");
  assert.deepEqual(workspacePath({}, WS), []);
});

test("iPhone: lời nhắc/lịch của chủ → chạy thẳng khi lượt sạch; đã đọc dữ liệu người khác → thẻ duyệt", () => {
  for (const cmd of ["reminders.add", "calendar.add"]) {
    assert.equal(decide("nodes", { action: "invoke", invokeCommand: cmd }, { workspace: WS }).kind, "allow");
    const t = decide("nodes", { action: "invoke", invokeCommand: cmd }, { workspace: WS, taint: ["comm-radar"] });
    assert.equal(t.kind, "approve");
    assert.match(t.title, new RegExp(cmd.replace(".", "\\.")));
    assert.match(t.reason, /comm-radar/);
  }
  assert.equal(decide("nodes", { action: "invoke", command: "reminders.add" }, { taint: ["phone"] }).kind, "approve");
});

test("hành động: lệnh iPhone khác, tool MCP ghi, tool lạ → thẻ duyệt", () => {
  const other = decide("nodes", { action: "invoke", invokeCommand: "contacts.add" }, { workspace: WS });
  assert.equal(other.kind, "approve");
  assert.match(other.title, /contacts\.add/);
  assert.equal(decide("nodes", { action: "location_get" }).kind, "approve");
  assert.equal(decide("thp__create_plan", { code: "HPG" }).kind, "approve");
  assert.equal(decide("some_new_tool", {}).kind, "approve");
});

test("B1: ra ngoài / không rút lại được → critical; ghi nội bộ → warning", () => {
  assert.equal(decide("comm-radar__send_reply", {}).severity, "critical");
  assert.equal(decide("private-finance__delete_transaction", {}).severity, "critical");
  assert.equal(decide("private-finance__transfer", {}).severity, "critical");
  assert.equal(decide("private-finance__record_claim", {}).severity, "warning");
});

test("B2: lượt đã đọc dữ liệu người khác → lý do hiện trên thẻ duyệt", () => {
  const d = decide("private-finance__record_claim", { amount: 1 }, { taint: ["comm-radar"] });
  assert.match(d.reason, /comm-radar/);
  const card = approvalRequest(d, { amount: 1, who: "KH-A" }, { toNames: (s) => s.replaceAll("KH-A", "Anh Hùng") });
  assert.match(card.description, /Anh Hùng/); // chủ thấy tên thật
  assert.deepEqual(card.allowedDecisions, ["allow-once", "deny"]);
  assert.ok(card.title.length <= 80 && card.description.length <= 512);
});

test("nguồn gây nhiễm: lịch (lời mời của người lạ)", () => {
  assert.equal(taintSource("phone__get_agenda"), "phone");
});

test("nguồn gây nhiễm: comm-radar (trừ get_radar_health), tin tức finwealth; dữ liệu của chủ thì không", () => {
  assert.equal(taintSource("comm-radar__search_recent_discussions"), "comm-radar");
  assert.equal(taintSource("comm-radar__get_radar_health"), null);
  assert.equal(taintSource("finwealth__get_market_news"), "finwealth");
  assert.equal(taintSource("finwealth__get_portfolio_overview"), null);
  assert.equal(taintSource("health__get_records"), null);
});

test("RunTaint: theo từng lượt, tự dọn lượt cũ", () => {
  let now = 0;
  const t = new RunTaint(() => now, 1000);
  t.mark("r1", "comm-radar");
  assert.deepEqual(t.sources("r1"), ["comm-radar"]);
  assert.deepEqual(t.sources("r2"), []);
  now = 5000;
  t.mark("r2", "finwealth");
  assert.deepEqual(t.sources("r1"), []);
});

function setup() {
  const dir = mkdtempSync(join(tmpdir(), "ag-"));
  writeFileSync(join(dir, "aliases.yaml"), 'entries:\n  - {alias: KH-A, names: ["Anh Hùng"]}\n');
  process.env.CENTRAL_BRAIN_ALIASES = join(dir, "aliases.yaml");
  process.env.CENTRAL_BRAIN_WORKSPACE = WS;
  process.env.OPENCLAW_STATE_DIR = dir;
  const hooks = {};
  plugin.register({ on: (name, fn) => (hooks[name] = fn), logger: { warn() {}, info() {} } });
  return { hooks, dir };
}

test("plugin: đọc comm-radar rồi ghi bộ nhớ → cho qua + nhật ký ⚠; rồi hành động → thẻ duyệt nêu lý do", () => {
  const { hooks, dir } = setup();
  const ctx = { runId: "run-1" };
  assert.equal(hooks.before_tool_call({ toolName: "comm-radar__list_tasks", params: {} }, ctx), undefined);
  assert.equal(hooks.before_tool_call({ toolName: "write", params: { path: "main/MEMORY.md" } }, ctx), undefined);
  const log = readFileSync(join(dir, "alias-guard", "tainted-writes.jsonl"), "utf8").trim().split("\n").map(JSON.parse);
  assert.deepEqual(log[0].paths, ["main/MEMORY.md"]);
  assert.deepEqual(log[0].sources, ["comm-radar"]);
  const r = hooks.before_tool_call({ toolName: "nodes", params: { action: "invoke", invokeCommand: "calendar.add", title: "Họp KH-A" } }, ctx);
  assert.match(r.requireApproval.description, /comm-radar/);
  assert.match(r.requireApproval.description, /Anh Hùng/);
});

test("plugin: lượt không nhiễm ghi bộ nhớ → không ghi nhật ký; sửa AGENTS.md → chặn", () => {
  const { hooks, dir } = setup();
  assert.equal(hooks.before_tool_call({ toolName: "write", params: { path: "MEMORY.md" } }, { runId: "r" }), undefined);
  assert.throws(() => readFileSync(join(dir, "alias-guard", "tainted-writes.jsonl")));
  const r = hooks.before_tool_call({ toolName: "edit", params: { path: "AGENTS.md" } }, { runId: "r" });
  assert.equal(r.block, true);
  assert.match(r.blockReason, /AGENTS\.md/);
});
