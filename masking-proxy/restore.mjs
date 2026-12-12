// Đổi bí danh → tên hiển thị trong câu trả lời Gemini (chỉ phần chữ: parts[].text). Tham số gọi tool (functionCall)
// GIỮ bí danh như hiện nay. Mã tự sinh NG-/TC-xxxxx không đổi ở đây (chỉ alias-guard đổi khi gửi tin cho chủ).
//
// Trả lời dạng luồng (SSE, ?alt=sse): một bí danh có thể bị cắt giữa hai sự kiện ("Sế" | "p A"). Mỗi ứng viên (và
// riêng phần "thought") giữ lại một đoạn đuôi chưa chắc chắn, chỉ nhả phần đầu khi cắt ở đó không làm đổi kết quả thay.
// Phần còn giữ được nhả vào sự kiện có finishReason, hoặc một sự kiện cuối tự thêm khi luồng đóng.

const WORD = /[\p{L}\p{N}_]/u;
const MAX_CARRY = 4096;

export class TextRestorer {
  constructor(toNames, maxAliasLen) {
    this.toNames = toNames;
    this.hold = Math.max(1, maxAliasLen) + 1;
    this.carry = "";
  }

  push(text) {
    const pending = this.carry + text;
    const full = this.toNames(pending);
    for (let cut = pending.length - this.hold; cut >= 1; cut -= 1) {
      if (WORD.test(pending[cut - 1])) continue;
      const head = pending.slice(0, cut);
      const tail = pending.slice(cut);
      const out = this.toNames(head);
      if (out + this.toNames(tail) === full) {
        this.carry = tail;
        return out;
      }
    }
    if (pending.length > MAX_CARRY) {
      // một "từ" rất dài, không có chỗ cắt an toàn: nhả phần đầu (không chứa ranh giới từ nên không có bí danh trọn vẹn)
      const cut = pending.length - this.hold;
      this.carry = pending.slice(cut);
      return this.toNames(pending.slice(0, cut));
    }
    this.carry = pending;
    return "";
  }

  flush() {
    const out = this.toNames(this.carry);
    this.carry = "";
    return out;
  }
}

// Trả lời không phải luồng (generateContent): đổi toàn bộ chữ một lần.
export function restoreResponse(obj, toNames) {
  for (const cand of Array.isArray(obj?.candidates) ? obj.candidates : []) {
    for (const part of Array.isArray(cand?.content?.parts) ? cand.content.parts : []) {
      if (typeof part?.text === "string") part.text = toNames(part.text);
    }
  }
  return obj;
}

// Bộ đổi cho luồng SSE. feed(chuỗi) → chuỗi đã đổi để gửi tiếp; end() → phần còn lại (sự kiện cuối nếu cần).
export class SseRestorer {
  constructor(toNames, maxAliasLen) {
    this.toNames = toNames;
    this.maxAliasLen = maxAliasLen;
    this.buf = "";
    this.restorers = new Map(); // "<ứng viên>:<t|x>" → TextRestorer
    this.finished = new Set();
  }

  restorer(key) {
    if (!this.restorers.has(key)) this.restorers.set(key, new TextRestorer(this.toNames, this.maxAliasLen));
    return this.restorers.get(key);
  }

  feed(chunk) {
    this.buf += chunk;
    let out = "";
    for (;;) {
      const m = /\r?\n\r?\n/.exec(this.buf);
      if (!m) break;
      const event = this.buf.slice(0, m.index);
      this.buf = this.buf.slice(m.index + m[0].length);
      out += this.event(event) + "\r\n\r\n";
    }
    return out;
  }

  event(raw) {
    const lines = raw.split(/\r?\n/);
    const dataLines = lines.filter((l) => l.startsWith("data:"));
    if (!dataLines.length) return raw;
    const data = dataLines.map((l) => l.slice(5).replace(/^ /, "")).join("\n");
    let obj;
    try {
      obj = JSON.parse(data);
    } catch {
      return raw;
    }
    const cands = Array.isArray(obj?.candidates) ? obj.candidates : [];
    cands.forEach((cand, pos) => {
      const idx = Number.isInteger(cand?.index) ? cand.index : pos;
      const parts = Array.isArray(cand?.content?.parts) ? cand.content.parts : [];
      for (const part of parts) {
        if (typeof part?.text !== "string") continue;
        part.text = this.restorer(`${idx}:${part.thought ? "t" : "x"}`).push(part.text);
      }
      if (cand?.finishReason) {
        this.flushInto(cand, idx);
        this.finished.add(idx);
      }
    });
    const others = lines.filter((l) => !l.startsWith("data:"));
    return [...others, `data: ${JSON.stringify(obj)}`].join("\r\n");
  }

  // phần còn giữ của ứng viên idx → nối vào phần chữ cuối cùng cùng loại, không có thì thêm phần mới
  flushInto(cand, idx) {
    for (const kind of ["t", "x"]) {
      const r = this.restorers.get(`${idx}:${kind}`);
      if (!r || !r.carry) continue;
      const rest = r.flush();
      cand.content ??= { role: "model", parts: [] };
      cand.content.parts ??= [];
      const parts = cand.content.parts;
      const same = parts.filter((p) => typeof p?.text === "string" && Boolean(p.thought) === (kind === "t"));
      if (same.length) same[same.length - 1].text += rest;
      else if (kind === "t") parts.unshift({ text: rest, thought: true });
      else parts.push({ text: rest });
    }
  }

  // luồng đóng: sự kiện dở (không có dòng trống cuối) + phần còn giữ của ứng viên chưa kết thúc
  end() {
    let out = "";
    if (this.buf.trim()) out += this.event(this.buf) + "\r\n\r\n";
    this.buf = "";
    const pending = new Set([...this.restorers].filter(([, r]) => r.carry).map(([k]) => Number(k.split(":")[0])));
    const cands = [...pending].filter((i) => !this.finished.has(i)).map((idx) => {
      const cand = { index: idx, content: { role: "model", parts: [] } };
      this.flushInto(cand, idx);
      return cand;
    });
    if (cands.length) out += `data: ${JSON.stringify({ candidates: cands })}\r\n\r\n`;
    return out;
  }
}

export function maxAliasLength(aliaser) {
  let n = 0;
  for (const k of aliaser?.display?.keys?.() ?? []) n = Math.max(n, k.length);
  return n;
}
