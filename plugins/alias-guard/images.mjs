// Ảnh trong chat (ảnh phiếu khám, sao kê, sổ lệnh…): IMAGE_MODE quyết định ảnh có được gửi lên model đám mây không.
// Tên biến chung với home-health (đọc phiếu khám).
//   local → ảnh chỉ đi tới model ảnh chạy trên máy (IMAGE_LOCAL_MODEL). Model đó không chạy được thì lượt vẫn đi Gemini
//           nhưng ẢNH BỊ GỠ, thay bằng ghi chú bảo model báo chủ là chưa đọc được ảnh và biến cần đổi (không im lặng).
//   cloud → ảnh gửi nguyên bản lên model đám mây (Gemini, key trả phí: Google không dùng để huấn luyện).
//   auto  → model ảnh trên máy nếu đang chạy, không thì gửi lên đám mây; ghi log đã dùng đường nào.
// Chữ đi kèm ảnh vẫn qua đủ lớp che; NỘI DUNG ẢNH thì không che được (họ tên, số thẻ in trong ảnh đi nguyên).
// Lớp chắc chắn là before_model_request (biết rõ khuôn payload Gemini/OpenAI/Anthropic); before_model_resolve chỉ chọn
// model, dò ảnh theo nhiều khuôn vì tài liệu OpenClaw không ghi tên trường "attachment metadata".

export const IMAGE_MODES = ["local", "cloud", "auto"];
// Nhánh cá nhân hoá: bỏ trống = cloud, đúng cách đang chạy (Gemini đọc ảnh; model LM Studio hiện có chỉ đọc chữ).
export const IMAGE_MODE_DEFAULT = "cloud";

export function imageMode(env = process.env, log = console) {
  const raw = String(env.IMAGE_MODE || "").trim().toLowerCase();
  if (!raw) return IMAGE_MODE_DEFAULT;
  if (IMAGE_MODES.includes(raw)) return raw;
  log.warn?.(`alias-guard: IMAGE_MODE=${raw} không hợp lệ (local | cloud | auto), dùng local`);
  return "local";
}

// "lmstudio/<id model>" — model ĐỌC ĐƯỢC ẢNH, phải khai trong config/openclaw.json (input ["text","image"]).
export function imageLocalModel(env = process.env) {
  return String(env.IMAGE_LOCAL_MODEL || "").trim();
}

export const IMAGE_NOTE_LOCAL =
  "[Ảnh đã gỡ: IMAGE_MODE=local nên ảnh không gửi lên AI đám mây, và model đọc ảnh trên máy không chạy được. " +
  "Hãy báo chủ là chưa đọc được ảnh này. Muốn đọc: bật model ảnh trên máy (IMAGE_LOCAL_MODEL, LM Studio), " +
  "hoặc đặt IMAGE_MODE=cloud hay IMAGE_MODE=auto trong .env của central-brain để gửi ảnh lên Gemini.]";
export const IMAGE_NOTE_AUTO =
  "[Ảnh đã gỡ khỏi yêu cầu gửi AI đám mây: IMAGE_MODE=auto và model đọc ảnh trên máy đang chạy, nhưng lượt này không " +
  "tới được model đó. Hãy báo chủ là chưa đọc được ảnh và nhờ gửi lại.]";
export const IMAGE_NOTE_OLD = "[Ảnh ở lượt trước đã gỡ khỏi yêu cầu gửi AI đám mây (IMAGE_MODE).]";

const IMAGE_MIME = /^image\//i;
const DATA_IMAGE = /^data:image\//i;

function isImageObject(v) {
  if (!v || typeof v !== "object" || Array.isArray(v)) return false;
  const mime = v.mimeType ?? v.mime_type ?? v.mediaType ?? v.media_type ?? v.contentType ?? v.mime ?? "";
  if (typeof mime === "string" && IMAGE_MIME.test(mime)) return true;
  if (v.type === "image" || v.kind === "image" || v.type === "image_url" || v.type === "input_image") return true;
  return false;
}

// Lượt hiện tại có ảnh không (event của before_model_resolve, khuôn chưa chắc: dò rộng).
export function eventHasImage(value, depth = 0) {
  if (depth > 8 || value == null) return false;
  if (typeof value === "string") return DATA_IMAGE.test(value);
  if (Array.isArray(value)) return value.some((v) => eventHasImage(v, depth + 1));
  if (typeof value !== "object") return false;
  if (isImageObject(value)) return true;
  if (Array.isArray(value.images) && value.images.length) return true;
  return Object.values(value).some((v) => eventHasImage(v, depth + 1));
}

