// node --test: IMAGE_MODE — ảnh có được gửi lên model đám mây không. Dữ liệu giả.
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  IMAGE_NOTE_LOCAL, IMAGE_NOTE_OLD, LocalImageProbe, countImages, eventHasImage, imageMode, stripImages,
} from "./images.mjs";

process.env.OPENCLAW_ENTRY ||= new URL("../../vendor/openclaw/openclaw.mjs", import.meta.url).pathname;

const IMG = { inlineData: { mimeType: "image/jpeg", data: "QkFTRTY0X0dJQQ==" } };
const gemini = () => ({
  contents: [
    { role: "user", parts: [{ text: "ảnh cũ" }, IMG] },
    { role: "model", parts: [{ text: "đã xem" }] },
    { role: "user", parts: [{ text: "đọc phiếu này" }, IMG] },
  ],
});

test("imageMode: bỏ trống = local (bản chia sẻ), giá trị lạ = local", () => {
  assert.equal(imageMode({}), "local");
  assert.equal(imageMode({ IMAGE_MODE: " AUTO " }), "auto");
  assert.equal(imageMode({ IMAGE_MODE: "dammay" }, { warn() {} }), "local");
});

test("dò ảnh trong event của before_model_resolve theo nhiều khuôn", () => {
  assert.equal(eventHasImage({ prompt: "chào", attachments: [{ kind: "image", mimeType: "image/png" }] }), true);
  assert.equal(eventHasImage({ prompt: "x", images: [{ data: "…" }] }), true);
  assert.equal(eventHasImage({ prompt: [{ type: "image_url", image_url: { url: "data:image/png;base64,AA" } }] }), true);
  assert.equal(eventHasImage({ prompt: "chỉ chữ", images: [] }), false);
  assert.equal(eventHasImage({ prompt: "file", attachments: [{ mimeType: "text/csv" }] }), false);
});

test("local: gỡ mọi ảnh khỏi payload Gemini, lượt này kèm lời báo chủ và biến cần đổi", () => {
  const { payload, removed } = stripImages(gemini());
  assert.equal(removed, 2);
  assert.equal(countImages(payload), 0);
  assert.deepEqual(payload.contents[0].parts[1], { text: IMAGE_NOTE_OLD });
  assert.deepEqual(payload.contents[2].parts[1], { text: IMAGE_NOTE_LOCAL });
  assert.match(IMAGE_NOTE_LOCAL, /IMAGE_MODE=cloud/);
  assert.equal(payload.contents[2].parts[0].text, "đọc phiếu này");
});

test("auto khi model trên máy không chạy: giữ ảnh lượt này, gỡ ảnh cũ", () => {
  const { payload, removed } = stripImages(gemini(), { keepLatest: true });
  assert.equal(removed, 1);
  assert.deepEqual(payload.contents[2].parts[1], IMG);
});

test("khuôn OpenAI và Anthropic", () => {
  const oa = { messages: [{ role: "user", content: [{ type: "image_url", image_url: { url: "data:image/png;base64,AA" } }] }] };
  assert.deepEqual(stripImages(oa).payload.messages[0].content[0], { type: "text", text: IMAGE_NOTE_LOCAL });
  const an = { messages: [{ role: "user", content: [{ type: "image", source: { type: "base64", media_type: "image/png", data: "AA" } }] }] };
  assert.equal(countImages(stripImages(an).payload), 0);
  const plain = { contents: [{ role: "user", parts: [{ text: "không ảnh" }] }] };
  assert.equal(stripImages(plain).payload, plain);
});

test("dò model ảnh trên máy: đúng id mới tính là chạy, lỗi mạng = không chạy, nhớ 30 giây", async () => {
  let calls = 0;
  const ok = async () => ({ ok: true, json: async () => ({ data: [{ id: "qwen/qwen3-vl-8b" }] }) });
  const p = new LocalImageProbe({ model: "lmstudio/qwen/qwen3-vl-8b", fetchImpl: async (...a) => (calls++, ok(...a)) });
  assert.equal(p.last(), false);
  assert.equal(await p.check(1000), true);
  assert.equal(await p.check(2000), true);
  assert.equal(calls, 1);
  const other = new LocalImageProbe({ model: "lmstudio/khac", fetchImpl: ok });
  assert.equal(await other.check(), false);
  const down = new LocalImageProbe({ model: "lmstudio/x", fetchImpl: async () => { throw new Error("ECONNREFUSED"); } });
  assert.equal(await down.check(), false);
  assert.equal(await new LocalImageProbe({}).check(), false);
});

