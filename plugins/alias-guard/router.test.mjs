// node --test (trong plugins/alias-guard): chia tầng model + lệnh /nhanh /suyluan /tudong /noibo.
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import plugin, { LOCAL_AGENT, LOCAL_SESSION, messageText } from "./index.mjs";
import { DECISION_URL, FAST_MODEL, TierState, applyThinking, classify, pickTier, resolveOverride } from "./router.mjs";

process.env.OPENCLAW_ENTRY ||= new URL("../../vendor/openclaw/openclaw.mjs", import.meta.url).pathname;

const CONFIG = {
  agents: {
    defaults: {
      model: { primary: "google-api/gemini-4-hydrogen", fallbacks: ["lmstudio/qwen/qwen4-35b-a3b"] },
      utilityModel: { primary: "lmstudio/qwen/qwen4-35b-a3b" },
    },
    entries: { main: {}, noibo: { model: { primary: "lmstudio/qwen/qwen4-35b-a3b", fallbacks: [] } } },
  },
};

function setup({ key = "AQ.test", runtime = {} } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "ag-r-"));
  const file = join(dir, "aliases.yaml");
  writeFileSync(file, 'entries:\n  - {alias: KH-A, names: ["Anh Hùng"]}\n');
  process.env.CENTRAL_BRAIN_ALIASES = file;
  process.env.BRAIN_GEMINI_KEY = key;
  delete process.env.CENTRAL_BRAIN_PAYLOAD_AUDIT;
  const hooks = {};
  const commands = {};
  const logs = [];
  plugin.register({
    on: (name, fn) => (hooks[name] = fn),
    registerCommand: (c) => (commands[c.name] = c),
    logger: { info: (m) => logs.push(m), warn: (m) => logs.push(m) },
    config: CONFIG,
    runtime,
  });
  return { hooks, commands, logs };
}

function fakeFetch(probs, seen = []) {
  return async (url, init) => {
    seen.push({ url, body: JSON.parse(init.body), headers: init.headers });
    return { ok: true, json: async () => ({ answers: { tier: { type: "choice", probabilities: probs } }, usage: {} }) };
  };
}

test("pickTier: chỉ hạ/nâng khi đủ chắc, còn lại mặc định", () => {
  assert.equal(pickTier({ nhanh: 0.88, macdinh: 0.1, suyluan: 0.02 }).tier, "nhanh");
  assert.equal(pickTier({ nhanh: 0.05, macdinh: 0.1, suyluan: 0.85 }).tier, "suyluan");
  assert.equal(pickTier({ nhanh: 0.6, macdinh: 0.3, suyluan: 0.1 }).tier, "macdinh");
  assert.equal(pickTier({}).tier, "macdinh");
});

test("classify: gửi đúng endpoint, model, khoá trong header; HTTP lỗi → ném", async () => {
  const seen = [];
  const r = await classify("giá HPG", { key: "K", fetchImpl: fakeFetch({ nhanh: 0.9 }, seen) });
  assert.equal(r.tier, "nhanh");
  assert.equal(seen[0].url, DECISION_URL);
  assert.equal(seen[0].body.model, "gemini-decision-1");
  assert.equal(seen[0].body.input, "giá HPG");
  assert.equal(seen[0].headers["x-goog-api-key"], "K");
  await assert.rejects(classify("x", { key: "K", fetchImpl: async () => ({ ok: false, status: 429 }) }), /429/);
  await assert.rejects(classify("x", { key: "" }), /BRAIN_GEMINI_KEY/);
});

test("resolveOverride: nhanh → flash-lite, dự phòng = model chính rồi cục bộ; tầng khác không đổi", () => {
  const s = { primary: "google-api/gemini-4-hydrogen", fallbacks: ["lmstudio/q"] };
  assert.deepEqual(resolveOverride("nhanh", s), {
    providerOverride: "google-api",
    modelOverride: FAST_MODEL.split("/")[1],
    fallbacksOverride: ["google-api/gemini-4-hydrogen", "lmstudio/q"],
  });
  assert.equal(resolveOverride("macdinh", s), undefined);
  assert.equal(resolveOverride("suyluan", s), undefined);
});

