import assert from "node:assert/strict";
import test from "node:test";
import { FILE_NOTE, cloudSafe, isLocalProvider, localRoute, promptHasFile } from "./attachments.mjs";

const BLOCK = `<file name="up.11.12.2026.csv" mime="text/csv">
<<<EXTERNAL_UNTRUSTED_CONTENT id="x">>>
CLIENT,SYMBOL,QTY
011C000001-01,FPT,1000
<<<END_EXTERNAL_UNTRUSTED_CONTENT id="x">>>
</file>`;

test("nhận ra lượt có file tài liệu, ở chuỗi hay trong mảng/đối tượng", () => {
  assert.equal(promptHasFile(`chạy báo cáo Ms Phương\n\n${BLOCK}`), true);
  assert.equal(promptHasFile([{ type: "text", text: BLOCK }]), true);
  assert.equal(promptHasFile("không có file, chỉ nói <file> chơi"), false);
  assert.equal(promptHasFile(undefined), false);
});

test("định tuyến về model nội bộ, không dự phòng", () => {
  assert.deepEqual(localRoute("lmstudio/qwen/qwen4-35b-a3b"), {
    providerOverride: "lmstudio",
    modelOverride: "qwen/qwen4-35b-a3b",
    fallbacksOverride: [],
  });
  assert.equal(isLocalProvider("lmstudio"), true);
  assert.equal(isLocalProvider("google-api"), false);
});

test("gửi cloud: ẩn nội dung file, giữ tên, che số TK", () => {
  const out = cloudSafe(`chạy đi\n${BLOCK}\nTK 011C000002 hỏi`);
  assert.ok(out.includes('<file name="up.11.12.2026.csv" mime="text/csv">'));
  assert.ok(out.includes(FILE_NOTE));
  assert.ok(!out.includes("FPT,1000"));
  assert.ok(!/\d{3}C\d{6}/.test(out));
  assert.ok(out.includes("TK [SỐ_TK] hỏi"));
  assert.equal(cloudSafe("TK#AB12CD và 0912345678"), "TK#AB12CD và 0912345678");
});
