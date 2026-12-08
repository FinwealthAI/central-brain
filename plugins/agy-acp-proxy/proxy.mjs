#!/usr/bin/env node
// Cầu nối stdio ↔ TCP 127.0.0.1 chạy BÊN TRONG sandbox central-brain-gateway (được acpx spawn).
// Chỉ nối tới agy-acp-bridge.service trên 127.0.0.1 với token riêng (AGY_ACP_BRIDGE_TOKEN),
// không truy cập /home, không thấy .env hay MCP của central-brain.
import net from "node:net";

const host = "127.0.0.1";
const port = Number.parseInt(process.env.AGY_ACP_BRIDGE_PORT || "18791", 10);
const token = (process.env.AGY_ACP_BRIDGE_TOKEN || "").trim();

if (!token) {
  process.stderr.write("agy-acp-proxy: thiếu AGY_ACP_BRIDGE_TOKEN\n");
  process.exit(2);
}
if (!Number.isInteger(port) || port < 1 || port > 65535) {
  process.stderr.write(`agy-acp-proxy: cổng không hợp lệ: ${process.env.AGY_ACP_BRIDGE_PORT}\n`);
  process.exit(2);
}

process.stdin.pause();

const socket = net.createConnection({ host, port });
socket.setNoDelay(true);

let authed = false;
let handshakeBuf = Buffer.alloc(0);

const authTimer = setTimeout(() => {
  if (!authed) {
    process.stderr.write("agy-acp-proxy: hết giờ bắt tay với agy-acp-bridge\n");
    socket.destroy();
    process.exit(1);
  }
}, 10_000);

socket.on("connect", () => {
  socket.write(JSON.stringify({ token }) + "\n");
});

socket.on("data", (chunk) => {
  if (authed) {
    if (!process.stdout.write(chunk)) {
      socket.pause();
      process.stdout.once("drain", () => socket.resume());
    }
    return;
  }
  handshakeBuf = Buffer.concat([handshakeBuf, chunk]);
  if (handshakeBuf.length > 8192) {
    process.stderr.write("agy-acp-proxy: phản hồi bắt tay quá dài\n");
    socket.destroy();
    process.exit(1);
  }
  const nl = handshakeBuf.indexOf(0x0a);
  if (nl === -1) return;

  const line = handshakeBuf.subarray(0, nl).toString("utf8");
  const rest = handshakeBuf.subarray(nl + 1);
  handshakeBuf = Buffer.alloc(0);
  clearTimeout(authTimer);

  let resp;
  try {
    resp = JSON.parse(line);
  } catch {
    process.stderr.write("agy-acp-proxy: phản hồi bắt tay không hợp lệ\n");
    socket.destroy();
    process.exit(1);
  }
  if (!resp?.ok) {
    process.stderr.write(`agy-acp-proxy: từ chối kết nối (${resp?.error || "unknown"})\n`);
    socket.destroy();
    process.exit(1);
  }

  authed = true;
  if (rest.length > 0) process.stdout.write(rest);
  process.stdin.resume();
  process.stdin.pipe(socket);
});

process.stdin.on("end", () => {
  if (authed) socket.end();
});

socket.on("end", () => {
  process.exit(authed ? 0 : 1);
});

socket.on("error", (err) => {
  clearTimeout(authTimer);
  process.stderr.write(`agy-acp-proxy: lỗi kết nối tới ${host}:${port} — ${err.message}\n`);
  process.exit(1);
});

for (const sig of ["SIGTERM", "SIGINT"]) {
  process.on(sig, () => {
    socket.destroy();
    process.exit(0);
  });
}