test("applyThinking: chỉ tầng suyluan, đặt HIGH, không sửa tại chỗ", () => {
  const p = { contents: [], generationConfig: { temperature: 1, thinkingConfig: { thinkingLevel: "LOW", thinkingBudget: 10 } } };
  const out = applyThinking(p, "suyluan");
  assert.deepEqual(out.generationConfig, { temperature: 1, thinkingConfig: { thinkingLevel: "HIGH" } });
  assert.equal(p.generationConfig.thinkingConfig.thinkingLevel, "LOW");
  assert.equal(applyThinking(p, "macdinh"), p);
  assert.equal(applyThinking({ contents: [] }, "suyluan").generationConfig.thinkingConfig.thinkingLevel, "HIGH");
  // Interactions API (payload thật của gemini-4-hydrogen)
  const ia = { model: "gemini-4-hydrogen", input: [], generation_config: { thinking_summaries: "auto", thinking_level: "low" } };
  const ia2 = applyThinking(ia, "suyluan");
  assert.deepEqual(ia2.generation_config, { thinking_summaries: "auto", thinking_level: "high" });
  assert.equal(ia2.generationConfig, undefined);
  assert.equal(ia.generation_config.thinking_level, "low");
  assert.deepEqual(applyThinking({ input: [] }, "suyluan").generation_config, { thinking_level: "high" });
  const odd = { messages: [] };
  assert.equal(applyThinking(odd, "suyluan"), odd);
});

test("TierState: lựa chọn chờ dùng một lần, hết hạn sau 30 phút", () => {
  let t = 0;
  const s = new TierState(() => t);
  s.setPending("k", "nhanh");
  assert.equal(s.takePending("k"), "nhanh");
  assert.equal(s.takePending("k"), undefined);
  s.setPending("k", "suyluan");
  t = 31 * 60 * 1000;
  assert.equal(s.takePending("k"), undefined);
});

test("before_model_resolve: phân loại câu ĐÃ thay bí danh; nhanh → flash-lite", async (t) => {
  const seen = [];
  t.mock.method(globalThis, "fetch", fakeFetch({ nhanh: 0.92, macdinh: 0.05, suyluan: 0.03 }, seen));
  const { hooks, logs } = setup();
  const r = await hooks.before_model_resolve({ prompt: "anh Hùng nhờ xem giá HPG" }, { agentId: "main", sessionKey: "s", runId: "r1", trigger: "user" });
  assert.equal(seen[0].body.input, "KH-A nhờ xem giá HPG");
  assert.equal(r.modelOverride, "gemini-3.5-flash-lite");
  assert.deepEqual(r.fallbacksOverride, ["google-api/gemini-4-hydrogen", "lmstudio/qwen/qwen4-35b-a3b"]);
  assert.match(logs.at(-1), /tầng nhanh \(phân loại p=0\.92/);
});

test("before_model_resolve: lỗi phân loại / không có khoá / agent noibo / lượt không phải của chủ → không gọi, mặc định", async (t) => {
  t.mock.method(globalThis, "fetch", async () => {
    throw new Error("mạng");
  });
  let { hooks, logs } = setup();
  assert.equal(await hooks.before_model_resolve({ prompt: "giá HPG" }, { agentId: "main", runId: "a" }), undefined);
  assert.match(logs.at(-1), /tầng macdinh \(phân loại lỗi: mạng/);
  const calls = [];
  t.mock.method(globalThis, "fetch", async (...a) => calls.push(a));
  ({ hooks } = setup({ key: "" }));
  assert.equal(await hooks.before_model_resolve({ prompt: "giá HPG" }, { agentId: "main" }), undefined);
  ({ hooks } = setup());
  assert.equal(await hooks.before_model_resolve({ prompt: "giá HPG" }, { agentId: LOCAL_AGENT }), undefined);
  assert.equal(await hooks.before_model_resolve({ prompt: "giá HPG" }, { agentId: "main", trigger: "cron" }), undefined);
  assert.equal(await hooks.before_model_resolve({ prompt: "x".repeat(2000) }, { agentId: "main" }), undefined);
  assert.equal(calls.length, 0);
});

test("lệnh /nhanh /suyluan: có câu hỏi → chuyển agent + tầng; không câu hỏi → áp cho câu sau; /tudong huỷ", async (t) => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (...a) => calls.push(a));
  const { hooks, commands } = setup();
  assert.deepEqual(Object.keys(commands).sort(), ["nhanh", "noibo", "suyluan", "tudong"]);
  assert.deepEqual(commands.suyluan.handler({ args: " vì sao HPG giảm ", sessionKey: "s" }), { continueAgent: { prompt: "vì sao HPG giảm" } });
  assert.equal(await hooks.before_model_resolve({ prompt: "vì sao HPG giảm" }, { agentId: "main", sessionKey: "s", runId: "r2" }), undefined);
  // tầng suyluan → payload Gemini của lượt r2 có thinking HIGH; nén hội thoại thì không
  const req = (kind) => ({ provider: "google", requestKind: kind, payload: { input: [{ type: "text", text: "anh Hùng" }], generation_config: { thinking_level: "low" } } });
  const out = hooks.before_model_request(req("turn"), { agentId: "main", runId: "r2", modelProviderId: "google" });
  assert.equal(out.payload.generation_config.thinking_level, "high");
  assert.equal(out.payload.input[0].text, "KH-A");
  assert.equal(hooks.before_model_request(req("compaction"), { agentId: "main", runId: "r2", modelProviderId: "google" }).payload.generation_config.thinking_level, "low");
  assert.match(commands.nhanh.handler({ args: "", sessionKey: "s" }).text, /Câu tiếp theo chạy tầng nhanh/);
  assert.equal((await hooks.before_model_resolve({ prompt: "giá HPG" }, { agentId: "main", sessionKey: "s" })).modelOverride, "gemini-3.5-flash-lite");
  commands.nhanh.handler({ args: "", sessionKey: "s" });
  commands.tudong.handler({ sessionKey: "s" });
  await hooks.before_model_resolve({ prompt: "giá HPG" }, { agentId: "main", sessionKey: "s" });
  assert.equal(calls.length, 1); // sau /tudong: lại gọi phân loại
});

