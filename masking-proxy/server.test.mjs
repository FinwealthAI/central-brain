// node --test (trong masking-proxy). Dữ liệu GIẢ hoàn toàn. Máy chủ AI giả nghe 127.0.0.1 ghi lại đúng byte nhận được
// → chứng minh payload rời trạm đã che (kể cả tác vụ phụ: đặt tên phiên), và model trên máy nhận nguyên văn.
import assert from "node:assert/strict";
import { once } from "node:events";
import http from "node:http";
import { test } from "node:test";
import { Aliaser, HostMask, TableFile, parseTable } from "../plugins/alias-guard/aliasing.mjs";
import { createProxy, parseUpstreams } from "./server.mjs";

const ALIASER = new Aliaser(parseTable({
  entries: [
    { alias: "KH-A", names: ["Trần Thị Mẫu", "chị Mẫu"], phones: ["0909 000 111"], emails: ["mau@vidu.vn"] },
    { alias: "Sếp-D", names: ["Dũng Giả"] },
  ],
}));
const TABLE = { get: () => ALIASER };
const BROKEN = { get: () => { throw new Error("bảng lỗi"); } };
const FAKE_KEY = "AIzaFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE00";
const REAL = ["Trần Thị Mẫu", "Mẫu", "0909000111", "mau@vidu.vn", "Dũng Giả", "4111111111111111", "12/03/1990", "nguoidung", "may-nha"];

async function fakeUpstream(respond) {
  const seen = [];
  const server = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const rec = { method: req.method, url: req.url, headers: req.headers, body: Buffer.concat(chunks).toString("utf8") };
    seen.push(rec);
    respond(rec, res);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return { server, seen, url: `http://127.0.0.1:${server.address().port}` };
}

async function startProxy(opts) {
  const logs = [];
  const proxy = createProxy({ host: new HostMask({ user: "nguoidung", host: "may-nha", home: "/home/nguoidung" }),
    log: (r) => logs.push(r), ...opts });
  proxy.listen(0, "127.0.0.1");
  await once(proxy, "listening");
  return { proxy, logs, base: `http://127.0.0.1:${proxy.address().port}` };
}

const close = (...servers) => Promise.all(servers.map((s) => new Promise((r) => { s.close(r); s.closeAllConnections(); })));
const geminiJson = (text) => JSON.stringify({ candidates: [{ index: 0, content: { role: "model", parts: [{ text }] }, finishReason: "STOP" }] });

// yêu cầu kiểu tác vụ phụ của OpenClaw (utility-completion): đặt tên phiên từ tin đầu tiên
const TITLE_REQUEST = {
  systemInstruction: { parts: [{ text: "Đặt tiêu đề ngắn cho cuộc trò chuyện. Máy: may-nha, thư mục /home/nguoidung/ws" }] },
  contents: [{
    role: "user",
    parts: [{ text: "Nhắc chị Mẫu (Trần Thị Mẫu, 0909 000 111, mau@vidu.vn) chuyển hồ sơ cho Dũng Giả; "
      + "thẻ 4111 1111 1111 1111, ngày sinh 12/03/1990" }],
  }],
  generationConfig: { maxOutputTokens: 32 },
};

test("tác vụ phụ (đặt tên phiên) gửi Gemini: payload rời trạm đã che hết, trả lời đổi lại tên", async () => {
  const up = await fakeUpstream((_r, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(geminiJson("Nhắc KH-A chuyển hồ sơ cho Sếp-D"));
  });
  const { proxy, logs, base } = await startProxy({ table: TABLE, geminiUpstream: up.url });
  const r = await fetch(`${base}/gemini/v1beta/models/gemini-3.8-flash:generateContent`, {
    method: "POST",
    headers: { "content-type": "application/json", "x-goog-api-key": FAKE_KEY, cookie: "phien=bimat" },
    body: JSON.stringify(TITLE_REQUEST),
  });
  const out = await r.json();
  await close(proxy, up.server);

  assert.equal(up.seen.length, 1);
  const sent = up.seen[0];
  assert.equal(sent.url, "/v1beta/models/gemini-3.8-flash:generateContent");
  for (const real of REAL) assert.ok(!sent.body.includes(real), `lọt "${real}" lên Gemini: ${sent.body}`);
  for (const mark of ["KH-A", "[SĐT KH-A]", "[EMAIL KH-A]", "Sếp-D", "[SỐ THẺ]", "[NGÀY SINH]", "/home/owner", "host"]) {
    assert.ok(sent.body.includes(mark), `thiếu "${mark}": ${sent.body}`);
  }
  assert.equal(JSON.parse(sent.body).generationConfig.maxOutputTokens, 32);
  assert.equal(sent.headers["x-goog-api-key"], FAKE_KEY);
  assert.equal(sent.headers.cookie, undefined);
  assert.equal(out.candidates[0].content.parts[0].text, "Nhắc Trần Thị Mẫu chuyển hồ sơ cho Dũng Giả");

  assert.equal(logs.length, 1);
  assert.equal(logs[0].path, "cloud-masked");
  assert.equal(logs[0].route, "gemini");
  assert.equal(logs[0].model, "gemini-3.8-flash");
  assert.ok(logs[0].changed >= 2);
  const logText = JSON.stringify(logs);
  for (const s of [...REAL, "KH-A", FAKE_KEY]) assert.ok(!logText.includes(s), `nhật ký có nội dung: ${s}`);
});

