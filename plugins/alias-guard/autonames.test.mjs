import assert from "node:assert/strict";
import { test } from "node:test";
import { AutoNames } from "./autonames.mjs";

function fakeFetch(names, calls = []) {
  return async (url, init) => {
    calls.push({ url, init, body: JSON.parse(init.body) });
    return { ok: true, json: async () => ({ names: Object.fromEntries(calls.at(-1).body.aliases.filter((a) => names[a]).map((a) => [a, names[a]])) }) };
  };
}

test("thay mã tự sinh bằng tên, chỉ hỏi đúng các mã có trong tin, có cache", async () => {
  const calls = [];
  const an = new AutoNames({ url: "http://x/internal/alias-names", token: "t".repeat(32), fetchImpl: fakeFetch({ "NG-KH5PR": "Hải Hà" }, calls) });
  const text = "Mua sữa (từ NG-KH5PR), NG-KH5PR và NG-ZZZZZ; không đụng XNG-KH5PR, NG-KH5PRX, KH-01";
  assert.equal(await an.replace(text), "Mua sữa (từ Hải Hà), Hải Hà và NG-ZZZZZ; không đụng XNG-KH5PR, NG-KH5PRX, KH-01");
  assert.deepEqual(calls[0].body.aliases.sort(), ["NG-KH5PR", "NG-ZZZZZ"]);
  assert.equal(calls[0].init.headers.Authorization, `Bearer ${"t".repeat(32)}`);
  await an.replace("lại NG-KH5PR, NG-ZZZZZ");
  assert.equal(calls.length, 1); // cả mã có tên lẫn mã không có đều được nhớ
});

test("chưa cấu hình / không có mã → không gọi mạng; lỗi HTTP → ném (hook giữ nguyên mã)", async () => {
  const calls = [];
  assert.equal(await new AutoNames({ url: "http://x", token: "", fetchImpl: fakeFetch({}, calls) }).replace("NG-KH5PR"), "NG-KH5PR");
  assert.equal(await new AutoNames({ url: "http://x", token: "t", fetchImpl: fakeFetch({}, calls) }).replace("không có mã"), "không có mã");
  assert.equal(calls.length, 0);
  const bad = new AutoNames({ url: "http://x", token: "t", fetchImpl: async () => ({ ok: false, status: 401 }) });
  await assert.rejects(bad.replace("NG-KH5PR"), /401/);
});
