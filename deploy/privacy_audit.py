"""Quét payload alias-guard đã ghi (CENTRAL_BRAIN_PAYLOAD_AUDIT) xem còn lọt danh tính không — chạy trước khi bật Gemini
và sau mỗi lần sửa persona / bảng bí danh / nguồn MCP.

  python3 -I deploy/privacy_audit.py PAYLOAD.jsonl [--aliases comm-radar/config/aliases.yaml] [--words thêm.txt]

Tìm: mọi tên trong bảng bí danh (cột names), tên tài khoản và tên máy này (alias-guard che thành owner/host), SĐT,
email, số dài sau từ khoá CCCD/STK, và từ trong --words (mỗi dòng một tên — người thân, khách… CHƯA có trong bảng). In đoạn ngữ cảnh quanh chỗ lọt. Mã thoát 1 nếu có lọt.
File chỉ đọc cục bộ; không gửi đi đâu.
"""

from __future__ import annotations

import argparse
import json
import re
import getpass
import socket
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PHONE = re.compile(r"(?<![\w+])(?:\+?84|0)(?:[\s.\-]?\d){9,10}(?![\w])")
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
ID_ACC = re.compile(r"(?i)\b(?:cccd|cmnd|hộ\s*chiếu|passport|stk|số\s*tài\s*khoản|tài\s*khoản)\s*(?:số|là|:)?\s*\d{6,}")
HONORIFIC = re.compile(r"(?i)^(?:(?:anh|chị|em|a|c|e|cô|chú|bác|ông|bà|sếp|bạn)\s+)+")


def strings(value, out: list[str]) -> list[str]:
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, list):
        for v in value:
            strings(v, out)
    elif isinstance(value, dict):
        for k, v in value.items():
            if k not in ("tools", "functionDeclarations", "thoughtSignature", "inlineData", "data"):
                strings(v, out)
    return out


def load_names(aliases: Path, words: Path | None) -> list[str]:
    names: set[str] = set()
    if aliases.is_file():
        import yaml  # briefing/.venv có PyYAML

        for e in (yaml.safe_load(aliases.read_text(encoding="utf-8")) or {}).get("entries") or []:
            for n in e.get("names") or []:
                core = HONORIFIC.sub("", str(n)).strip()
                if len(core) >= 2:
                    names.add(core)
    if words and words.is_file():
        names |= {w.strip() for w in words.read_text(encoding="utf-8").splitlines() if w.strip()}
    return sorted(names, key=len, reverse=True)


def context(text: str, start: int, end: int, width: int = 50) -> str:
    return ("…" + text[max(0, start - width):end + width] + "…").replace("\n", " ")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("payload", type=Path)
    ap.add_argument("--aliases", type=Path, default=ROOT.parent / "comm-radar" / "config" / "aliases.yaml")
    ap.add_argument("--words", type=Path)
    ap.add_argument("--max-show", type=int, default=5)
    args = ap.parse_args(argv)

    names = load_names(args.aliases, args.words)
    machine = [m for m in {getpass.getuser(), socket.gethostname()} if len(m) >= 3 and m.lower() not in
               ("root", "user", "owner", "admin", "node", "ubuntu")]
    # tên một từ: chỉ khi viết hoa đúng (như alias-guard) — tránh báo "tín" trong "uy tín"
    name_res = [(n, re.compile(rf"(?<!\w){re.escape(n)}(?!\w)" if " " not in n else
                               rf"(?i)(?<!\w){re.escape(n)}(?!\w)")) for n in names]
    hits: Counter[str] = Counter()
    shown: Counter[str] = Counter()
    requests = Counter()
    changed = 0
    for line in args.payload.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        requests[f"{rec.get('provider')}/{rec.get('model')} ({rec.get('kind')})"] += 1
        changed += int(rec.get("changed") or 0)
        for text in strings(rec.get("payload"), []):
            found = [(f"tên '{n}'", m) for n, rx in name_res for m in rx.finditer(text)]
            found += [(f"máy '{n}'", m) for n in machine
                      for m in re.finditer(rf"(?i)(?<![^\W_]){re.escape(n)}(?![^\W_])", text)]
            found += [("SĐT", m) for m in PHONE.finditer(text)]
            found += [("email", m) for m in EMAIL.finditer(text)]
            found += [("số giấy tờ/tài khoản", m) for m in ID_ACC.finditer(text)]
            for label, m in found:
                hits[label] += 1
                if shown[label] < args.max_show:
                    shown[label] += 1
                    print(f"✗ {label}: {context(text, m.start(), m.end())}")
    print("\n== yêu cầu đã ghi")
    for k, v in requests.most_common():
        print(f"  {v:4d}  {k}")
    print(f"  chuỗi đã được alias-guard thay: {changed}")
    print(f"  tên kiểm: {len(names)} (bảng bí danh{' + --words' if args.words else ''}) + tài khoản/tên máy")
    if hits:
        print("\nKHÔNG ĐẠT: " + ", ".join(f"{k} ×{v}" for k, v in hits.most_common()))
        return 1
    print("\nĐẠT: không thấy tên trong bảng, SĐT, email, số giấy tờ/tài khoản")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
