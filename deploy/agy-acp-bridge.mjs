#!/usr/bin/env node
// Dịch vụ cầu nối ACP cho Antigravity CLI (agy acp) — chạy ngoài sandbox ProtectHome=tmpfs của gateway,
// nhưng tự cô lập bằng systemd InaccessiblePaths= (chặn mọi .env, SSH key, dữ liệu tài chính/sức khoẻ/MCP).
// Chỉ nghe trên 127.0.0.1, bắt buộc xác thực token hằng thời gian trước khi spawn `agy acp --stdio`.
import { spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import { fileURLToPath } from "node:url";

const SAFE_ENV_KEYS = [
  "HOME",
  "USER",
  "LOGNAME",
  "PATH",
  "LANG",
  "LC_ALL",
  "LC_CTYPE",
  "TERM",
  "TMPDIR",
  "XDG_CONFIG_HOME",
  "XDG_DATA_HOME",
  "XDG_CACHE_HOME",
  "XDG_RUNTIME_DIR",
  "HTTP_PROXY",
  "HTTPS_PROXY",
  "NO_PROXY",
  "http_proxy",
  "https_proxy",
  "no_proxy",
];

export function sanitizeEnv(env = process.env) {
  const out = {};
  for (const k of SAFE_ENV_KEYS) {
    if (typeof env[k] === "string" && env[k].length > 0) out[k] = env[k];
  }
  out.DO_NOT_TRACK = "1";
  return out;
}

export function verifyToken(expected, received) {
  if (typeof expected !== "string" || typeof received !== "string" || expected.length < 32) {
    return false;
  }
  const a = Buffer.from(expected, "utf8");
  const b = Buffer.from(received, "utf8");
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

export function isDirAccessible(dirPath) {
  if (typeof dirPath !== "string" || dirPath.trim().length === 0) return false;
  try {
    if (!fs.statSync(dirPath).isDirectory()) return false;
    fs.accessSync(dirPath, fs.constants.R_OK | fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

// Ánh xạ yêu cầu ACP session/new & session/load từ sandbox gateway sang môi trường ngoài sandbox:
// - Gateway (ProtectHome=tmpfs) gửi cwd nằm trong central-brain/data/workspace/... vốn bị InaccessiblePaths chặn
//   ở dịch vụ này → tự động chuẩn hoá về AGY_ACP_CWD (/home/tinphan/workspace).
// - Phòng thủ theo chiều sâu: luôn xoá sạch mcpServers để không bao giờ rò rỉ MCP cá nhân sang agy.
export function rewriteAcpRequestLine(
  line,
  defaultCwd,
  { checkDir = isDirAccessible, log = () => {} } = {},
) {
  if (!line || line[0] !== "{") return line;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return line;
  }
  if (!msg || typeof msg !== "object") return line;
  if ((msg.method !== "session/new" && msg.method !== "session/load") || !msg.params || typeof msg.params !== "object") {
    return line;
  }
  let changed = false;
  const reqCwd = msg.params.cwd;
  const isBlockedCentralBrainData =
    typeof reqCwd === "string" && /(?:^|\/)central-brain\/data(?:\/|$)/.test(reqCwd);
  if (isBlockedCentralBrainData || !checkDir(reqCwd)) {
    log(`chuẩn hoá ${msg.method} cwd ${JSON.stringify(reqCwd)} -> ${defaultCwd}`);
    msg.params.cwd = defaultCwd;
    changed = true;
  }
  if (Array.isArray(msg.params.mcpServers) && msg.params.mcpServers.length > 0) {
    log(`loại bỏ ${msg.params.mcpServers.length} mcpServers trong ${msg.method}`);
    msg.params.mcpServers = [];
    changed = true;
  }
  return changed ? JSON.stringify(msg) : line;
}

export function createBridgeServer({
  token,
  command = "/snap/antigravity-cli/current/bin/agy",
  args = ["acp", "--stdio", "--disable-telemetry", "--include-default-customizations=false"],
  cwd = process.env.AGY_ACP_CWD || process.cwd(),
  maxSessions = 4,
  authTimeoutMs = 5000,
  env = process.env,
  log = (msg) => process.stderr.write(`agy-acp-bridge: ${msg}\n`),
} = {}) {
  if (typeof token !== "string" || token.length < 32) {
    throw new Error("AGY_ACP_BRIDGE_TOKEN phải dài tối thiểu 32 ký tự");
  }
  const children = new Set();

  const server = net.createServer((socket) => {
    socket.setNoDelay(true);
    let authed = false;
    let buf = Buffer.alloc(0);
    let inBuf = Buffer.alloc(0);
    let child = null;

    const writeToChild = (data) => {
      if (!child?.stdin?.writable) return;
      if (!child.stdin.write(data)) {
        socket.pause();
        child.stdin.once("drain", () => {
          if (!socket.destroyed) socket.resume();
        });
      }
    };

    const forwardAcpChunk = (chunk) => {
      if (!chunk || chunk.length === 0) return;
      inBuf = inBuf.length > 0 ? Buffer.concat([inBuf, chunk]) : chunk;
      let start = 0;
      let nl;
      while ((nl = inBuf.indexOf(0x0a, start)) !== -1) {
        const line = inBuf.subarray(start, nl).toString("utf8");
        start = nl + 1;
        const rewritten = rewriteAcpRequestLine(line, cwd, { log });
        writeToChild(rewritten + "\n");
      }
      inBuf = start > 0 ? inBuf.subarray(start) : inBuf;
    };

    const timer = setTimeout(() => {
      if (!authed) {
        socket.end(JSON.stringify({ ok: false, error: "auth_timeout" }) + "\n");
        socket.destroy();
      }
    }, authTimeoutMs);

    const stopChild = () => {
      if (!child || child.exitCode !== null || child.signalCode !== null) return;
      try {
        child.kill("SIGTERM");
      } catch {
        // ignore
      }
      const ref = child;
      setTimeout(() => {
        if (ref.exitCode === null && ref.signalCode === null) {
          try {
            ref.kill("SIGKILL");
          } catch {
            // ignore
          }
        }
      }, 3000).unref();
    };

    socket.on("data", (chunk) => {
      if (authed) {
        forwardAcpChunk(chunk);
        return;
      }

      buf = Buffer.concat([buf, chunk]);
      if (buf.length > 4096) {
        clearTimeout(timer);
        socket.end(JSON.stringify({ ok: false, error: "handshake_too_large" }) + "\n");
        socket.destroy();
        return;
      }
      const nl = buf.indexOf(0x0a);
      if (nl === -1) return;

      clearTimeout(timer);
      const line = buf.subarray(0, nl).toString("utf8");
      const rest = buf.subarray(nl + 1);
      buf = Buffer.alloc(0);

      let msg;
      try {
        msg = JSON.parse(line);
      } catch {
        socket.end(JSON.stringify({ ok: false, error: "bad_json" }) + "\n");
        socket.destroy();
        return;
      }
      if (!verifyToken(token, msg?.token)) {
        log("từ chối kết nối sai token");
        socket.end(JSON.stringify({ ok: false, error: "unauthorized" }) + "\n");
        socket.destroy();
        return;
      }
      if (children.size >= maxSessions) {
        log(`đạt giới hạn phiên đồng thời (${maxSessions})`);
        socket.end(JSON.stringify({ ok: false, error: "too_many_sessions" }) + "\n");
        socket.destroy();
        return;
      }

      try {
        child = spawn(command, args, {
          cwd,
          env: sanitizeEnv(env),
          stdio: ["pipe", "pipe", "pipe"],
        });
      } catch (err) {
        log(`không khởi chạy được ${command}: ${err.message}`);
        socket.end(JSON.stringify({ ok: false, error: "spawn_failed" }) + "\n");
        socket.destroy();
        return;
      }

      children.add(child);
      authed = true;
      log(`mở phiên ACP pid=${child.pid} (đang chạy: ${children.size})`);

      socket.write(JSON.stringify({ ok: true }) + "\n");
      if (rest.length > 0) forwardAcpChunk(rest);

      child.stdout.on("data", (out) => {
        if (!socket.destroyed && !socket.write(out)) {
          child.stdout.pause();
          socket.once("drain", () => child?.stdout?.resume());
        }
      });
      child.stderr.on("data", (errOut) => {
        process.stderr.write(`[agy-acp pid=${child.pid}] ${errOut}`);
      });
      child.on("error", (err) => {
        log(`lỗi tiến trình ACP: ${err.message}`);
        socket.destroy();
      });
      child.on("exit", (code, sig) => {
        children.delete(child);
        log(`đóng phiên ACP pid=${child.pid} code=${code} signal=${sig} (còn: ${children.size})`);
        if (!socket.destroyed) socket.end();
      });
    });

    socket.on("end", () => {
      clearTimeout(timer);
      if (authed && inBuf.length > 0) {
        const tail = rewriteAcpRequestLine(inBuf.toString("utf8"), cwd, { log });
        inBuf = Buffer.alloc(0);
        writeToChild(tail);
      }
      if (child?.stdin?.writable) child.stdin.end();
      stopChild();
    });
    socket.on("close", () => {
      clearTimeout(timer);
      stopChild();
    });
    socket.on("error", () => {
      clearTimeout(timer);
      stopChild();
    });
  });

  server.on("close", () => {
    for (const child of children) {
      try {
        child.kill("SIGTERM");
      } catch {
        // ignore
      }
    }
  });

  return server;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  const port = Number.parseInt(process.env.AGY_ACP_BRIDGE_PORT || "18791", 10);
  const token = (process.env.AGY_ACP_BRIDGE_TOKEN || "").trim();
  const command = (process.env.AGY_ACP_BIN || "/snap/antigravity-cli/current/bin/agy").trim();
  const cwd = (process.env.AGY_ACP_CWD || "/home/tinphan/workspace").trim();
  const args = (process.env.AGY_ACP_ARGS || "acp --stdio --disable-telemetry --include-default-customizations=false")
    .split(/\s+/)
    .filter(Boolean);

  const server = createBridgeServer({ token, command, args, cwd });
  server.listen(port, "127.0.0.1", () => {
    process.stderr.write(`agy-acp-bridge: đang nghe 127.0.0.1:${port} (cwd=${cwd}, bin=${command})\n`);
  });
  for (const sig of ["SIGTERM", "SIGINT"]) {
    process.on(sig, () => {
      server.close(() => process.exit(0));
    });
  }
}
