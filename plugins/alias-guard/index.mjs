// alias-guard: lớp thay tên + chia tầng model của central-brain.
//   before_model_request — MỌI yêu cầu gửi model (lượt chat, nén hội thoại, câu hỏi phụ): tên thật → bí danh. Lỗi bảng
//                          → ném lỗi → OpenClaw KHÔNG gửi yêu cầu (fail closed).
//                          Cùng lúc che tên tài khoản/tên máy trong đường dẫn (HostMask); tầng "suyluan" → thinking HIGH;
//                          agent "noibo" gọi provider KHÁC cục bộ → ném lỗi (không gửi).
//   before_model_resolve — chọn tầng cho lượt chat của agent main (router.mjs): lệnh /nhanh /suyluan, hoặc model phân loại
//                          gemini-decision-1 trên câu hỏi ĐÃ thay bí danh; lỗi/không chắc = model chính.
//   before_tool_call     — tham số tool: "/home/owner" (đường dẫn đã che) → thư mục nhà thật.
//   message_sending      — tin gửi chủ qua Telegram: bí danh → tên hiển thị; mã tự sinh NG-/TC-xxxxx → tên (hỏi
//                          comm-radar, autonames.mjs — chỉ khi đặt COMM_RADAR_NAMES_TOKEN).
//   lệnh /nhanh /suyluan /tudong /noibo (menu Telegram).
// Bật trong config/openclaw.json: plugins.entries["alias-guard"].hooks.allowModelRequest + allowConversationAccess.
// Bảng: biến môi trường CENTRAL_BRAIN_ALIASES (systemd đặt, gắn chỉ đọc từ comm-radar/config/aliases.yaml).
// Kiểm tra: đặt CENTRAL_BRAIN_PAYLOAD_AUDIT=<file .jsonl> → ghi payload SAU khi thay (deploy/privacy_audit.py quét).
import { appendFileSync } from "node:fs";
import { hostname, userInfo } from "node:os";
import { HostMask, TableFile, mapPayload } from "./aliasing.mjs";
import { AutoNames } from "./autonames.mjs";
import { TierState, applyThinking, classify, resolveOverride, splitRef } from "./router.mjs";

export const LOCAL_AGENT = "noibo";
export const LOCAL_SESSION = `agent:${LOCAL_AGENT}:subagent:chu`;
const LOCAL_TIMEOUT_MS = 15 * 60 * 1000;
const MAX_CLASSIFY_CHARS = 1500;
const LABEL = { nhanh: "nhanh (flash-lite)", macdinh: "mặc định", suyluan: "suy luận (suy nghĩ kỹ)" };
const isGeminiProvider = (p) => p === "google" || p === "google-api";

function machineIdentity() {
  // userInfo() đọc passwd (không theo $HOME — systemd đặt HOME = thư mục state)
  try {
    const { username, homedir } = userInfo();
    return { user: username, home: homedir, host: hostname() };
  } catch {
    return { user: "", home: "", host: hostname() };
  }
}

const refOf = (m) => (typeof m === "string" ? m : m?.primary);

function modelSettings(config) {
  const d = config?.agents?.defaults?.model;
  const local = config?.agents?.entries?.[LOCAL_AGENT]?.model;
  return {
    primary: refOf(d) || "",
    fallbacks: Array.isArray(d?.fallbacks) ? d.fallbacks : [],
    localProvider: splitRef(refOf(local) || refOf(config?.agents?.defaults?.utilityModel) || "")?.provider || "",
  };
}

// chữ của tin nhắn trong phiên (chuỗi, hoặc mảng khối {type:"text", text})
export function messageText(msg) {
  const c = msg?.content ?? msg?.text;
  if (typeof c === "string") return c;
  if (Array.isArray(c)) return c.map((b) => (typeof b === "string" ? b : b?.type === "text" ? b.text : "")).join("").trim();
  return "";
}

