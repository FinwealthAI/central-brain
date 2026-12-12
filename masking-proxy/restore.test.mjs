import assert from "node:assert/strict";
import { test } from "node:test";
import { Aliaser, parseTable } from "../plugins/alias-guard/aliasing.mjs";
import { SseRestorer, TextRestorer, maxAliasLength } from "./restore.mjs";

const A = new Aliaser(parseTable({ entries: [
  { alias: "KH-A", names: ["Trần Thị Mẫu"] }, { alias: "Sếp-D", names: ["Dũng Giả"] }, { alias: "Nhóm Vip-01", names: ["Hội Bạn"] },
] }));
const toNames = (s) => A.toNames(s);

test("đổi bí danh theo luồng: mọi cách cắt cho cùng kết quả với đổi một lần", () => {
  const text = "KH-A gặp Sếp-D, rồi Nhóm Vip-01 (KH-AB không đổi) và KH-A.";
  const want = toNames(text);
  for (let size = 1; size <= 9; size += 1) {
    const r = new TextRestorer(toNames, maxAliasLength(A));
    let out = "";
    for (let i = 0; i < text.length; i += size) out += r.push(text.slice(i, i + size));
    out += r.flush();
    assert.equal(out, want, `cắt mỗi ${size} ký tự`);
  }
});

test("SSE: luồng đóng khi còn đuôi chưa nhả → thêm sự kiện cuối", () => {
  const s = new SseRestorer(toNames, maxAliasLength(A));
  let out = s.feed(`data: ${JSON.stringify({ candidates: [{ content: { parts: [{ text: "gặp KH-A" }] } }] })}\r\n\r\n`);
  out += s.end();
  const text = out.split("\r\n\r\n").filter(Boolean).map((e) => JSON.parse(e.slice(6)))
    .flatMap((e) => e.candidates[0].content.parts.map((p) => p.text)).join("");
  assert.equal(text, "gặp Trần Thị Mẫu");
});

test("SSE: sự kiện không phải JSON / không có data đi nguyên", () => {
  const s = new SseRestorer(toNames, 4);
  assert.equal(s.feed(": ping\r\n\r\n"), ": ping\r\n\r\n");
  assert.equal(s.feed("data: [DONE]\n\n"), "data: [DONE]\r\n\r\n");
});