// Một phần nội dung trong payload gửi model là ảnh không — trả kiểu để thay bằng phần chữ cùng khuôn.
function imagePart(p) {
  if (!p || typeof p !== "object" || Array.isArray(p)) return null;
  const inline = p.inlineData ?? p.inline_data;
  if (inline && IMAGE_MIME.test(String(inline.mimeType ?? inline.mime_type ?? ""))) return "gemini";
  const file = p.fileData ?? p.file_data;
  if (file && IMAGE_MIME.test(String(file.mimeType ?? file.mime_type ?? ""))) return "gemini";
  if (p.type === "image_url" || p.type === "input_image") return "openai";
  if (p.type === "image" && p.source) return "anthropic";
  return null;
}

function textPart(kind, text) {
  return kind === "gemini" ? { text } : { type: "text", text };
}

// Danh sách tin nhắn của payload (Gemini: contents[].parts; OpenAI/Anthropic: messages[].content).
function messageList(payload) {
  if (Array.isArray(payload?.contents)) return { key: "contents", parts: "parts" };
  if (Array.isArray(payload?.messages)) return { key: "messages", parts: "content" };
  return null;
}

export function countImages(payload) {
  const m = messageList(payload);
  if (!m) return 0;
  let n = 0;
  for (const msg of payload[m.key]) for (const p of Array.isArray(msg?.[m.parts]) ? msg[m.parts] : []) if (imagePart(p)) n += 1;
  return n;
}

// Gỡ ảnh khỏi payload gửi đám mây. keepLatest: giữ ảnh ở tin người dùng cuối cùng (auto khi model trên máy không chạy).
// Trả { payload, removed }. Không đổi payload khi không có ảnh.
export function stripImages(payload, { keepLatest = false, note = IMAGE_NOTE_LOCAL } = {}) {
  const m = messageList(payload);
  if (!m) return { payload, removed: 0 };
  const list = payload[m.key];
  let lastUser = -1;
  list.forEach((msg, i) => {
    if (msg?.role === "user" && Array.isArray(msg?.[m.parts]) && msg[m.parts].some((p) => !p?.functionResponse && !p?.function_response && p?.type !== "tool_result")) {
      lastUser = i;
    }
  });
  let removed = 0;
  const out = list.map((msg, i) => {
    const parts = msg?.[m.parts];
    if (!Array.isArray(parts) || !parts.some(imagePart)) return msg;
    if (keepLatest && i === lastUser) return msg;
    const text = i === lastUser ? note : IMAGE_NOTE_OLD;
    return {
      ...msg,
      [m.parts]: parts.map((p) => {
        const kind = imagePart(p);
        if (!kind) return p;
        removed += 1;
        return textPart(kind, text);
      }),
    };
  });
  return removed ? { payload: { ...payload, [m.key]: out }, removed } : { payload, removed: 0 };
}

// Model ảnh trên máy có đang chạy và có đúng model đó không (LM Studio /v1/models). Nhớ kết quả 30 giây.
export class LocalImageProbe {
  constructor({ model = "", baseUrl = "", fetchImpl = globalThis.fetch, ttlMs = 30_000, timeoutMs = 1500 } = {}) {
    this.model = model;
    this.baseUrl = (baseUrl || "http://127.0.0.1:1234/v1").replace(/\/+$/, "");
    this.fetch = fetchImpl;
    this.ttl = ttlMs;
    this.timeout = timeoutMs;
    this.at = -Infinity;
    this.ok = false;
  }

  async check(now = Date.now()) {
    if (!this.model) return false;
    if (now - this.at < this.ttl) return this.ok;
    const id = this.model.slice(this.model.indexOf("/") + 1);
    try {
      const res = await this.fetch(`${this.baseUrl}/models`, { signal: AbortSignal.timeout(this.timeout) });
      const body = res.ok ? await res.json() : {};
      this.ok = Array.isArray(body?.data) && body.data.some((x) => x?.id === id);
    } catch {
      this.ok = false;
    }
    this.at = now;
    return this.ok;
  }

  // Lần kiểm tra gần nhất (đồng bộ, cho before_model_request): chưa kiểm tra lần nào = không chạy.
  last() {
    return Boolean(this.model) && this.ok;
  }
}