export default {
  id: "alias-guard",
  name: "Alias guard",
  description: "Thay tên thật bằng bí danh trước khi gửi model, chia tầng model theo câu hỏi",
  register(api) {
    const table = new TableFile(process.env.CENTRAL_BRAIN_ALIASES || "");
    const audit = process.env.CENTRAL_BRAIN_PAYLOAD_AUDIT || "";
    const geminiKey = process.env.BRAIN_GEMINI_KEY || "";
    const log = api.logger ?? console;
    const host = new HostMask(machineIdentity());
    const state = new TierState();
    const settings = () => modelSettings(api.config);
    const autoNames = new AutoNames({
      url: process.env.COMM_RADAR_NAMES_URL || "http://127.0.0.1:8710/internal/alias-names",
      token: process.env.COMM_RADAR_NAMES_TOKEN || "",
    });

    api.on(
      "before_model_request",
      (event, ctx) => {
        const provider = ctx?.modelProviderId ?? event.provider;
        const { localProvider } = settings();
        if (ctx?.agentId === LOCAL_AGENT && provider !== localProvider) {
          throw new Error(`alias-guard: agent ${LOCAL_AGENT} chỉ được dùng model cục bộ (${localProvider}), không gửi ${provider}`);
        }
        const isCronRun = ctx?.trigger === "cron" || String(ctx?.sessionKey || "").includes(":cron:");
        if (isCronRun && isGeminiProvider(provider)) {
          throw new Error(`alias-guard: cron không được gọi Gemini (${provider}); hãy dùng agent ${LOCAL_AGENT} (cục bộ) hoặc agy`);
        }
        const aliaser = table.get(); // ném lỗi = không gửi
        const stats = { changed: 0 };
        let payload = mapPayload(event.payload, (s) => aliaser.toAliases(host.mask(s)), stats);
        if (isGeminiProvider(provider) && event.requestKind !== "compaction") payload = applyThinking(payload, state.run(ctx?.runId));
        if (audit) {
          appendFileSync(
            audit,
            JSON.stringify({
              at: new Date().toISOString(),
              provider,
              model: ctx?.modelId ?? event.model,
              kind: event.requestKind,
              agent: ctx?.agentId,
              tier: state.run(ctx?.runId),
              changed: stats.changed,
              payload,
            }) + "\n",
            { mode: 0o600 },
          );
        }
        return { payload };
      },
      { priority: 1000 },
    );

    api.on("before_model_resolve", async (event, ctx) => {
      if (ctx?.agentId && ctx.agentId !== "main") return undefined; // chỉ phân tầng cho agent main (noibo/agy giữ nguyên)
      const s = settings();
      let tier = state.takePending(ctx?.sessionKey);
      let why = "lệnh";
      const t0 = Date.now();
      if (!tier) {
        tier = "macdinh";
        const prompt = String(event?.prompt ?? "").trim();
        if (!geminiKey || !isGeminiProvider(splitRef(s.primary)?.provider)) why = "không có Gemini";
        else if (ctx?.trigger && ctx.trigger !== "user") why = `trigger ${ctx.trigger}`;
        else if (!prompt || prompt.length > MAX_CLASSIFY_CHARS || event?.attachments?.length) why = "câu dài/đính kèm";
        else {
          try {
            const aliased = table.get().toAliases(host.mask(prompt)); // bảng lỗi → không gửi phân loại
            if (audit) {
              const rec = { at: new Date().toISOString(), provider: "google", model: "gemini-decision-1", kind: "decision", agent: ctx?.agentId, changed: 0, payload: { input: aliased } };
              appendFileSync(audit, JSON.stringify(rec) + "\n", { mode: 0o600 });
            }
            const r = await classify(aliased, { key: geminiKey });
            tier = r.tier;
            why = `phân loại p=${r.p.toFixed(2)}`;
          } catch (err) {
            why = `phân loại lỗi: ${String(err?.message ?? err).slice(0, 120)}`;
          }
        }
      }
      state.setRun(ctx?.runId, tier);
      log.info?.(`alias-guard: tầng ${tier} (${why}, ${Date.now() - t0}ms)`);
      return resolveOverride(tier, s);
    });

    api.on("before_tool_call", (event) => {
      const params = host.unmaskParams(event.params);
      return params === event.params ? undefined : { params };
    });

    api.on("message_sending", async (event) => {
      let content = event.content;
      try {
        content = table.get().toNames(content);
      } catch (err) {
        // không đọc được bảng: chủ thấy bí danh thay vì tên — an toàn, không chặn tin
        log.warn?.(`alias-guard: không đổi bí danh về tên (${err?.message ?? err})`);
      }
      try {
        content = await autoNames.replace(content);
      } catch (err) {
        log.warn?.(`alias-guard: không tra được mã NG-/TC- (${err?.message ?? err})`);
      }
      return content === event.content ? undefined : { content };
    });

    if (typeof api.registerCommand !== "function") return;

    const tierCommand = (name, tier, description) =>
      api.registerCommand({
        name,
        description,
        acceptsArgs: true,
        requireAuth: true,
        handler: (ctx) => {
          const q = String(ctx?.args ?? "").trim();
          state.setPending(ctx?.sessionKey, tier);
          if (!q) return { text: `Câu tiếp theo chạy tầng ${LABEL[tier]}.` };
          return { continueAgent: { prompt: q } };
        },
      });
    tierCommand("nhanh", "nhanh", "Tra cứu nhanh, rẻ (flash-lite)");
    tierCommand("suyluan", "suyluan", "Phân tích, suy nghĩ kỹ");

    api.registerCommand({
      name: "tudong",
      description: "Bỏ lựa chọn tầng, để tự phân loại",
      acceptsArgs: false,
      requireAuth: true,
      handler: (ctx) => {
        state.setPending(ctx?.sessionKey, undefined);
        return { text: "Đã về chế độ tự phân loại." };
      },
    });

    api.registerCommand({
      name: "noibo",
      description: "Chỉ chạy trên máy (LM Studio), phiên riêng",
      acceptsArgs: true,
      requireAuth: true,
      nativeProgressMessages: { default: "🔒 Đang chạy trên máy (LM Studio)…" },
      handler: async (ctx) => {
        const q = String(ctx?.args ?? "").trim();
        if (!q) {
          return { text: "Gõ kèm câu hỏi: /noibo <câu hỏi>. Chạy LM Studio trên máy, phiên riêng, không gửi API. /noibo moi = xoá phiên nội bộ." };
        }
        const sub = api.runtime?.subagent;
        if (!sub?.run) return { text: "⚠️ Nội bộ: OpenClaw không cho plugin chạy phiên riêng." };
        try {
          if (/^(moi|mới)$/i.test(q)) {
            await sub.deleteSession({ sessionKey: LOCAL_SESSION });
            return { text: "🔒 Đã xoá phiên nội bộ." };
          }
          const assertCurrent = typeof ctx?.assertOwnerCurrent === "function" ? ctx.assertOwnerCurrent : undefined;
          const { runId } = await sub.run({ sessionKey: LOCAL_SESSION, message: q, deliver: false, ...(assertCurrent ? { assertCurrent } : {}) });
          const r = await sub.waitForRun({ runId, timeoutMs: LOCAL_TIMEOUT_MS });
          if (r?.status !== "ok") {
            return { text: `⚠️ Nội bộ chưa xong (${r?.status ?? "?"}${r?.error ? `: ${String(r.error).slice(0, 200)}` : ""}).` };
          }
          const { messages = [] } = (await sub.getSessionMessages({ sessionKey: LOCAL_SESSION, limit: 20 })) ?? {};
          const last = [...messages].reverse().find((m) => m?.role === "assistant" && messageText(m));
          return { text: `🔒 ${last ? messageText(last) : "(LM Studio không trả lời chữ)"}` };
        } catch (err) {
          log.warn?.(`alias-guard: /noibo lỗi (${err?.message ?? err})`);
          return { text: `⚠️ Nội bộ lỗi: ${String(err?.message ?? err).slice(0, 200)}` };
        }
      },
    });
  },
};
