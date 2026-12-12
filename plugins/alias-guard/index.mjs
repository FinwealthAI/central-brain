// alias-guard: lớp thay tên + chính sách gọi tool của central-brain (một agent duy nhất: main).
//   before_model_request — MỌI yêu cầu gửi model (lượt chat, cron bản tin, nén hội thoại): tên thật → bí danh. Lỗi bảng
//                          → ném lỗi → OpenClaw KHÔNG gửi (fail closed). Cùng lúc che tên tài khoản/tên máy (HostMask).
//   before_tool_call     — (1) "/home/owner" (đường dẫn đã che) → thư mục nhà thật;
//                          (2) chính sách (policy.mjs): đọc → cho qua; ghi bộ nhớ/tính cách → cho qua, ghi nhật ký nếu
//                          lượt đã đọc dữ liệu người khác; file quy tắc/skills → chặn; mọi HÀNH ĐỘNG → thẻ duyệt trên App.
//   before_model_resolve — lượt có file đính kèm (khối <file>) → model nội bộ, không dự phòng cloud (attachments.mjs).
//   (before_model_request với model cloud còn ẩn nội dung mọi khối <file>, che số TK, số thẻ, ngày sinh, mã y tế,
//    biển số (sensitive.mjs).)
//   message_sending      — tin gửi chủ: bí danh → tên; mã tự sinh NG-/TC-xxxxx → tên (hỏi comm-radar, autonames.mjs).
// Bật trong config/openclaw.json: plugins.entries["alias-guard"].hooks.allowModelRequest + allowConversationAccess.
// Bảng: biến môi trường CENTRAL_BRAIN_ALIASES (systemd đặt, gắn chỉ đọc thư mục data/aliases — bản chép từ comm-radar qua
// API, brain-briefing aliases-sync); chạy tay
// thì BRAIN_ALIASES_FILE trong .env, rồi tới đường dẫn mặc định (xem aliasesPath).
// Kiểm tra: đặt CENTRAL_BRAIN_PAYLOAD_AUDIT=<file .jsonl> → ghi payload SAU khi thay (deploy/privacy_audit.py quét).
import { appendFileSync, mkdirSync } from "node:fs";
import { hostname, userInfo } from "node:os";
import path from "node:path";
import { HostMask, TableFile, aliasesPath, mapPayload } from "./aliasing.mjs";
import { AutoNames } from "./autonames.mjs";
import { LOCAL_MODEL, cloudSafe, isLocalProvider, localRoute, promptHasFile } from "./attachments.mjs";
import { RunTaint, approvalRequest, decide, taintSource } from "./policy.mjs";

function machineIdentity() {
  // userInfo() đọc passwd (không theo $HOME — systemd đặt HOME = thư mục state)
  try {
    const { username, homedir } = userInfo();
    return { user: username, home: homedir, host: hostname() };
  } catch {
    return { user: "", home: "", host: hostname() };
  }
}

// Nhật ký ghi bộ nhớ trong lượt đã đọc dữ liệu người khác: báo cáo cuối ngày (brain-briefing digest) đánh dấu ⚠.
// Nằm trong thư mục state của gateway — NGOÀI workspace, agent không đọc/sửa được (tools.fs.workspaceOnly).
export function taintedWriteLog(stateDir) {
  if (!stateDir) return () => {};
  const file = path.join(stateDir, "alias-guard", "tainted-writes.jsonl");
  return (rec) => {
    mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    appendFileSync(file, JSON.stringify(rec) + "\n", { mode: 0o600 });
  };
}

export default {
  id: "alias-guard",
  name: "Alias guard",
  description: "Thay tên thật bằng bí danh trước khi gửi model; chặn/duyệt tool theo mức",
  register(api) {
    const table = new TableFile(aliasesPath());
    const audit = process.env.CENTRAL_BRAIN_PAYLOAD_AUDIT || "";
    const workspace = process.env.CENTRAL_BRAIN_WORKSPACE || process.cwd();
    const logTainted = taintedWriteLog(process.env.OPENCLAW_STATE_DIR || "");
    const log = api.logger ?? console;
    const host = new HostMask(machineIdentity());
    const taint = new RunTaint();
    const autoNames = new AutoNames({
      url: process.env.COMM_RADAR_NAMES_URL || "http://127.0.0.1:8710/internal/alias-names",
      token: process.env.COMM_RADAR_NAMES_TOKEN || "",
    });
    const toNames = (s) => {
      try {
        return table.get().toNames(s);
      } catch {
        return s;
      }
    };

    api.on(
      "before_model_resolve",
      (event) => {
        if (!promptHasFile(event?.prompt)) return undefined;
        log.info?.(`alias-guard: lượt có file đính kèm → ${LOCAL_MODEL} (không gửi cloud)`);
        return localRoute();
      },
      { priority: 1000 },
    );

    api.on(
      "before_model_request",
      (event, ctx) => {
        const provider = ctx?.modelProviderId ?? event.provider;
        const aliaser = table.get(); // ném lỗi = không gửi
        const stats = { changed: 0 };
        const local = isLocalProvider(provider);
        const payload = mapPayload(
          event.payload,
          (s, key) => aliaser.toAliases(host.mask(local ? s : cloudSafe(s, key))),
          stats,
        );
        if (audit) {
          appendFileSync(
            audit,
            JSON.stringify({
              at: new Date().toISOString(),
              provider,
              model: ctx?.modelId ?? event.model,
              kind: event.requestKind,
              agent: ctx?.agentId,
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

    api.on(
      "before_tool_call",
      (event, ctx) => {
        const params = host.unmaskParams(event.params);
        const runId = event.runId ?? ctx?.runId ?? ctx?.sessionKey;
        const seen = taint.sources(runId);
        const d = decide(event.toolName, params, { workspace, taint: seen, derivedPaths: event.derivedPaths });
        const source = taintSource(event.toolName);
        if (source) taint.mark(runId, source);
        const rewrite = params === event.params ? {} : { params };

        if (d.kind === "block") {
          log.warn?.(`alias-guard: CHẶN ${event.toolName} — ${d.reason}`);
          return { block: true, blockReason: `central-brain: ${d.reason}` };
        }
        if (d.kind === "approve") {
          log.info?.(`alias-guard: xin duyệt ${event.toolName}${seen.length ? ` (đã đọc ${seen.join(", ")})` : ""}`);
          return { ...rewrite, requireApproval: approvalRequest(d, params, { toNames }) };
        }
        if (d.fileWrites?.length && seen.length) {
          try {
            logTainted({ at: new Date().toISOString(), tool: event.toolName, paths: d.fileWrites, sources: seen, runId });
          } catch (err) {
            log.warn?.(`alias-guard: không ghi được nhật ký ghi bộ nhớ (${err?.message ?? err})`);
          }
        }
        return Object.keys(rewrite).length ? rewrite : undefined;
      },
      { priority: 1000 },
    );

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
  },
};
