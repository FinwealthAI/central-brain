// Trạm che tên của central-brain: MỌI lượt gọi AI của OpenClaw đi qua đây (lượt chat, bản tin, nén hội thoại, và các
// tác vụ phụ như đặt tên phiên, tóm tắt — những thứ không đi qua hook before_model_request của alias-guard).
//
//   /gemini/<đường dẫn>          → https://generativelanguage.googleapis.com/<đường dẫn>   ĐÁM MÂY: che rồi mới gửi
//   /local/<tên>/<đường dẫn>     → máy chủ model trên máy (MASK_PROXY_LOCAL_UPSTREAMS)      cho qua NGUYÊN VĂN, nhưng
//                                   chỉ khi địa chỉ IP thật là máy này / mạng nhà; không phải → che như đám mây
//
// Che: cùng bộ che của alias-guard (plugins/alias-guard): bảng bí danh chung → bí danh dự án → tên thật; SĐT, email,
// số giấy tờ, số thẻ/tài khoản/hợp đồng, ngày sinh, mã y tế, biển số; nội dung khối <file>; tên tài khoản/tên máy.
// Trả lời: bí danh → tên hiển thị trong phần chữ (MASK_PROXY_RESTORE=0 để tắt); tham số gọi tool giữ bí danh.
// Thất bại thì CHẶN (fail closed): bảng bí danh thiếu/lỗi, thân yêu cầu không phải JSON, tuyến lạ → không gửi gì đi.
// Nhật ký: mỗi lượt một dòng JSON (tuyến, cách xử lý, model, mã trả về, số byte) — KHÔNG ghi nội dung, header, query.
import { appendFileSync } from "node:fs";
import http from "node:http";
import https from "node:https";
import { hostname, userInfo } from "node:os";
import { fileURLToPath } from "node:url";
import { HostMask, TableFile, aliasesPath, mapPayload } from "../plugins/alias-guard/aliasing.mjs";
import { cloudSafe } from "../plugins/alias-guard/attachments.mjs";
import { IMAGE_NOTE_LOCAL, imageMode, stripImages } from "../plugins/alias-guard/images.mjs";
import { LocalNets, classifyHost, parseTrustedNets, pinnedLookup } from "./netcheck.mjs";
import { SseRestorer, maxAliasLength, restoreResponse } from "./restore.mjs";

export const GEMINI_UPSTREAM = "https://generativelanguage.googleapis.com";
export const DEFAULT_PORT = 8730;
const MAX_BODY = 64 * 1024 * 1024;
// header được chuyển lên Gemini (còn lại bỏ: cookie, x-forwarded-*, traceparent…)
const CLOUD_HEADERS = ["content-type", "accept", "x-goog-api-key", "x-goog-api-client", "authorization"];
const RESPONSE_HEADERS = ["content-type", "cache-control", "retry-after"];
const HOP = new Set(["connection", "keep-alive", "proxy-connection", "transfer-encoding", "upgrade", "te", "trailer", "host",
  "content-length", "accept-encoding"]);

export function parseUpstreams(text = "") {
  const out = new Map();
  for (const item of String(text).split(/[\s,]+/).filter(Boolean)) {
    const eq = item.indexOf("=");
    const name = item.slice(0, eq);
    if (eq < 1 || !/^[a-z0-9_-]+$/.test(name)) throw new Error(`MASK_PROXY_LOCAL_UPSTREAMS: mục lạ "${item}"`);
    const url = new URL(item.slice(eq + 1));
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
      throw new Error(`MASK_PROXY_LOCAL_UPSTREAMS: ${name} phải là http(s)://máy:cổng không kèm tài khoản/query`);
    }
    out.set(name, url);
  }
  return out;
}

function machineIdentity() {
  try {
    const { username, homedir } = userInfo();
    return { user: username, home: homedir, host: hostname() };
  } catch {
    return { user: "", home: "", host: hostname() };
  }
}