test("luồng SSE: bí danh bị cắt giữa hai sự kiện vẫn đổi đúng; tham số gọi tool giữ bí danh", async () => {
  const events = [
    { candidates: [{ index: 0, content: { role: "model", parts: [{ text: "Đã nhắc K" }] } }] },
    { candidates: [{ index: 0, content: { role: "model", parts: [{ text: "H-A, và Sế" }] } }] },
    { candidates: [{ index: 0, content: { role: "model", parts: [{ functionCall: { name: "send", args: { to: "KH-A" } } }] } }] },
    { candidates: [{ index: 0, content: { role: "model", parts: [{ text: "p-D sẽ xem" }] }, finishReason: "STOP" }],
      usageMetadata: { totalTokenCount: 9 } },
  ];
  const up = await fakeUpstream((_r, res) => {
    res.writeHead(200, { "content-type": "text/event-stream" });
    const raw = events.map((e) => `data: ${JSON.stringify(e)}\r\n\r\n`).join("");
    // cắt luồng ở chỗ bất kỳ (giữa sự kiện) để thử ghép
    let i = 0;
    const step = () => {
      if (i >= raw.length) return res.end();
      res.write(raw.slice(i, i + 7));
      i += 7;
      setImmediate(step);
    };
    step();
  });
  const { proxy, base } = await startProxy({ table: TABLE, geminiUpstream: up.url });
  const r = await fetch(`${base}/gemini/v1beta/models/gemini-4-hydrogen:streamGenerateContent?alt=sse`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(TITLE_REQUEST),
  });
  const text = await r.text();
  await close(proxy, up.server);
  assert.equal(up.seen[0].url, "/v1beta/models/gemini-4-hydrogen:streamGenerateContent?alt=sse");
  const got = text.split(/\r\n\r\n/).filter(Boolean).map((e) => JSON.parse(e.replace(/^data: /, "")));
  const said = got.flatMap((e) => e.candidates?.[0]?.content?.parts ?? []).filter((p) => typeof p.text === "string")
    .map((p) => p.text).join("");
  assert.equal(said, "Đã nhắc Trần Thị Mẫu, và Dũng Giả sẽ xem");
  const call = got.flatMap((e) => e.candidates?.[0]?.content?.parts ?? []).find((p) => p.functionCall);
  assert.deepEqual(call.functionCall.args, { to: "KH-A" });
  assert.equal(got.at(-1).usageMetadata.totalTokenCount, 9);
});

test("model trên máy (127.0.0.1): chuyển NGUYÊN VĂN, không che", async () => {
  const up = await fakeUpstream((_r, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ choices: [{ message: { role: "assistant", content: "Chào chị Mẫu" } }] }));
  });
  const { proxy, logs, base } = await startProxy({ table: TABLE, upstreams: parseUpstreams(`lmstudio=${up.url}`) });
  const body = JSON.stringify({ model: "qwen", messages: [{ role: "user", content: "Trần Thị Mẫu, 0909 000 111" }] });
  const r = await fetch(`${base}/local/lmstudio/v1/chat/completions`, {
    method: "POST", headers: { "content-type": "application/json" }, body,
  });
  const out = await r.json();
  await close(proxy, up.server);
  assert.equal(up.seen[0].url, "/v1/chat/completions");
  assert.equal(up.seen[0].body, body);
  assert.equal(out.choices[0].message.content, "Chào chị Mẫu");
  assert.equal(logs[0].path, "local-pass");
  assert.equal(logs[0].route, "local/lmstudio");
});

