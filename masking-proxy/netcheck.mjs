// Kiểm tra đích "trên máy / mạng nhà" bằng ĐỊA CHỈ IP đã phân giải, không tin tên.
//   - được tính là cục bộ: loopback, mạng riêng RFC1918, link-local, IPv6 ULA (fc00::/7)
//   - KHÔNG tính: Tailscale (100.64.0.0/10, fd7a:115c:a1e0::/48 — có thể là VPS ngoài nhà) trừ khi ghi rõ trong
//     MASK_PROXY_TRUSTED_NETS; mọi địa chỉ công khai
// Một tên phân giải ra NHIỀU địa chỉ: tất cả phải cục bộ (không thì coi là đám mây). Kết nối đi đúng địa chỉ đã kiểm
// (không phân giải lại lúc kết nối → không bị đổi DNS giữa chừng).
import { lookup as dnsLookup } from "node:dns/promises";
import net from "node:net";

const LOCAL_V4 = ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"];
const LOCAL_V6 = ["::1/128", "fe80::/10", "fc00::/7"];
const TAILSCALE_V6 = "fd7a:115c:a1e0::/48";

function cidr(list, text) {
  const [addr, len] = text.split("/");
  const family = net.isIPv6(addr) ? "ipv6" : net.isIPv4(addr) ? "ipv4" : null;
  const bits = Number(len);
  if (!family || !Number.isInteger(bits) || bits < 0 || bits > (family === "ipv6" ? 128 : 32)) {
    throw new Error(`dải mạng không hợp lệ: ${text}`);
  }
  list.addSubnet(addr, bits, family);
}

export function parseTrustedNets(text = "") {
  const nets = String(text).split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
  for (const n of nets) {
    const [addr, len] = n.split("/");
    const bits = Number(len);
    // chặn dải quá rộng (vd 0.0.0.0/0) làm mất ý nghĩa kiểm tra
    if (net.isIPv4(addr) && !(bits >= 8)) throw new Error(`MASK_PROXY_TRUSTED_NETS: ${n} quá rộng`);
    if (net.isIPv6(addr) && !(bits >= 32)) throw new Error(`MASK_PROXY_TRUSTED_NETS: ${n} quá rộng`);
  }
  return nets;
}

export class LocalNets {
  constructor(trusted = []) {
    this.local = new net.BlockList();
    for (const c of [...LOCAL_V4, ...LOCAL_V6]) cidr(this.local, c);
    this.tailscale = new net.BlockList();
    cidr(this.tailscale, TAILSCALE_V6);
    this.trusted = new net.BlockList();
    for (const c of trusted) cidr(this.trusted, c);
  }

  isLocal(address) {
    let ip = String(address).split("%")[0];
    // ::ffff:a.b.c.d → a.b.c.d
    const mapped = /^::ffff:(\d+\.\d+\.\d+\.\d+)$/i.exec(ip);
    if (mapped) ip = mapped[1];
    const family = net.isIPv4(ip) ? "ipv4" : net.isIPv6(ip) ? "ipv6" : null;
    if (!family) return false;
    if (this.trusted.check(ip, family)) return true;
    if (family === "ipv6" && this.tailscale.check(ip, family)) return false;
    return this.local.check(ip, family);
  }
}

// Phân giải host → { local, addresses }. IP viết thẳng thì không hỏi DNS. Lỗi phân giải → không cục bộ.
export async function classifyHost(host, nets, lookup = dnsLookup) {
  const h = String(host).replace(/^\[|\]$/g, "");
  let addresses;
  if (net.isIP(h)) {
    addresses = [{ address: h, family: net.isIPv6(h) ? 6 : 4 }];
  } else {
    try {
      addresses = await lookup(h, { all: true, verbatim: true });
    } catch {
      return { local: false, addresses: [] };
    }
  }
  const local = addresses.length > 0 && addresses.every((a) => nets.isLocal(a.address));
  return { local, addresses };
}

// lookup cho http.request: luôn trả đúng địa chỉ đã kiểm, bất kể tên.
export function pinnedLookup({ address, family }) {
  return (_host, opts, cb) => {
    const done = typeof opts === "function" ? opts : cb;
    if (opts && typeof opts === "object" && opts.all) done(null, [{ address, family }]);
    else done(null, address, family);
  };
}
