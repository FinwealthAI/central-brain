// Chia tầng model cho mỗi lượt chat của agent main (hook before_model_resolve + before_model_request).
//   nhanh    → gemini-3.5-flash-lite (tra cứu đơn giản)
//   macdinh  → model chính trong cấu hình (gemini-4-hydrogen), mức suy luận theo thinkingDefault
//   suyluan  → model chính, mức suy luận HIGH
// Chọn tầng: lệnh /nhanh /suyluan của chủ (ưu tiên) → model phân loại gemini-decision-1 (câu hỏi ĐÃ thay bí danh)
// → lỗi/chậm/không chắc = macdinh. Chỉ hạ xuống "nhanh" hoặc nâng lên "suyluan" khi độ chắc ≥ ngưỡng.
// Gọi thẳng Decisions API (không bật decisionModel của OpenClaw: tính năng đó gửi ngữ cảnh KHÔNG qua alias-guard).

export const FAST_MODEL = "google-api/gemini-3.5-flash-lite";
export const DECISION_MODEL = "gemini-decision-1";
export const DECISION_URL = "https://generativelanguage.googleapis.com/v1beta/decisions";
export const TIERS = ["nhanh", "macdinh", "suyluan"];
const THRESHOLD = 0.7;
const TIMEOUT_MS = 1500;
const PENDING_TTL_MS = 30 * 60 * 1000;
const RUN_TTL_MS = 2 * 60 * 60 * 1000;

const QUESTION = {
  tier: {
    type: "choice",
    instructions: "Phân loại câu người dùng gửi cho trợ lý cá nhân theo mức suy luận cần để trả lời.",
    criteria: {
      nhanh: "Tra cứu đơn giản: lấy một con số, một danh sách, lịch, trạng thái, lời chào/cảm ơn; không cần phân tích.",
      macdinh: "Tóm tắt, tổng quan, soạn tin, ghi nhớ, hoặc câu hỏi chung cần gộp vài thông tin.",
      suyluan: "Cần phân tích nguyên nhân, so sánh, đánh giá, cân nhắc nên hay không, lập kế hoạch hoặc kịch bản.",
    },
  },
};

// Gọi Decisions API. Trả { tier, p } hoặc ném lỗi (mạng, HTTP, hết giờ, phản hồi lạ).
export async function classify(text, { key, fetchImpl = fetch, timeoutMs = TIMEOUT_MS } = {}) {
  if (!key) throw new Error("thiếu BRAIN_GEMINI_KEY");
  const res = await fetchImpl(DECISION_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-goog-api-key": key },
    body: JSON.stringify({ model: DECISION_MODEL, input: text, questions: QUESTION }),
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!res.ok) throw new Error(`Decisions API HTTP ${res.status}`);
  const data = await res.json();
  const probs = data?.answers?.tier?.probabilities;
  if (!probs || typeof probs !== "object") throw new Error("Decisions API: phản hồi không có probabilities");
  return pickTier(probs);
}

export function pickTier(probs, threshold = THRESHOLD) {
  const p = (k) => (typeof probs[k] === "number" ? probs[k] : 0);
  if (p("nhanh") >= threshold) return { tier: "nhanh", p: p("nhanh") };
  if (p("suyluan") >= threshold) return { tier: "suyluan", p: p("suyluan") };
  return { tier: "macdinh", p: Math.max(p("macdinh"), 1 - p("nhanh") - p("suyluan")) };
}

// Ref "provider/model" → { provider, model }
export function splitRef(ref) {
  const i = String(ref).indexOf("/");
  return i > 0 ? { provider: ref.slice(0, i), model: ref.slice(i + 1) } : null;
}

// Lựa chọn tầng chờ dùng (lệnh /nhanh /suyluan không kèm câu hỏi → áp cho câu kế tiếp) và tầng của mỗi lượt đang chạy.
export class TierState {
  constructor(now = () => Date.now()) {
    this.now = now;
    this.pending = new Map(); // sessionKey → { tier, at }
    this.runs = new Map(); // runId → { tier, at }
  }

  setPending(sessionKey, tier) {
    if (!sessionKey) return;
    if (tier) this.pending.set(sessionKey, { tier, at: this.now() });
    else this.pending.delete(sessionKey);
  }

  takePending(sessionKey) {
    const hit = sessionKey ? this.pending.get(sessionKey) : undefined;
    if (!hit) return undefined;
    this.pending.delete(sessionKey);
    return this.now() - hit.at <= PENDING_TTL_MS ? hit.tier : undefined;
  }

  setRun(runId, tier) {
    if (!runId) return;
    const t = this.now();
    for (const [k, v] of this.runs) if (t - v.at > RUN_TTL_MS) this.runs.delete(k);
    this.runs.set(runId, { tier, at: t });
  }

  run(runId) {
    return runId ? this.runs.get(runId)?.tier : undefined;
  }
}

// Ghi đè model cho tầng (before_model_resolve). macdinh/suyluan: giữ model chính và dự phòng trong cấu hình.
export function resolveOverride(tier, { primary, fallbacks = [] }) {
  if (tier !== "nhanh") return undefined;
  const fast = splitRef(FAST_MODEL);
  return {
    providerOverride: fast.provider,
    modelOverride: fast.model,
    // flash-lite lỗi → model chính → dự phòng cục bộ trong cấu hình
    fallbacksOverride: [primary, ...fallbacks].filter((r) => r && r !== FAST_MODEL),
  };
}

// Nâng mức suy luận cho tầng suyluan trên payload Gemini (hook không khoá phần cấu hình sinh chữ).
//   Interactions API (gemini-4-*, có "input"): generation_config.thinking_level = "high"
//   generateContent (có "contents"):           generationConfig.thinkingConfig.thinkingLevel = "HIGH"
// Dạng khác: để nguyên (gửi trường lạ → Google trả 400, lượt chat hỏng).
export function applyThinking(payload, tier) {
  if (tier !== "suyluan" || !payload || typeof payload !== "object") return payload;
  const obj = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});
  if ("generation_config" in payload || "input" in payload) {
    return { ...payload, generation_config: { ...obj(payload.generation_config), thinking_level: "high" } };
  }
  if ("contents" in payload) {
    const gc = obj(payload.generationConfig);
    const tc = { ...obj(gc.thinkingConfig) };
    delete tc.thinkingBudget;
    tc.thinkingLevel = "HIGH";
    return { ...payload, generationConfig: { ...gc, thinkingConfig: tc } };
  }
  return payload;
}
