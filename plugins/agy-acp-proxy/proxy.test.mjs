// Kiểm thử cầu nối ACP: xác thực token hằng thời gian, lọc biến môi trường, nối stdio qua TCP 127.0.0.1.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createBridgeServer, rewriteAcpRequestLine, sanitizeEnv, verifyToken } from "../../deploy/agy-acp-bridge.mjs";

const PROXY_PATH = fileURLToPath(new URL("./proxy.mjs", import.meta.url));
const TEST_TOKEN = "a".repeat(64);

test("verifyToken: chấp nhận đúng token >=32 ký tự, từ chối sai/ngắn", () => {
  assert.equal(verifyToken(TEST_TOKEN, TEST_TOKEN), true);
  assert.equal(verifyToken(TEST_TOKEN, "b".repeat(64)), false);
  assert.equal(verifyToken(TEST_TOKEN, "a".repeat(63)), false);
  assert.equal(verifyToken("short", "short"), false);
  assert.equal(verifyToken(TEST_TOKEN, null), false);
});

test("sanitizeEnv: loại bỏ toàn bộ bí mật MCP/Gemini/Gateway/Bridge", () => {
  const clean = sanitizeEnv({
    HOME: "/home/u",
    PATH: "/usr/bin",
    AGY_ACP_BRIDGE_TOKEN: TEST_TOKEN,
    OPENCLAW_GATEWAY_TOKEN: "secret1",
    BRAIN_GEMINI_KEY: "secret2",
    COMM_RADAR_MCP_TOKEN: "secret3",
    HEALTH_MCP_TOKEN: "secret4",
    PRIVATE_FINANCE_MCP_TOKEN: "secret5",
  });
  assert.equal(clean.HOME, "/home/u");
  assert.equal(clean.DO_NOT_TRACK, "1");
  assert.equal(clean.AGY_ACP_BRIDGE_TOKEN, undefined);
  assert.equal(clean.OPENCLAW_GATEWAY_TOKEN, undefined);
  assert.equal(clean.BRAIN_GEMINI_KEY, undefined);
  assert.equal(clean.COMM_RADAR_MCP_TOKEN, undefined);
  assert.equal(clean.HEALTH_MCP_TOKEN, undefined);
  assert.equal(clean.PRIVATE_FINANCE_MCP_TOKEN, undefined);
});

test("rewriteAcpRequestLine: chuẩn hoá cwd bị chặn/không tồn tại và xoá sạch mcpServers", () => {
  const defaultCwd = "/home/tinphan/workspace";
  const req = JSON.stringify({
    jsonrpc: "2.0",
    id: 2,
    method: "session/new",
    params: {
      cwd: "/home/tinphan/workspace/central-brain/data/workspace/agy",
      mcpServers: [{ name: "finwealth", url: "http://127.0.0.1:9999" }],
    },
  });
  const out = JSON.parse(rewriteAcpRequestLine(req, defaultCwd, { checkDir: () => true }));
  assert.equal(out.params.cwd, defaultCwd);
  assert.deepEqual(out.params.mcpServers, []);

  // Thư mục hợp lệ ngoài central-brain/data vẫn giữ nguyên
  const validReq = JSON.stringify({
    jsonrpc: "2.0",
    id: 3,
    method: "session/load",
    params: { cwd: "/home/tinphan/workspace/my-app", mcpServers: [] },
  });
  const validOut = JSON.parse(rewriteAcpRequestLine(validReq, defaultCwd, { checkDir: () => true }));
  assert.equal(validOut.params.cwd, "/home/tinphan/workspace/my-app");

  // Thư mục không tồn tại / bị InaccessiblePaths → fallback về defaultCwd
  const missingOut = JSON.parse(rewriteAcpRequestLine(validReq, defaultCwd, { checkDir: () => false }));
  assert.equal(missingOut.params.cwd, defaultCwd);

  // Method khác giữ nguyên nguyên văn
  const other = JSON.stringify({ jsonrpc: "2.0", id: 4, method: "session/prompt", params: { cwd: "/nope" } });
  assert.equal(rewriteAcpRequestLine(other, defaultCwd, { checkDir: () => false }), other);
});

test("proxy ↔ bridge: xác thực thành công nối JSON-RPC hai chiều, sai token bị từ chối", async () => {
  // Dùng node nhỏ làm mock ACP echo server (đọc từng dòng stdin, trả stdout kèm trạng thái env sạch)
  const mockScript = `
    process.stdin.setEncoding("utf8");
    let buf = "";
    process.stdin.on("data", (d) => {
      buf += d;
      for (let i; (i = buf.indexOf("\\n")) !== -1; ) {
        const line = buf.slice(0, i);
        buf = buf.slice(i + 1);
        const req = JSON.parse(line);
        process.stdout.write(JSON.stringify({ id: req.id, echo: req.method, params: req.params ?? null, leaked: Boolean(process.env.AGY_ACP_BRIDGE_TOKEN) }) + "\\n");
      }
    });
  `;
  const server = createBridgeServer({
    token: TEST_TOKEN,
    command: process.execPath,
    args: ["-e", mockScript],
    cwd: process.cwd(),
    env: { ...process.env, AGY_ACP_BRIDGE_TOKEN: TEST_TOKEN },
    log: () => {},
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();

  try {
    // 1. Đúng token + kiểm tra rewrite session/new cwd bị chặn
    const okLines = await new Promise((resolve, reject) => {
      const p = spawn(process.execPath, [PROXY_PATH], {
        env: { PATH: process.env.PATH, AGY_ACP_BRIDGE_PORT: String(port), AGY_ACP_BRIDGE_TOKEN: TEST_TOKEN },
        stdio: ["pipe", "pipe", "pipe"],
      });
      let out = "";
      let err = "";
      p.stdout.on("data", (c) => {
        out += c.toString("utf8");
        if (out.trim().split("\n").length >= 2) p.stdin.end();
      });
      p.stderr.on("data", (c) => (err += c.toString("utf8")));
      p.on("exit", (code) => (code === 0 ? resolve(out.trim().split("\n")) : reject(new Error(`exit ${code}: ${err}`))));
      p.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize" }) + "\n");
      p.stdin.write(
        JSON.stringify({
          jsonrpc: "2.0",
          id: 2,
          method: "session/new",
          params: { cwd: "/home/tinphan/workspace/central-brain/data/workspace/agy", mcpServers: [{ name: "x" }] },
        }) + "\n",
      );
    });
    assert.deepEqual(JSON.parse(okLines[0]), { id: 1, echo: "initialize", params: null, leaked: false });
    assert.deepEqual(JSON.parse(okLines[1]), {
      id: 2,
      echo: "session/new",
      params: { cwd: process.cwd(), mcpServers: [] },
      leaked: false,
    });

    // 2. Sai token → thoát lỗi
    const badCode = await new Promise((resolve) => {
      const p = spawn(process.execPath, [PROXY_PATH], {
        env: { PATH: process.env.PATH, AGY_ACP_BRIDGE_PORT: String(port), AGY_ACP_BRIDGE_TOKEN: "x".repeat(64) },
        stdio: ["pipe", "pipe", "pipe"],
      });
      p.on("exit", resolve);
    });
    assert.notEqual(badCode, 0);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
