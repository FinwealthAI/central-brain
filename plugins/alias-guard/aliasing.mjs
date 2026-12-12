// Thay tên thật ↔ bí danh theo bảng bí danh (bản chép của central-brain, lấy từ comm-radar qua API: brain-briefing aliases-sync).
// CÙNG quy tắc với comm-radar/core/comm_radar/pseudonym.py (lớp 1 + 2); test chung ca: aliasing.test.mjs.
//   toAliases(text):  tên thật/SĐT/email/số giấy tờ/số tài khoản → bí danh, nhãn   (trước khi gửi Gemini)
//   toNames(text):    bí danh trong bảng → tên hiển thị                              (trước khi gửi Telegram cho chủ)
import { readFileSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import path, { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HONORIFICS = [
  "anh", "chị", "chi", "em", "a", "c", "e", "cô", "co", "chú", "chu", "bác", "bac", "ông", "ong", "bà", "ba",
  "sếp", "sep", "bạn", "ban", "con", "cháu", "chau", "dì", "di", "cậu", "cau", "mợ", "thím", "dượng",
  "mr", "mrs", "ms", "miss",
];
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const HON = [...new Set(HONORIFICS)].sort((a, b) => b.length - a.length).map(esc).join("|");
// \w của JS không nhận chữ có dấu: tự định nghĩa ranh giới từ theo Unicode
const W = "[\\p{L}\\p{N}_]";
const B0 = `(?<!${W})`;
const B1 = `(?!${W})`;

const PHONE = new RegExp(`(?<![\\p{L}\\p{N}_+])(?:\\+?84|0)(?:[\\s.\\-]?\\d){9,10}(?!${W})`, "gu");
const EMAIL = /(?<![\p{L}\p{N}_.+-])[\p{L}\p{N}_.+-]+@[\p{L}\p{N}_-]+(?:\.[\p{L}\p{N}_-]+)+/gu;
const ID_KW = "(?:cccd|cmnd|cmt|căn\\s*cước|can\\s*cuoc|chứng\\s*minh(?:\\s*nhân\\s*dân)?|hộ\\s*chiếu|ho\\s*chieu|passport)";
const ACC_KW = "(?:stk|số\\s*tk|so\\s*tk|số\\s*tài\\s*khoản|so\\s*tai\\s*khoan|tài\\s*khoản(?:\\s*ngân\\s*hàng)?|tai\\s*khoan|tk|" +
  "account(?:\\s*(?:no|number))?)";
const GAP = "(?:\\s*(?:số|so|là|la|:|#|\\.|-)\\s*)*\\s*";
const ID_NUM = new RegExp(`(${B0}${ID_KW}${GAP})([A-Z]\\d{7}(?!\\d)|\\d[\\d .]{7,14}\\d)`, "giu");
const ACC_NUM = new RegExp(`(${B0}${ACC_KW}${GAP})([0-9A-Z]{2,}(?:[ .\\-]\\d{2,})*)(?!${W})`, "giu");
const ACC_MIN_DIGITS = 5;

const digits = (phone) => {
  const d = phone.replace(/\D/g, "");
  return d.startsWith("84") && d.length >= 11 ? "0" + d.slice(2) : d;
};
const norm = (s) =>
  s.replace(/đ/g, "d").replace(/Đ/g, "D").normalize("NFD").replace(/\p{Mn}/gu, "").toLowerCase().replace(/\s+/g, " ").trim();
const stripHonorific = (name) => {
  const out = name.trim().replace(new RegExp(`^(?:(?:${HON})\\s+)+`, "iu"), "").trim();
  return out || name.trim();
};

let yamlParse;
function parseYaml(text) {
  if (!yamlParse) {
    // thư viện yaml đi kèm OpenClaw (dependency trực tiếp): tìm từ openclaw.mjs đang chạy
    const base = process.env.OPENCLAW_ENTRY || process.argv[1];
    yamlParse = createRequire(base ? resolve(base) : import.meta.url)("yaml").parse;
  }
  return yamlParse(text);
}

export class AliasTableError extends Error {}

export function parseTable(data, where = "aliases.yaml") {
  if (!data || typeof data !== "object" || (data.entries !== undefined && !Array.isArray(data.entries))) {
    throw new AliasTableError(`${where}: cần khoá 'entries' là danh sách`);
  }
  const seen = new Map();
  return (data.entries || []).map((raw, i) => {
    const alias = String(raw?.alias ?? "").trim();
    if (!alias) throw new AliasTableError(`${where}: mục ${i + 1} thiếu 'alias'`);
    const list = (v, lower = false) =>
      (Array.isArray(v) ? v : []).map((x) => String(x ?? "").trim()).filter(Boolean).map((x) => (lower ? x.toLowerCase() : x));
    const entry = { alias, names: list(raw.names), phones: list(raw.phones), emails: list(raw.emails, true) };
    entry.display = String(raw.display ?? "").trim() || entry.names[0] || alias;
    for (const n of entry.names) {
      const k = norm(n);
      if (seen.has(k) && seen.get(k) !== alias) {
        throw new AliasTableError(`${where}: '${n}' có hai bí danh (${seen.get(k)}, ${alias})`);
      }
      seen.set(k, alias);
    }
    return entry;
  });
}

export class Aliaser {
  constructor(entries) {
    this.entries = entries;
    const multi = new Map();
    const single = new Map();
    for (const e of entries) {
      for (const name of e.names) {
        if (name.includes(" ") && !multi.has(name.toLowerCase())) multi.set(name.toLowerCase(), e.alias);
        const core = stripHonorific(name);
        if (core.includes(" ")) {
          if (!multi.has(core.toLowerCase())) multi.set(core.toLowerCase(), e.alias);
        } else if (!single.has(core)) {
          single.set(core, e.alias);
        }
      }
    }
    this.multi = multi;
    this.single = single;
    this.singleCi = new Map([...single].map(([k, v]) => [k.toLowerCase(), v]));
    const alt = (keys) => [...keys].sort((a, b) => b.length - a.length).map(esc).join("|");
    this.reMulti = multi.size ? new RegExp(`${B0}(${alt(multi.keys())})${B1}`, "giu") : null;
    this.reSingleCs = single.size ? new RegExp(`${B0}(${alt(single.keys())})${B1}`, "gu") : null;
    this.reSingleHon = single.size ? new RegExp(`${B0}((?:${HON})\\s+)(${alt(single.keys())})${B1}`, "giu") : null;
    this.phones = new Map(entries.flatMap((e) => e.phones.map((p) => [digits(p), e.alias])));
    this.emails = new Map(entries.flatMap((e) => e.emails.map((m) => [m, e.alias])));
    // chiều ngược: chỉ bí danh KHÁC tên hiển thị, khớp đúng hoa/thường (tránh đổi chữ thường "boss" trong câu)
    const back = entries.filter((e) => e.alias !== e.display);
    this.display = new Map(back.map((e) => [e.alias, e.display]));
    this.reBack = back.length ? new RegExp(`${B0}(${alt(back.map((e) => e.alias))})${B1}`, "gu") : null;
  }

  toAliases(text) {
    if (typeof text !== "string" || !text) return text;
    let t = text;
    t = t.replace(EMAIL, (m) => (this.emails.has(m.toLowerCase()) ? `[EMAIL ${this.emails.get(m.toLowerCase())}]` : "[EMAIL]"));
    t = t.replace(PHONE, (m) => (this.phones.has(digits(m)) ? `[SĐT ${this.phones.get(digits(m))}]` : "[SĐT]"));
    t = t.replace(ID_NUM, (_m, kw) => `${kw}[SỐ GIẤY TỜ]`);
    t = t.replace(ACC_NUM, (m, kw, num) => ([...num].filter((c) => c >= "0" && c <= "9").length >= ACC_MIN_DIGITS ? `${kw}[STK]` : m));
    if (this.reMulti) t = t.replace(this.reMulti, (m) => this.multi.get(m.toLowerCase()));
    if (this.reSingleHon) t = t.replace(this.reSingleHon, (_m, hon, name) => hon + this.singleCi.get(name.toLowerCase()));
    if (this.reSingleCs) t = t.replace(this.reSingleCs, (m) => this.single.get(m));
    return t;
  }

  toNames(text) {
    if (typeof text !== "string" || !text || !this.reBack) return text;
    return text.replace(this.reBack, (m) => this.display.get(m));
  }
}

// Bảng tự nạp lại khi file đổi. File thiếu hoặc lỗi → ném lỗi: before_model_request thất bại = KHÔNG gửi (fail closed).
// Đường dẫn bảng bí danh: systemd đặt CENTRAL_BRAIN_ALIASES (install-units.sh lấy từ BRAIN_ALIASES_FILE trong .env).
// Chạy tay (gỡ lỗi) chỉ có .env → đọc BRAIN_ALIASES_FILE; không có cả hai → data/aliases/aliases.yaml của central-brain
// (bản chép qua API), như settings.py và install-units.sh. Không đọc file của comm-radar. Thiếu file vẫn ném lỗi ở
// TableFile.get() (không gửi).
export function aliasesPath(env = process.env, pluginDir = path.dirname(fileURLToPath(import.meta.url))) {
  const set = (k) => String(env[k] || "").trim();
  return set("CENTRAL_BRAIN_ALIASES") || set("BRAIN_ALIASES_FILE")
    || path.resolve(pluginDir, "..", "..", "data", "aliases", "aliases.yaml");
}

export class TableFile {
  constructor(path) {
    this.path = path;
    this.mtime = null;
    this.aliaser = null;
  }

  get() {
    if (!this.path) throw new AliasTableError("alias-guard: chưa đặt đường dẫn bảng bí danh (CENTRAL_BRAIN_ALIASES)");
    const mtime = statSync(this.path).mtimeMs; // ENOENT → ném lỗi
    if (this.aliaser && mtime === this.mtime) return this.aliaser;
    const entries = parseTable(parseYaml(readFileSync(this.path, "utf8")) || {}, this.path);
    this.aliaser = new Aliaser(entries);
    this.mtime = mtime;
    return this.aliaser;
  }
}

// Danh tính máy: OpenClaw tự chèn đường dẫn tuyệt đối (/home/<tài khoản>/…) và tên máy vào system prompt — tên tài
// khoản/tên máy thường chính là tên chủ. Gửi đi: tài khoản → "owner", tên máy (nếu không chứa tài khoản) → "host".
// Model gọi tool read/write bằng đường dẫn đã che → before_tool_call đổi "/home/owner" về thư mục nhà thật.
const GENERIC_USERS = new Set(["root", "user", "owner", "admin", "node", "ubuntu"]);
export class HostMask {
  constructor({ user = "", host = "", home = "" } = {}) {
    this.rules = [];
    const u = String(user).trim();
    const h = String(host).trim();
    const useUser = u.length >= 3 && !GENERIC_USERS.has(u.toLowerCase());
    if (h.length >= 3 && !(useUser && h.toLowerCase().includes(u.toLowerCase()))) this.rules.push([h, "host"]);
    if (useUser) this.rules.push([u, "owner"]);
    this.rules = this.rules.map(([real, fake]) => [new RegExp(`${B0}${esc(real)}${B1}`, "giu"), fake]);
    this.home = useUser && home && home.includes(u) ? home : "";
    this.fakeHome = this.home ? this.mask(this.home) : "";
    this.reFakeHome = this.fakeHome && this.fakeHome !== this.home ? new RegExp(`${esc(this.fakeHome)}(?=/|$|[^\\p{L}\\p{N}_.-])`, "gu") : null;
  }

  mask(text) {
    if (typeof text !== "string" || !text) return text;
    return this.rules.reduce((t, [re, fake]) => t.replace(re, fake), text);
  }

  // tham số tool: mọi chuỗi (kể cả khoá lồng), trả bản mới; giữ nguyên tham chiếu nếu không đổi
  unmaskParams(value) {
    if (!this.reFakeHome) return value;
    if (typeof value === "string") return value.replace(this.reFakeHome, this.home);
    if (Array.isArray(value)) {
      const out = value.map((v) => this.unmaskParams(v));
      return out.some((v, i) => v !== value[i]) ? out : value;
    }
    if (value && typeof value === "object") {
      let changed = false;
      const out = {};
      for (const [k, v] of Object.entries(value)) {
        out[k] = this.unmaskParams(v);
        changed ||= out[k] !== v;
      }
      return changed ? out : value;
    }
    return value;
  }
}

// Các khoá KHÔNG được sửa (hook chặn nếu đổi) hoặc không phải chữ hội thoại (id, chữ ký, dữ liệu nhị phân).
// "name" và "data" KHÔNG nằm ở đây: kết quả tool hay có {"name": "<họ tên>", "data": "<SĐT, STK…>"}. Chỉ bỏ qua đúng
// chỗ: "name" là tên tool (xem toolName), "data" là dữ liệu nhị phân có mimeType đi kèm (xem binaryData).
export const SKIP_KEYS = new Set([
  "tools", "tool_choice", "toolChoice", "toolConfig", "functions", "function_call", "model", "access_programs",
  "generation_config", "generationConfig", "inlineData", "inline_data", "fileData", "file_data", "thoughtSignature",
  "thought_signature", "id", "tool_call_id", "toolCallId", "mimeType", "mime_type", "image_url", "type",
  "role", "cachedContent", "safetySettings",
]);

// Vỏ chứa tên tool: Gemini functionCall/functionResponse, OpenAI tool_calls[].function, Anthropic tool_use.
const TOOL_PARENTS = new Set(["functionCall", "function_call", "functionResponse", "function_response", "function"]);
const TOOL_SIBLINGS = ["args", "arguments", "input", "parameters"];
const TOOL_TYPES = new Set(["tool_use", "server_tool_use", "function", "function_call", "tool"]);

function toolName(obj, parentKey) {
  return TOOL_PARENTS.has(parentKey) || TOOL_TYPES.has(obj.type) || obj.role === "tool" || TOOL_SIBLINGS.some((k) => k in obj);
}

function binaryData(obj) {
  return ["mimeType", "mime_type", "media_type", "mediaType"].some((k) => k in obj);
}

function skipKey(k, obj, parentKey) {
  if (SKIP_KEYS.has(k)) return true;
  if (k === "name") return toolName(obj, parentKey);
  if (k === "data") return binaryData(obj);
  return false;
}

// Đi qua payload, trả BẢN MỚI (không sửa tại chỗ); đếm số chuỗi bị đổi. fn(chuỗi, khoá chứa nó).
export function mapPayload(value, fn, stats = { changed: 0 }, key = "") {
  if (typeof value === "string") {
    const out = fn(value, key);
    if (out !== value) stats.changed += 1;
    return out;
  }
  if (Array.isArray(value)) return value.map((v) => mapPayload(v, fn, stats, key));
  if (value && typeof value === "object") {
    const out = {};
    for (const [k, v] of Object.entries(value)) out[k] = skipKey(k, value, key) ? v : mapPayload(v, fn, stats, k);
    return out;
  }
  return value;
}