test("agent noibo: yêu cầu tới provider khác cục bộ bị chặn (không gửi)", () => {
  const { hooks } = setup();
  const ev = { provider: "google", requestKind: "compaction", payload: { contents: [] } };
  assert.throws(() => hooks.before_model_request(ev, { agentId: LOCAL_AGENT, modelProviderId: "google" }), /chỉ được dùng model cục bộ/);
  assert.ok(hooks.before_model_request({ ...ev, provider: "lmstudio" }, { agentId: LOCAL_AGENT, modelProviderId: "lmstudio" }));
});

test("cron: chặn gọi Gemini từ agent main, cho phép cục bộ", () => {
  const { hooks } = setup();
  const ev = { provider: "google-api", requestKind: "turn", payload: { contents: [] } };
  assert.throws(
    () => hooks.before_model_request(ev, { agentId: "main", trigger: "cron", modelProviderId: "google-api" }),
    /cron không được gọi Gemini/,
  );
  assert.throws(
    () => hooks.before_model_request(ev, { agentId: "main", sessionKey: "agent:main:cron:job1", modelProviderId: "google" }),
    /cron không được gọi Gemini/,
  );
  assert.ok(
    hooks.before_model_request(
      { ...ev, provider: "lmstudio" },
      { agentId: LOCAL_AGENT, trigger: "cron", sessionKey: "agent:noibo:cron:job1", modelProviderId: "lmstudio" },
    ),
  );
});

test("/noibo: chạy phiên riêng, trả câu trả lời cuối; 'moi' xoá phiên; thiếu câu hỏi → hướng dẫn", async () => {
  const calls = [];
  const runtime = {
    subagent: {
      run: async (a) => (calls.push(["run", a]), { runId: "n1" }),
      waitForRun: async (a) => (calls.push(["wait", a]), { status: "ok" }),
      getSessionMessages: async () => ({
        messages: [
          { role: "user", content: "q" },
          { role: "assistant", content: [{ type: "text", text: "Trả lời " }, { type: "text", text: "cục bộ" }] },
        ],
      }),
      deleteSession: async (a) => calls.push(["delete", a]),
    },
  };
  const { commands } = setup({ runtime });
  assert.match((await commands.noibo.handler({ args: "" })).text, /Gõ kèm câu hỏi/);
  assert.deepEqual(await commands.noibo.handler({ args: "số dư thẻ?" }), { text: "🔒 Trả lời cục bộ" });
  assert.deepEqual(calls[0], ["run", { sessionKey: LOCAL_SESSION, message: "số dư thẻ?", deliver: false }]);
  assert.match(LOCAL_SESSION, /^agent:noibo:/);
  assert.equal((await commands.noibo.handler({ args: "mới" })).text, "🔒 Đã xoá phiên nội bộ.");
  assert.deepEqual(calls.at(-1), ["delete", { sessionKey: LOCAL_SESSION }]);
  runtime.subagent.waitForRun = async () => ({ status: "timeout" });
  assert.match((await commands.noibo.handler({ args: "x" })).text, /chưa xong \(timeout\)/);
});

test("messageText: chuỗi hoặc mảng khối", () => {
  assert.equal(messageText({ content: "a" }), "a");
  assert.equal(messageText({ content: [{ type: "text", text: "a" }, { type: "tool_use" }, "b"] }), "ab");
  assert.equal(messageText({}), "");
});
