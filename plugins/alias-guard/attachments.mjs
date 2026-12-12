// File đính kèm trong chat (CSV/XLSX khớp lệnh, sổ lệnh…) chứa số tài khoản: CHỈ LLM nội bộ được đọc nội dung.
//   - Lượt có file (prompt chứa khối <file …>…</file> OpenClaw rút từ file) → chạy bằng model nội bộ, KHÔNG dự phòng cloud.
//   - Mọi yêu cầu gửi model cloud: thay nội dung mọi khối <file> (kể cả trong lịch sử các lượt sau) bằng một dòng ghi chú,
//     giữ tên file để agent vẫn gọi được tool THP theo tên; rồi che mọi chuỗi dạng số TK (lớp chặn cuối).
// Khối <file> do OpenClaw dựng (src/media/file-context.ts): nội dung đã thoát "</file>" nên regex không bị cắt sớm.

import { maskByKey, maskSensitive } from "./sensitive.mjs";

export const LOCAL_MODEL = process.env.CENTRAL_BRAIN_FILE_MODEL || "lmstudio/qwen/qwen4-35b-a3b";
const LOCAL_PROVIDERS = new Set(["lmstudio"]);

const FILE_BLOCK = /<file\b([^>]*)>([\s\S]*?)<\/file>/g;
const FILE_OPEN = /<file\b[^>]*\bname="/;
// Số TK chứng khoán: 3 số + 1 chữ + 6 số (011C000001), có thể kèm đuôi tiểu khoản -01
const ACCOUNT = /(?<![A-Za-z0-9])\d{3}[A-Za-z]\d{6}(?:-\d+)?(?![A-Za-z0-9])/g;
export const FILE_NOTE =
  "[Nội dung file chỉ LLM nội bộ đọc, đã ẩn với model này. Dùng đúng tên file khi gọi tool THP (list_inbox_files).]";

export function isLocalProvider(provider) {
  return LOCAL_PROVIDERS.has(String(provider || "").toLowerCase());
}

function anyString(value, test, depth = 0) {
  if (depth > 8) return false;
  if (typeof value === "string") return test(value);
  if (Array.isArray(value)) return value.some((v) => anyString(v, test, depth + 1));
  if (value && typeof value === "object") return Object.values(value).some((v) => anyString(v, test, depth + 1));
  return false;
}

// Prompt của lượt hiện tại có file tài liệu đính kèm không (ảnh/âm thanh không tạo khối <file>).
export function promptHasFile(prompt) {
  return anyString(prompt, (s) => FILE_OPEN.test(s));
}

export function localRoute(model = LOCAL_MODEL) {
  const i = model.indexOf("/");
  return { providerOverride: model.slice(0, i), modelOverride: model.slice(i + 1), fallbacksOverride: [] };
}

export function redactFiles(text) {
  return text.replace(FILE_BLOCK, (_m, attrs) => `<file${attrs}>\n${FILE_NOTE}\n</file>`);
}

export function maskAccounts(text) {
  return text.replace(ACCOUNT, "[SỐ_TK]");
}

// Chuỗi gửi model cloud: bỏ nội dung file, che số TK, rồi che số thẻ / ngày sinh / mã y tế / biển số (sensitive.mjs).
// key: khoá JSON chứa chuỗi (mapPayload truyền vào) — giá trị dưới khoá ngày sinh / mã bệnh nhân bị che cả.
export function cloudSafe(text, key = "") {
  return maskByKey(key, text) ?? maskSensitive(maskAccounts(redactFiles(text)));
}
