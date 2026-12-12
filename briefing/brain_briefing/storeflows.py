"""Danh mục "dữ liệu cần lưu" gửi comm-radar (lệnh `brain-briefing store-catalog`, timer mỗi ngày).

comm-radar đọc thư tìm số liệu nên ghi vào ví (home-wallet) hay hồ sơ sức khoẻ (health_finwealth), nhưng CHỈ cho các
luồng ghi CÓ THẬT. Luồng có thật = cả hai điều kiện:
  1. server MCP GHI của bên đó, gọi tools/list bằng chính token ghi của central-brain, đang khai báo đủ tool của luồng
     (tool ghi chính + tool xác nhận) và các tool đó mang dấu GHI (mcpcall.is_write_tool);
  2. các tool đó nằm trong write_tools của server đó ở sources.toml (danh sách tool ghi chủ đã cho phép).
Chỉ gọi tools/list, KHÔNG gọi tool nào. Luồng nào thiếu một tool là bị bỏ khỏi danh mục (vd Health đang chế độ riêng tư
thì không có prepare_import → không có loại phiếu khám). Bảng FLOWS dưới đây chỉ nói luồng nào hợp với thư và comm-radar
cần trích trường gì; nó không tự thêm được luồng nào mà hai bên không khai báo.

Gửi danh mục sang comm-radar POST /internal/store-catalog (Bearer COMM_RADAR_STORE_TOKEN = STORE_TOKEN bên comm-radar).
Server ghi nào đã cấu hình mà không liệt kê được tool thì KHÔNG gửi (comm-radar giữ danh mục cũ), báo lỗi. Server chưa
cấu hình (không có token ghi) = bên đó không ghi được gì → loại của bên đó không có trong danh mục.
Nhật ký chỉ ghi số đếm / tên tool, không có dữ liệu người dùng.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from . import mcpcall, sources
from .net import is_private_url

DEFAULT_CATALOG_URL = "http://127.0.0.1:8710/internal/store-catalog"
DEFAULT_ITEMS_URL = "http://127.0.0.1:8710/internal/store-items"


@dataclass(frozen=True)
class Flow:
    key: str
    target: str           # wallet | health
    server: str           # server MCP GHI trong sources.toml
    tool: str             # tool ghi trợ lý gọi để ĐỀ XUẤT ghi
    confirm: str          # tool chốt ghi sau khi chủ duyệt (luồng thiếu tool này cũng bị bỏ)
    label: str
    hint: str
    fields: tuple[str, ...]
    gate_words: tuple[str, ...]


WALLET, HEALTH = "private-finance-write", "health-write"

# Chỉ các luồng hợp với THƯ báo số liệu đã xảy ra. Cố ý không có: sửa / xoá giao dịch, cấu hình thẻ, mục tiêu, dinh
# dưỡng (không đến từ thư), ghi bảo hiểm bên Health (Quyết định 3: bảo hiểm chỉ ghi ở ví).
FLOWS: tuple[Flow, ...] = (
    Flow("wallet.transaction", "wallet", WALLET, "propose_transactions", "confirm_proposal",
         "Giao dịch tài khoản / thẻ",
         "thư ngân hàng báo biến động số dư hoặc một giao dịch thẻ ĐÃ thực hiện (mỗi giao dịch một mục)",
         ("date", "amount", "direction", "account", "merchant", "description"),
         ("biến động số dư", "số dư", "giao dịch", "ghi nợ", "ghi có", "đã thanh toán", "transaction", "debit",
          "credit")),
    Flow("wallet.account_statement", "wallet", WALLET, "propose_transactions", "confirm_proposal",
         "Sao kê tài khoản ngân hàng",
         "sao kê tài khoản theo kỳ (nhiều giao dịch, thường nằm trong tệp đính kèm)",
         ("period", "account", "opening_balance", "closing_balance"),
         ("sao kê", "statement")),
    Flow("wallet.card_statement", "wallet", WALLET, "propose_card_statement", "confirm_proposal",
         "Sao kê thẻ tín dụng",
         "sao kê thẻ tín dụng theo kỳ: dư nợ, số tối thiểu phải trả, hạn thanh toán",
         ("period", "card", "statement_balance", "minimum_payment", "due_date"),
         ("sao kê", "thẻ tín dụng", "dư nợ", "thanh toán tối thiểu", "statement")),
    Flow("wallet.insurance_value", "wallet", WALLET, "propose_insurance_value", "confirm_proposal",
         "Giá trị hợp đồng bảo hiểm",
         "thư công ty bảo hiểm báo giá trị hợp đồng / giá trị tài khoản hợp đồng tại một ngày",
         ("date", "policy", "value"),
         ("giá trị hợp đồng", "giá trị tài khoản", "hợp đồng bảo hiểm", "bảo hiểm")),
    Flow("wallet.insurance_claim", "wallet", WALLET, "propose_insurance_claim", "confirm_proposal",
         "Hồ sơ bồi thường bảo hiểm",
         "thư bảo hiểm báo tiến độ hay kết quả một yêu cầu bồi thường đã nộp (số tiền duyệt, trạng thái)",
         ("date", "policy", "claim", "amount", "status"),
         ("bồi thường", "yêu cầu bảo hiểm", "chi trả", "claim")),
    Flow("health.medical_record", "health", HEALTH, "prepare_import", "commit_import",
         "Kết quả khám / xét nghiệm",
         "thư phòng khám, bệnh viện gửi kết quả khám, xét nghiệm, chẩn đoán hình ảnh",
         ("date", "facility", "test_name"),
         ("kết quả xét nghiệm", "kết quả khám", "xét nghiệm", "phiếu khám", "lab result", "test result")),
)

FLOW_BY_KEY = {f.key: f for f in FLOWS}


def log(msg: str) -> None:
    print(f"store-catalog: {msg}", file=sys.stderr, flush=True)


def build_catalog(servers: Mapping[str, sources.Server], tools: Mapping[str, list[Any]]) -> list[dict[str, Any]]:
    """Giữ luồng mà server ghi của bên đó khai báo đủ tool (tool chính + tool chốt) và sources.toml cho phép."""
    out: list[dict[str, Any]] = []
    for f in FLOWS:
        server = servers.get(f.server)
        listed = {t.name: t for t in tools.get(f.server) or []}
        if server is None:
            continue
        need = (f.tool, f.confirm)
        if not all(n in listed and mcpcall.is_write_tool(listed[n]) and n in server.write_tools for n in need):
            continue
        out.append({"key": f.key, "target": f.target, "tool": f.tool, "label": f.label, "hint": f.hint,
                    "fields": list(f.fields), "gate_words": list(f.gate_words)})
    return out


def check_local(url: str, name: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1") or not is_private_url(url):
        raise ValueError(f"{name} phải là http://127.0.0.1:… (comm-radar cùng máy)")
    return url


def post_json(url: str, token: str, body: Any, timeout: float = 10) -> tuple[int, Any]:
    data = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # máy này, không qua proxy
    try:
        with opener.open(req, timeout=timeout) as res:  # noqa: S310 (địa chỉ nội bộ đã kiểm)
            return res.status, json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read() or b"{}")
        except ValueError:
            payload = {}
        return exc.code, payload


async def run(env: Mapping[str, str], servers: Mapping[str, sources.Server], *, connect=None,
              post: Callable[[str, str, Any], tuple[int, Any]] = post_json) -> int:
    token = (env.get("COMM_RADAR_STORE_TOKEN") or "").strip()
    if not token:
        log("chưa đặt COMM_RADAR_STORE_TOKEN: bỏ qua")
        return 0
    try:
        url = check_local((env.get("COMM_RADAR_STORE_CATALOG_URL") or "").strip() or DEFAULT_CATALOG_URL,
                          "COMM_RADAR_STORE_CATALOG_URL")
    except ValueError as exc:
        log(str(exc))
        return 1
    listed: dict[str, list[Any]] = {}
    seen = 0
    for name in sorted({f.server for f in FLOWS}):
        server = servers.get(name)
        if server is None or not server.configured:
            log(f"{name}: chưa cấu hình, loại của bên này không có trong danh mục")
            continue
        try:
            listed[name] = await mcpcall.list_tools(server, connect=connect)
        except Exception as exc:  # không chắc bên đó ghi được gì → không gửi, comm-radar giữ danh mục cũ
            log(f"{name}: không liệt kê được tool ({mcpcall.describe_error(exc)}), không gửi danh mục")
            return 1
        seen += len(listed[name])
    kinds = build_catalog(servers, listed)
    status, payload = post(url, token, {"source": "central-brain", "tools_seen": seen, "kinds": kinds})
    if status != 200:
        log(f"comm-radar từ chối danh mục (HTTP {status})")
        return 1
    log(f"đã gửi {len(kinds)} loại: {', '.join(k['key'] for k in kinds) or '(không có)'}")
    return 0