test("model trên máy chạy được cả khi bảng bí danh lỗi (không cần che)", async () => {
  const up = await fakeUpstream((_r, res) => res.end("{}"));
  const { proxy, base } = await startProxy({ table: BROKEN, upstreams: parseUpstreams(`lmstudio=${up.url}`) });
  const r = await fetch(`${base}/local/lmstudio/v1/models`);
  await close(proxy, up.server);
  assert.equal(r.status, 200);
});

test("tên 'local' nhưng IP là Tailscale/ngoài nhà: che như đám mây", async () => {
  const up = await fakeUpstream((_r, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end("{}");
  });
  const port = new URL(up.url).port;
  const lookup = async () => [{ address: "100.101.102.103", family: 4 }]; // VPS trong tailnet
  const forwardLookup = (_h, opts, cb) => {
    const done = typeof opts === "function" ? opts : cb;
    if (opts?.all) done(null, [{ address: "127.0.0.1", family: 4 }]);
    else done(null, "127.0.0.1", 4);
  };
  const { proxy, logs, base } = await startProxy({
    table: TABLE, upstreams: parseUpstreams(`lmstudio=http://vps-gia.tailnet.test:${port}`), lookup, forwardLookup,
  });
  await fetch(`${base}/local/lmstudio/v1/chat/completions`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ messages: [{ role: "user", content: "Trần Thị Mẫu" }] }),
  });
  await close(proxy, up.server);
  assert.equal(logs[0].path, "local-not-local-masked");
  assert.ok(!up.seen[0].body.includes("Trần Thị Mẫu"));
  assert.ok(up.seen[0].body.includes("KH-A"));
});

test("chặn khi không chắc (fail closed): bảng lỗi, bảng thiếu file, thân không phải JSON, tuyến lạ", async () => {
  const up = await fakeUpstream((_r, res) => res.end("{}"));
  const cases = [
    [BROKEN, "/gemini/v1beta/models/x:generateContent", "application/json", "{}", 503],
    [new TableFile("/khong/co/file.yaml"), "/gemini/v1beta/models/x:generateContent", "application/json", "{}", 503],
    [TABLE, "/gemini/v1beta/models/x:generateContent", "text/plain", "Trần Thị Mẫu", 415],
    [TABLE, "/gemini/v1beta/models/x:generateContent", "application/json", "{hỏng", 400],
    [TABLE, "/openai/v1/chat", "application/json", "{}", 404],
    [TABLE, "/local/khong-khai/v1/chat", "application/json", "{}", 404],
    [TABLE, "/local/lmstudio/../../gemini/x", "application/json", "{}", 400],
    [TABLE, "/local/lmstudio/%2e%2e/x", "application/json", "{}", 400],
  ];
  for (const [table, path, type, body, status] of cases) {
    const { proxy, logs, base } = await startProxy({ table, geminiUpstream: up.url, upstreams: parseUpstreams(`lmstudio=${up.url}`) });
    const r = await new Promise((resolve, reject) => {
      // path thô (không qua URL, để giữ nguyên "..")
      const { hostname, port } = new URL(base);
      const req = http.request({ hostname, port, path, method: "POST", headers: { "content-type": type } }, resolve);
      req.on("error", reject);
      req.end(body);
    });
    r.resume();
    await once(r, "end");
    await close(proxy);
    assert.equal(r.statusCode, status, path);
    assert.match(logs[0].path, /^blocked:/, path);
  }
  await close(up.server);
  assert.equal(up.seen.length, 0, "không yêu cầu nào được gửi lên");
});

test("IMAGE_MODE=local: trạm gỡ ảnh khỏi yêu cầu gửi Gemini", async () => {
  const up = await fakeUpstream((_r, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(geminiJson("ok"));
  });
  const { proxy, logs, base } = await startProxy({ table: TABLE, geminiUpstream: up.url, images: "local" });
  await fetch(`${base}/gemini/v1beta/models/x:generateContent`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ contents: [{ role: "user", parts: [{ text: "xem ảnh" }, { inlineData: { mimeType: "image/png", data: "QUJD" } }] }] }),
  });
  await close(proxy, up.server);
  assert.ok(!up.seen[0].body.includes("QUJD"));
  assert.equal(logs[0].removedImages, 1);
});

test("parseUpstreams: từ chối tên lạ, tài khoản trong URL", () => {
  assert.equal(parseUpstreams("lmstudio=http://127.0.0.1:1234,ollama=http://127.0.0.1:11434").size, 2);
  assert.throws(() => parseUpstreams("LM Studio=http://127.0.0.1:1234"));
  assert.throws(() => parseUpstreams("lmstudio=http://u:p@127.0.0.1:1234"));
  assert.throws(() => parseUpstreams("lmstudio=file:///etc/passwd"));
});