function fakeApi() {
  const hooks = {};
  return { hooks, api: { on: (name, fn) => (hooks[name] = fn), logger: { warn() {}, info() {} } } };
}

async function plugin(env) {
  const dir = mkdtempSync(join(tmpdir(), "ag-img-"));
  const file = join(dir, "aliases.yaml");
  writeFileSync(file, JSON.stringify({ entries: [{ alias: "KH-A", names: ["Anh Hùng"] }] }));
  for (const k of ["IMAGE_MODE", "IMAGE_LOCAL_MODEL", "CENTRAL_BRAIN_PAYLOAD_AUDIT"]) delete process.env[k];
  Object.assign(process.env, { CENTRAL_BRAIN_ALIASES: file, ...env });
  const { default: p } = await import(`./index.mjs?${Math.random()}`);
  const { hooks, api } = fakeApi();
  p.register(api);
  return hooks;
}

test("plugin: IMAGE_MODE bỏ trống (bản chia sẻ) = local → ảnh không lên Gemini", async () => {
  const hooks = await plugin({});
  const r = hooks.before_model_request({ payload: gemini() }, { modelProviderId: "google-api" });
  assert.equal(countImages(r.payload), 0);
});

test("plugin: IMAGE_MODE=cloud gửi ảnh lên Gemini, chữ đi kèm vẫn được che", async () => {
  const hooks = await plugin({ IMAGE_MODE: "cloud" });
  const r = hooks.before_model_request({ payload: { contents: [{ role: "user", parts: [{ text: "anh Hùng, ngày sinh 12/03/1985" }, IMG] }] } }, { modelProviderId: "google-api" });
  assert.deepEqual(r.payload.contents[0].parts[1], IMG);
  assert.equal(r.payload.contents[0].parts[0].text, "KH-A, ngày sinh [NGÀY SINH]");
  assert.equal(hooks.before_model_resolve({ prompt: "x", images: [{}] }), undefined);
});

test("plugin: IMAGE_MODE=local không có model ảnh trên máy → ảnh không lên Gemini, model được dặn báo chủ", async () => {
  const hooks = await plugin({ IMAGE_MODE: "local" });
  assert.equal(hooks.before_model_resolve({ prompt: "x", images: [{}] }), undefined);
  const r = hooks.before_model_request({ payload: gemini() }, { modelProviderId: "google-api" });
  assert.equal(countImages(r.payload), 0);
  assert.equal(r.payload.contents[2].parts[1].text, IMAGE_NOTE_LOCAL);
  const local = hooks.before_model_request({ payload: gemini() }, { modelProviderId: "lmstudio" });
  assert.equal(countImages(local.payload), 2);
});

test("plugin: IMAGE_MODE=auto, model ảnh trên máy đang chạy → lượt có ảnh chạy trên máy, không dự phòng đám mây", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ data: [{ id: "qwen/qwen3-vl-8b" }] }) });
  try {
    const hooks = await plugin({ IMAGE_MODE: "auto", IMAGE_LOCAL_MODEL: "lmstudio/qwen/qwen3-vl-8b" });
    await new Promise((r) => setTimeout(r, 20));
    assert.deepEqual(hooks.before_model_resolve({ prompt: "x", images: [{}] }), {
      providerOverride: "lmstudio", modelOverride: "qwen/qwen3-vl-8b", fallbacksOverride: [],
    });
    assert.equal(hooks.before_model_resolve({ prompt: "chỉ chữ" }), undefined);
    // lượt chữ sau đó đi Gemini: ảnh cũ không theo lên
    const r = hooks.before_model_request({ payload: gemini() }, { modelProviderId: "google-api" });
    assert.equal(countImages(r.payload), 0);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("plugin: IMAGE_MODE=auto, model ảnh trên máy không chạy → ảnh lượt này lên Gemini, ảnh cũ thì không", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error("ECONNREFUSED"); };
  try {
    const hooks = await plugin({ IMAGE_MODE: "auto", IMAGE_LOCAL_MODEL: "lmstudio/qwen/qwen3-vl-8b" });
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(hooks.before_model_resolve({ prompt: "x", images: [{}] }), undefined);
    const r = hooks.before_model_request({ payload: gemini() }, { modelProviderId: "google-api" });
    assert.equal(countImages(r.payload), 1);
    assert.deepEqual(r.payload.contents[2].parts[1], IMG);
  } finally {
    globalThis.fetch = realFetch;
  }
});