function geminiError(res, status, message) {
  const body = JSON.stringify({ error: { code: status, message: `masking-proxy: ${message}`, status: "UNAVAILABLE" } });
  res.writeHead(status, { "content-type": "application/json; charset=utf-8", "content-length": Buffer.byteLength(body) });
  res.end(body);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on("data", (c) => {
      size += c.length;
      if (size > MAX_BODY) {
        reject(Object.assign(new Error("thân yêu cầu quá lớn"), { status: 413 }));
        req.destroy();
        return;
      }
      chunks.push(c);
    });
    req.on("end", () => resolve(Buffer.concat(chunks)));
    req.on("error", reject);
  });
}

function modelOf(pathname) {
  const m = /\/models\/([A-Za-z0-9._-]+)(?::|$)/.exec(pathname);
  return m ? m[1] : undefined;
}

export function createProxy({
  table = new TableFile(aliasesPath()),
  upstreams = new Map(),
  trustedNets = [],
  geminiUpstream = GEMINI_UPSTREAM,
  restore = true,
  images = "cloud",
  host = new HostMask(machineIdentity()),
  audit = "",
  log = (rec) => process.stdout.write(JSON.stringify(rec) + "\n"),
  lookup,
  forwardLookup, // chỉ dùng trong test: phân giải khi gửi theo đường che
} = {}) {
  const nets = new LocalNets(trustedNets);
  const gemini = new URL(geminiUpstream);

  // che một payload JSON như alias-guard làm cho model đám mây
  function mask(payload) {
    const aliaser = table.get(); // ném lỗi = không gửi
    const stats = { changed: 0 };
    let source = payload;
    let removedImages = 0;
    if (images === "local") {
      const r = stripImages(source, { keepLatest: false, note: IMAGE_NOTE_LOCAL });
      source = r.payload;
      removedImages = r.removed;
    }
    const out = mapPayload(source, (s, key) => aliaser.toAliases(host.mask(cloudSafe(s, key))), stats);
    return { payload: out, changed: stats.changed, removedImages, aliaser };
  }

  function writeAudit(rec) {
    if (!audit) return;
    appendFileSync(audit, JSON.stringify(rec) + "\n", { mode: 0o600 });
  }

  // gửi đi (đám mây hoặc đích "cục bộ" không đạt kiểm tra): thân đã che, header lọc, nhận trả lời và đổi bí danh → tên
  function forwardMasked(req, res, target, entry, { body, aliaser }) {
    const headers = { "accept-encoding": "identity" };
    for (const h of CLOUD_HEADERS) if (req.headers[h] !== undefined) headers[h] = req.headers[h];
    if (body !== undefined) headers["content-length"] = Buffer.byteLength(body);
    const mod = target.protocol === "https:" ? https : http;
    const up = mod.request(target, { method: req.method, headers, lookup: forwardLookup }, (ur) => {
      const out = {};
      for (const h of RESPONSE_HEADERS) if (ur.headers[h] !== undefined) out[h] = ur.headers[h];
      const type = String(ur.headers["content-type"] || "");
      const doRestore = restore && aliaser && entry.restorable;
      if (doRestore && type.includes("text/event-stream")) {
        res.writeHead(ur.statusCode, out);
        const sse = new SseRestorer((s) => aliaser.toNames(s), maxAliasLength(aliaser));
        ur.setEncoding("utf8");
        ur.on("data", (c) => {
          entry.bytesOut += Buffer.byteLength(c);
          res.write(sse.feed(c));
        });
        ur.on("end", () => {
          res.end(sse.end());
          done(entry, ur.statusCode);
        });
        ur.on("error", () => {
          res.destroy();
          done(entry, 502, "lỗi luồng trả lời");
        });
        return;
      }
      const chunks = [];
      ur.on("data", (c) => {
        entry.bytesOut += c.length;
        chunks.push(c);
      });
      ur.on("end", () => {
        let buf = Buffer.concat(chunks);
        if (doRestore && type.includes("json")) {
          try {
            buf = Buffer.from(JSON.stringify(restoreResponse(JSON.parse(buf.toString("utf8")), (s) => aliaser.toNames(s))));
          } catch {
            // không phải JSON hợp lệ: trả nguyên
          }
        }
        out["content-length"] = buf.length;
        res.writeHead(ur.statusCode, out);
        res.end(buf);
        done(entry, ur.statusCode);
      });
      ur.on("error", () => {
        res.destroy();
        done(entry, 502, "lỗi trả lời");
      });
    });
    up.on("error", () => {
      if (!res.headersSent) geminiError(res, 502, "không kết nối được máy chủ AI");
      else res.destroy();
      done(entry, 502, "không kết nối được");
    });
    up.end(body);
  }

  // cục bộ đã kiểm: chuyển nguyên văn cả hai chiều, kết nối đúng IP đã kiểm
  function passThrough(req, res, target, entry, addr) {
    const headers = {};
    for (const [k, v] of Object.entries(req.headers)) if (!HOP.has(k)) headers[k] = v;
    headers.host = target.host;
    const mod = target.protocol === "https:" ? https : http;
    const up = mod.request(target, { method: req.method, headers, lookup: pinnedLookup(addr) }, (ur) => {
      const out = {};
      for (const [k, v] of Object.entries(ur.headers)) if (!HOP.has(k) || k === "content-length") out[k] = v;
      res.writeHead(ur.statusCode, out);
      ur.on("data", (c) => {
        entry.bytesOut += c.length;
      });
      ur.pipe(res);
      ur.on("end", () => done(entry, ur.statusCode));
      ur.on("error", () => {
        res.destroy();
        done(entry, 502, "lỗi trả lời");
      });
    });
    up.on("error", () => {
      if (!res.headersSent) geminiError(res, 502, "không kết nối được model trên máy");
      else res.destroy();
      done(entry, 502, "không kết nối được");
    });
    req.on("data", (c) => {
      entry.bytesIn += c.length;
    });
    req.pipe(up);
  }

  function done(entry, status, error) {
    if (entry.logged) return;
    entry.logged = true;
    log({
      at: new Date().toISOString(), route: entry.route, path: entry.path, model: entry.model, method: entry.method,
      status, bytesIn: entry.bytesIn, bytesOut: entry.bytesOut, changed: entry.changed,
      ...(entry.removedImages ? { removedImages: entry.removedImages } : {}),
      ms: Date.now() - entry.start, ...(error ? { error } : {}),
    });
  }

  async function handle(req, res) {
    if (/\.\.|%2e%2e|%2f|%5c/i.test(req.url)) {
      // không cho thoát khỏi tuyến (vd /local/x/../..) — từ chối thay vì cố chuẩn hoá
      geminiError(res, 400, "đường dẫn lạ");
      log({ at: new Date().toISOString(), route: "?", path: "blocked:đường dẫn lạ", method: req.method, status: 400 });
      return;
    }
    const url = new URL(req.url, "http://proxy.invalid");
    const entry = {
      route: "?", path: "blocked", model: modelOf(url.pathname), method: req.method, bytesIn: 0, bytesOut: 0,
      changed: 0, start: Date.now(), restorable: false,
    };
    const block = (status, reason) => {
      entry.path = `blocked:${reason}`;
      geminiError(res, status, reason);
      done(entry, status);
    };
    const parts = url.pathname.split("/");
    // ["", "gemini", ...] hoặc ["", "local", "<tên>", ...]
    let target;
    let addr = null;
    let cloud;
    if (parts[1] === "gemini" && parts.length > 2) {
      entry.route = "gemini";
      target = new URL(gemini);
      target.pathname = (gemini.pathname.replace(/\/$/, "") + "/" + parts.slice(2).join("/")).replace(/\/{2,}/g, "/");
      target.search = url.search;
      cloud = true;
      entry.restorable = true;
    } else if (parts[1] === "local" && parts.length > 3 && upstreams.has(parts[2])) {
      entry.route = `local/${parts[2]}`;
      const base = upstreams.get(parts[2]);
      target = new URL(base);
      target.pathname = (base.pathname.replace(/\/$/, "") + "/" + parts.slice(3).join("/")).replace(/\/{2,}/g, "/");
      target.search = url.search;
      const c = await classifyHost(base.hostname, nets, lookup);
      if (c.local) {
        cloud = false;
        addr = c.addresses[0];
      } else {
        cloud = true; // tên "local" nhưng IP không phải máy này/mạng nhà → che như đám mây
        entry.notLocal = true;
      }
    } else {
      return block(404, "tuyến không hợp lệ (chỉ /gemini/… hoặc /local/<tên>/…)");
    }

    if (!cloud) {
      entry.path = "local-pass";
      return passThrough(req, res, target, entry, addr);
    }

    entry.path = entry.notLocal ? "local-not-local-masked" : "cloud-masked";
    let raw;
    try {
      raw = await readBody(req);
    } catch (err) {
      return block(err.status || 400, "đọc thân yêu cầu lỗi");
    }
    entry.bytesIn = raw.length;
    let aliaser;
    try {
      aliaser = table.get();
    } catch {
      return block(503, "bảng bí danh thiếu hoặc lỗi — không gửi");
    }
    let body;
    if (raw.length) {
      const type = String(req.headers["content-type"] || "");
      if (!type.includes("json")) return block(415, "chỉ nhận thân JSON — không gửi");
      let payload;
      try {
        payload = JSON.parse(raw.toString("utf8"));
      } catch {
        return block(400, "thân JSON lỗi — không gửi");
      }
      let masked;
      try {
        masked = mask(payload);
      } catch {
        return block(503, "che tên lỗi — không gửi");
      }
      entry.changed = masked.changed;
      entry.removedImages = masked.removedImages;
      body = JSON.stringify(masked.payload);
      writeAudit({ at: new Date().toISOString(), via: "masking-proxy", route: entry.route, model: entry.model,
        payload: masked.payload });
    } else if (!["GET", "DELETE", "HEAD"].includes(req.method)) {
      body = "";
    }
    return forwardMasked(req, res, target, entry, { body, aliaser });
  }

  return http.createServer((req, res) => {
    handle(req, res).catch(() => {
      if (!res.headersSent) geminiError(res, 500, "lỗi trong trạm — không gửi");
      else res.destroy();
    });
  });
}

