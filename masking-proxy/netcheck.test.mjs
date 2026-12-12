import assert from "node:assert/strict";
import { test } from "node:test";
import { LocalNets, classifyHost, parseTrustedNets } from "./netcheck.mjs";

test("chỉ máy này / mạng nhà là cục bộ; Tailscale và địa chỉ công khai thì không", () => {
  const n = new LocalNets();
  for (const ip of ["127.0.0.1", "127.8.9.1", "::1", "10.1.2.3", "172.20.0.5", "192.168.1.9", "169.254.1.1", "fe80::1", "fd00::5", "::ffff:192.168.0.2"]) {
    assert.ok(n.isLocal(ip), ip);
  }
  for (const ip of ["8.8.8.8", "100.64.0.1", "100.101.102.103", "fd7a:115c:a1e0::1", "172.32.0.1", "2001:4860::8888", "abc", ""]) {
    assert.ok(!n.isLocal(ip), ip);
  }
});

test("MASK_PROXY_TRUSTED_NETS: thêm dải tin cậy (vd máy Tailscale trong nhà), từ chối dải quá rộng", () => {
  const n = new LocalNets(parseTrustedNets("100.101.102.103/32"));
  assert.ok(n.isLocal("100.101.102.103"));
  assert.ok(!n.isLocal("100.101.102.104"));
  assert.throws(() => parseTrustedNets("0.0.0.0/0"));
  assert.throws(() => parseTrustedNets("::/0"));
});

test("tên phân giải ra nhiều địa chỉ: chỉ cục bộ khi TẤT CẢ cục bộ; lỗi DNS → không cục bộ", async () => {
  const n = new LocalNets();
  const mixed = async () => [{ address: "127.0.0.1", family: 4 }, { address: "93.184.216.34", family: 4 }];
  assert.equal((await classifyHost("lmstudio.lan", n, mixed)).local, false);
  const lan = async () => [{ address: "192.168.1.20", family: 4 }];
  assert.equal((await classifyHost("lmstudio.lan", n, lan)).local, true);
  const fail = async () => { throw new Error("ENOTFOUND"); };
  assert.equal((await classifyHost("khong-co.lan", n, fail)).local, false);
  assert.equal((await classifyHost("127.0.0.1", n, fail)).local, true);
  assert.equal((await classifyHost("[::1]", n, fail)).local, true);
});
