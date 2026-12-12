// node --test (trong plugins/alias-guard). Cùng ca với comm-radar/core/tests/test_pseudonym.py::test_deterministic.
import assert from "node:assert/strict";
import { mkdtempSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { Aliaser, AliasTableError, HostMask, TableFile, aliasesPath, mapPayload, parseTable } from "./aliasing.mjs";
import plugin from "./index.mjs";

process.env.OPENCLAW_ENTRY ||= new URL("../../vendor/openclaw/openclaw.mjs", import.meta.url).pathname;

const ENTRIES = parseTable({
  entries: [
    { alias: "KH-A", names: ["Anh Hùng", "Nguyễn Văn Hùng"], phones: ["0901 234 567"], emails: ["hung@abc.vn"] },
    { alias: "Sếp-D", names: ["Dũng"] },
    { alias: "Nhóm-01", names: ["Nhóm KH VIP"] },
    { alias: "TÔI", names: ["Tài", "em Tài"] },
  ],
});
const A = new Aliaser(ENTRIES);

export const CASES = [
  ["a hùng gọi 0901234567 nhờ em Tài gửi báo cáo", "a KH-A gọi [SĐT KH-A] nhờ TÔI gửi báo cáo"],
  ["anh Hùng và chị Tài", "KH-A và chị TÔI"],
  ["Nguyễn Văn Hùng hỏi sếp Dũng", "KH-A hỏi sếp Sếp-D"],
  ["tài khoản, tài chính ổn, lan toả", "tài khoản, tài chính ổn, lan toả"],
  ["mail HUNG@abc.vn hoặc x.y@gmail.com", "mail [EMAIL KH-A] hoặc [EMAIL]"],
  ["gọi +84 912 345 678 hoặc 0912.345.678", "gọi [SĐT] hoặc [SĐT]"],
  ["CCCD số 012345678901", "CCCD số [SỐ GIẤY TỜ]"],
  ["CMND 123456789 và hộ chiếu B1234567", "CMND [SỐ GIẤY TỜ] và hộ chiếu [SỐ GIẤY TỜ]"],
  ["stk 0071 0001 2345 VCB, tk 058C123456 mua 1000 HPG", "stk [STK] VCB, tk [STK] mua 1000 HPG"],
  ["tk mua 1000 HPG giá 25.5, khối lượng 18,097,909", "tk mua 1000 HPG giá 25.5, khối lượng 18,097,909"],
  ["trong Nhóm KH VIP", "trong Nhóm-01"],
];

test("toAliases: cùng kết quả với comm-radar", () => {
  for (const [raw, expected] of CASES) assert.equal(A.toAliases(raw), expected, raw);
});

test("bảng rỗng (chưa ai đặt bí danh): tên đi nguyên văn, SĐT/email/STK vẫn che", () => {
  const empty = new Aliaser(parseTable({ entries: [] }));
  assert.equal(empty.toAliases("anh Hùng gọi 0901234567, stk 0071 0001 2345"), "anh Hùng gọi [SĐT], stk [STK]");
});

test("toNames: bí danh → tên hiển thị, đúng hoa thường, không đụng chữ thường", () => {
  const a = new Aliaser(parseTable({ entries: [{ alias: "KH-A", names: ["Anh Hùng"] }, { alias: "Boss", names: ["Tài"], display: "anh" }] }));
  assert.equal(a.toNames("KH-A nhờ Boss gửi báo cáo; boss khác"), "Anh Hùng nhờ anh gửi báo cáo; boss khác");
  assert.equal(a.toNames("[SĐT KH-A]"), "[SĐT Anh Hùng]");
});

test("bảng: trùng tên hai bí danh → lỗi", () => {
  assert.throws(() => parseTable({ entries: [{ alias: "A", names: ["Hùng"] }, { alias: "B", names: ["hung"] }] }), AliasTableError);
  assert.throws(() => parseTable({ entries: [{ names: ["x"] }] }), AliasTableError);
});

test("mapPayload: không sửa trường được bảo vệ, không sửa tại chỗ", () => {
  const payload = {
    model: "gemini-4-hydrogen",
    systemInstruction: { parts: [{ text: "Chủ là em Tài" }] },
    contents: [
      { role: "user", parts: [{ text: "anh Hùng nhắn gì?" }] },
      { role: "model", parts: [{ functionCall: { name: "comm-radar__list_tasks", args: { requester: "Anh Hùng" } }, thoughtSignature: "Tài" }] },
      { role: "user", parts: [{ functionResponse: { name: "x", response: { text: "Dũng gọi 0912345678" } } }] },
    ],
    tools: [{ functionDeclarations: [{ name: "t", description: "Tài" }] }],
  };
  const before = JSON.stringify(payload);
  const stats = { changed: 0 };
  const out = mapPayload(payload, (s) => A.toAliases(s), stats);
  assert.equal(JSON.stringify(payload), before);
  assert.equal(out.systemInstruction.parts[0].text, "Chủ là TÔI");
  assert.equal(out.contents[0].parts[0].text, "KH-A nhắn gì?");
  assert.deepEqual(out.contents[1].parts[0].functionCall.args, { requester: "KH-A" });
  assert.equal(out.contents[1].parts[0].thoughtSignature, "Tài");
  assert.equal(out.contents[2].parts[0].functionResponse.response.text, "Sếp-D gọi [SĐT]");
  assert.equal(out.tools, payload.tools);
  assert.equal(stats.changed, 4);
});

function fakeApi() {
  const hooks = {};
  return { hooks, api: { on: (name, fn) => (hooks[name] = fn), logger: { warn() {} } } };
}

test("plugin: thiếu bảng → before_model_request ném lỗi (không gửi); message_sending để nguyên", async () => {
  process.env.CENTRAL_BRAIN_ALIASES = join(mkdtempSync(join(tmpdir(), "ag-")), "khong-co.yaml");
  const { hooks, api } = fakeApi();
  plugin.register(api);
  assert.throws(() => hooks.before_model_request({ payload: { contents: [] } }, {}));
  assert.equal(await hooks.message_sending({ content: "KH-A" }), undefined);
});

test("plugin: thay hai chiều + ghi payload kiểm tra + nạp lại khi file đổi", async () => {
  const dir = mkdtempSync(join(tmpdir(), "ag-"));
  const file = join(dir, "aliases.yaml");
  writeFileSync(file, 'entries:\n  - {alias: KH-A, names: ["Anh Hùng"]}\n');
  process.env.CENTRAL_BRAIN_ALIASES = file;
  process.env.CENTRAL_BRAIN_PAYLOAD_AUDIT = join(dir, "audit.jsonl");
  const { hooks, api } = fakeApi();
  plugin.register(api);
  const r = hooks.before_model_request({ payload: { contents: [{ parts: [{ text: "anh Hùng, chị Lan" }] }] } }, {});
  assert.equal(r.payload.contents[0].parts[0].text, "KH-A, chị Lan");
  assert.deepEqual(await hooks.message_sending({ content: "KH-A nhắn" }), { content: "Anh Hùng nhắn" });
  writeFileSync(file, 'entries:\n  - {alias: KH-A, names: ["Anh Hùng"]}\n  - {alias: KH-B, names: ["Lan"]}\n');
  utimesSync(file, new Date(), new Date(Date.now() + 5000));
  const r2 = hooks.before_model_request({ payload: { contents: [{ parts: [{ text: "chị Lan" }] }] } }, {});
  assert.equal(r2.payload.contents[0].parts[0].text, "chị KH-B");
  delete process.env.CENTRAL_BRAIN_PAYLOAD_AUDIT;
});

test("TableFile đọc YAML thật", () => {
  const dir = mkdtempSync(join(tmpdir(), "ag-"));
  const file = join(dir, "a.yaml");
  writeFileSync(file, "entries:\n  - alias: Boss\n    names: [\"Tài\"]\n");
  assert.equal(new TableFile(file).get().toAliases("Tài ơi"), "Boss ơi");
});

test("HostMask: che tài khoản/tên máy, trả đường dẫn thật cho tool", () => {
  const m = new HostMask({ user: "minhanh", host: "minhanh-pc", home: "/home/minhanh" });
  assert.equal(
    m.mask("Working directory: /home/minhanh/workspace | host=minhanh-pc | MinhAnh"),
    "Working directory: /home/owner/workspace | host=owner-pc | owner",
  );
  assert.equal(m.mask("minhanhx và xminhanh giữ nguyên"), "minhanhx và xminhanh giữ nguyên");
  const params = { path: "/home/owner/workspace/MEMORY.md", nested: [{ p: "/home/owner" }], other: "/home/ownerx/a" };
  assert.deepEqual(m.unmaskParams(params), {
    path: "/home/minhanh/workspace/MEMORY.md", nested: [{ p: "/home/minhanh" }], other: "/home/ownerx/a",
  });
  const same = { path: "MEMORY.md" };
  assert.equal(m.unmaskParams(same), same);
  const h = new HostMask({ user: "root", host: "studio-01", home: "/root" });
  assert.equal(h.mask("chạy trên studio-01 với root"), "chạy trên host với root");
  assert.equal(h.unmaskParams({ path: "/root/a" }).path, "/root/a");
});

test("plugin: before_tool_call trả đường dẫn thật; không đổi → undefined", async () => {
  const { userInfo } = await import("node:os");
  const { username, homedir } = userInfo();
  const dir = mkdtempSync(join(tmpdir(), "ag-"));
  const file = join(dir, "aliases.yaml");
  writeFileSync(file, "entries: []\n");
  process.env.CENTRAL_BRAIN_ALIASES = file;
  const { hooks, api } = fakeApi();
  plugin.register(api);
  assert.equal(hooks.before_tool_call({ toolName: "read", params: { path: "MEMORY.md" } }, {}), undefined);
  if (username.length >= 3 && homedir.includes(username) && !["root", "user", "owner", "admin", "node", "ubuntu"].includes(username)) {
    const fake = homedir.replaceAll(username, "owner");
    const r = hooks.before_tool_call({ toolName: "read", params: { path: `${fake}/x.md` } }, {});
    assert.deepEqual(r, { params: { path: `${homedir}/x.md` } });
    const sent = hooks.before_model_request({ payload: { contents: [{ parts: [{ text: `cwd ${homedir}` }] }] } }, {});
    assert.equal(sent.payload.contents[0].parts[0].text, `cwd ${fake}`);
  }
});

test("aliasesPath: systemd → .env (chạy tay) → mặc định là bản chép trong data/ của central-brain", () => {
  const dir = "/srv/x/central-brain/plugins/alias-guard";
  assert.equal(aliasesPath({ CENTRAL_BRAIN_ALIASES: "/a.yaml", BRAIN_ALIASES_FILE: "/b.yaml" }, dir), "/a.yaml");
  assert.equal(aliasesPath({ BRAIN_ALIASES_FILE: " /b.yaml " }, dir), "/b.yaml");
  assert.equal(aliasesPath({ CENTRAL_BRAIN_ALIASES: "  " }, dir), "/srv/x/central-brain/data/aliases/aliases.yaml");
});

test("mapPayload: chỉ bỏ qua 'name' ở vị trí tên tool và 'data' của dữ liệu nhị phân", () => {
  const fn = (s) => A.toAliases(s);
  const payload = {
    contents: [
      { role: "model", parts: [{ functionCall: { name: "Anh Hùng", args: { q: "Anh Hùng" } } }] },
      { role: "user", parts: [{ functionResponse: { name: "Anh Hùng", response: {
        members: [{ name: "Nguyễn Văn Hùng", data: "SĐT 0901 234 567, stk 0071 0001 2345" }] } } }] },
      { role: "user", parts: [{ inlineData: { mimeType: "image/png", data: "0901234567" } }] },
      { role: "user", content: [{ type: "image", source: { type: "base64", media_type: "image/png", data: "0901234567" } }] },
      { role: "tool", name: "Anh Hùng", content: "Anh Hùng" },
      { role: "user", name: "Nguyễn Văn Hùng", content: "chào" },
    ],
  };
  const out = mapPayload(payload, fn);
  assert.equal(out.contents[0].parts[0].functionCall.name, "Anh Hùng");
  assert.equal(out.contents[0].parts[0].functionCall.args.q, "KH-A");
  assert.equal(out.contents[1].parts[0].functionResponse.name, "Anh Hùng");
  assert.deepEqual(out.contents[1].parts[0].functionResponse.response.members[0],
    { name: "KH-A", data: "SĐT [SĐT KH-A], stk [STK]" });
  assert.equal(out.contents[2].parts[0].inlineData.data, "0901234567");
  assert.equal(out.contents[3].content[0].source.data, "0901234567");
  assert.equal(out.contents[4].name, "Anh Hùng");
  assert.equal(out.contents[4].content, "KH-A");
  assert.equal(out.contents[5].name, "KH-A");
});
