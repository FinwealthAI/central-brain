// Bí danh TỰ SINH của comm-radar (NG-xxxxx người, TC-xxxxx tổ chức) → tên thật, CHỈ cho tin gửi chủ (message_sending).
// Tên thật nằm trong DB mã hoá của comm-radar; hỏi POST /internal/alias-names (token riêng NAMES_TOKEN) đúng các mã
// có trong tin, không tải cả bảng. Model không bao giờ thấy kết quả: hook này chạy SAU khi model đã trả lời, và agent
// không có tool exec/web để tự gọi địa chỉ này.
// Lỗi / hết giờ / chưa cấu hình → giữ nguyên mã (an toàn, chủ thấy mã thay vì tên).

export const AUTO_ALIAS = /(?<![\p{L}\p{N}_-])(?:NG|TC)-[A-Z2-7]{5}(?![\p{L}\p{N}_-])/gu;
const TTL_MS = 10 * 60 * 1000;
const MISS_TTL_MS = 60 * 1000;
const MAX_ASK = 50;

export class AutoNames {
  constructor({ url, token, fetchImpl = fetch, timeoutMs = 1500, now = () => Date.now() } = {}) {
    this.url = url;
    this.token = token;
    this.fetchImpl = fetchImpl;
    this.timeoutMs = timeoutMs;
    this.now = now;
    this.cache = new Map(); // mã → { name: string|null, at }
  }

  get enabled() {
    return Boolean(this.url && this.token);
  }

  _cached(alias) {
    const hit = this.cache.get(alias);
    if (!hit) return undefined;
    const ttl = hit.name ? TTL_MS : MISS_TTL_MS;
    if (this.now() - hit.at > ttl) {
      this.cache.delete(alias);
      return undefined;
    }
    return hit;
  }

  // Trả chuỗi đã thay mã → tên (mã không tra được giữ nguyên). Ném lỗi khi gọi comm-radar thất bại.
  async replace(text) {
    if (typeof text !== "string" || !this.enabled) return text;
    const found = [...new Set(text.match(AUTO_ALIAS) ?? [])];
    if (!found.length) return text;
    const ask = found.filter((a) => this._cached(a) === undefined).slice(0, MAX_ASK);
    if (ask.length) {
      const res = await this.fetchImpl(this.url, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${this.token}` },
        body: JSON.stringify({ aliases: ask }),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
      if (!res.ok) throw new Error(`comm-radar alias-names HTTP ${res.status}`);
      const names = (await res.json())?.names ?? {};
      const at = this.now();
      for (const a of ask) {
        const n = typeof names[a] === "string" && names[a].trim() ? names[a].trim() : null;
        this.cache.set(a, { name: n, at });
      }
    }
    return text.replace(AUTO_ALIAS, (m) => this._cached(m)?.name ?? m);
  }
}