export function fromEnv(env = process.env) {
  const listen = String(env.MASK_PROXY_LISTEN || `127.0.0.1:${DEFAULT_PORT}`);
  const i = listen.lastIndexOf(":");
  const bind = listen.slice(0, i).replace(/^\[|\]$/g, "");
  const port = Number(listen.slice(i + 1));
  if (!["127.0.0.1", "::1"].includes(bind) || !Number.isInteger(port)) {
    throw new Error("MASK_PROXY_LISTEN phải là 127.0.0.1:<cổng> hoặc [::1]:<cổng> (chỉ nghe trên máy)");
  }
  return {
    bind,
    port,
    options: {
      upstreams: parseUpstreams(env.MASK_PROXY_LOCAL_UPSTREAMS || "lmstudio=http://127.0.0.1:1234"),
      trustedNets: parseTrustedNets(env.MASK_PROXY_TRUSTED_NETS || ""),
      restore: env.MASK_PROXY_RESTORE !== "0",
      images: imageMode(env, console),
      audit: env.CENTRAL_BRAIN_PAYLOAD_AUDIT || "",
    },
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const { bind, port, options } = fromEnv();
  const table = new TableFile(aliasesPath());
  try {
    table.get();
  } catch (err) {
    // vẫn chạy (để báo lỗi rõ cho từng lượt), mọi lượt gọi đám mây sẽ bị chặn tới khi bảng có lại
    console.error(`masking-proxy: bảng bí danh chưa đọc được (${err.message}) — mọi lượt gọi đám mây sẽ bị chặn`);
  }
  const server = createProxy({ ...options, table });
  server.listen(port, bind, () => {
    console.log(`masking-proxy: nghe ${bind}:${port}; model trên máy: ${[...options.upstreams.keys()].join(", ") || "(không)"}`
      + `; đổi lại tên trong trả lời: ${options.restore ? "bật" : "tắt"}; IMAGE_MODE=${options.images}`);
  });
}
