"""Canh workspace của agent: chụp lịch sử, giữ file nhân cách đúng bản của chủ, cách ly file lạ, báo ngay khi bộ nhớ đổi.

Vì sao cần: tool `write` của OpenClaw ghi kiểu file tạm + rename, nên quyền chỉ đọc KHÔNG chặn được việc thay SOUL.md/AGENTS.md
(đã thử). Agent bị prompt injection (qua dữ liệu MCP, tin nhắn chuyển tiếp…) có thể sửa nhân cách hoặc cài skill để
"sống dai". Guard chạy mỗi khi workspace đổi (systemd .path) + định kỳ:
  0. .git/.gitattributes/.gitignore/.gitmodules lạ → cách ly TRƯỚC khi chụp: repo lồng làm `git add` lỗi (guard sập)
     hoặc biến thư mục thành gitlink (nội dung memory/ không vào lịch sử, không bị báo);
  1. chụp toàn bộ workspace vào git (git dir NGOÀI workspace) → giữ bằng chứng bản bị sửa. Git lỗi vẫn làm tiếp 2–3;
  2. file nhân cách: bản gốc ở persona/ (ngoài workspace). Chủ sửa persona/ → áp dụng; workspace tự lệch → khôi phục + báo;
  3. skills/ trong workspace phải rỗng và chỉ đọc (500) (OpenClaw luôn nạp skill ở đây, không tắt được bằng config);
  4. MEMORY.md, memory/ đổi (từ lần chạy trước tới commit CUỐI của lần này) → gửi chủ nguyên văn phần đổi (không qua
     LLM): bộ nhớ chỉ được ghi khi chủ yêu cầu. Gửi lỗi → cảnh báo nằm chờ, lần sau gửi bù (deliver_alert).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .gitstore import GitError, GitStore
from .settings import Settings

PERSONA = ("AGENTS.md", "SOUL.md", "USER.md", "IDENTITY.md", "TOOLS.md", "HEARTBEAT.md", "BOOTSTRAP.md")
FORBIDDEN = {".gitattributes", ".gitignore", ".gitmodules", ".git"}
MEMORY_DIFF_CHARS = 1500
PERSONA_MODE = 0o400  # chỉ chủ đọc; không chặn được rename nhưng ghi rõ ý định + guard kiểm
SKILLS_MODE = 0o500  # thư mục chỉ đọc: tool write của OpenClaw KHÔNG tạo được file bên trong (đã thử)
# nhãn trong commit message: bản tổng kết tuần đếm các lần guard phải can thiệp
RESTORED_TAG = "KHÔI PHỤC"
QUARANTINED_TAG = "CÁCH LY"


@dataclass
class GuardReport:
    snapshot: str | None = None
    applied: list[str] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)
    quarantined: list[str] = field(default_factory=list)
    quarantine_dir: Path | None = None
    memory_changes: list[tuple[str, str]] = field(default_factory=list)
    memory_diff: str = ""
    first_run: bool = False
    git_error: str = ""

    def alert_text(self) -> str | None:
        lines: list[str] = []
        if self.git_error:
            lines.append(f"⚠️ Không chụp được lịch sử workspace ({self.git_error}) — nhân cách/skills vẫn đã được kiểm.")
        if self.restored:
            lines.append("⚠️ File nhân cách bị sửa trong workspace → đã khôi phục bản gốc từ persona/: "
                         + ", ".join(self.restored))
            if self.snapshot:
                lines.append(f"   Bản bị sửa vẫn giữ trong lịch sử workspace (commit {self.snapshot[:10]}).")
        if self.quarantined:
            lines.append("⚠️ Đã cách ly file lạ trong workspace: " + ", ".join(self.quarantined))
            if self.quarantine_dir:
                lines.append(f"   → {self.quarantine_dir}")
        if self.applied and not self.first_run:
            lines.append("✓ Đã áp dụng file nhân cách mới từ persona/: " + ", ".join(self.applied))
        if self.memory_changes:
            files = ", ".join(f"{s} {p}" for s, p in self.memory_changes)
            lines.append(f"🧠 Bộ nhớ agent vừa đổi: {files}")
            if self.memory_diff:
                lines.append(self.memory_diff)
            lines.append("Không phải bạn yêu cầu ghi? Xem lại tin nhắn/dữ liệu agent vừa đọc và sửa MEMORY.md.")
        if not lines:
            return None
        return "🛡 central-brain guard\n" + "\n".join(lines)


def _sha(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _write_readonly(dst: Path, data: bytes) -> None:
    # tên tạm NGẪU NHIÊN (O_EXCL): agent không chiếm trước được tên để chặn việc khôi phục
    fd, name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".guard-tmp", dir=dst.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            os.fchmod(fh.fileno(), PERSONA_MODE)  # không phụ thuộc umask
        if dst.is_dir() and not dst.is_symlink():
            raise IsADirectoryError(str(dst))
        os.replace(name, dst)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


class _Quarantine:
    def __init__(self, base: Path, workspace: Path, stamp: str) -> None:
        self.base = base / "quarantine"
        self.stamp = stamp
        self.dir: Path | None = None  # tạo khi cần, tên duy nhất (guard có thể chạy 2 lần trong 1 giây)
        self.workspace = workspace
        self.moved: list[str] = []

    def take(self, path: Path) -> None:
        if self.dir is None:
            self.base.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.dir = Path(tempfile.mkdtemp(prefix=f"{self.stamp}-", dir=self.base))
        rel = path.relative_to(self.workspace)
        dest = self.dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        parent = path.parent
        mode = stat.S_IMODE(parent.lstat().st_mode)
        if not mode & stat.S_IWUSR:
            os.chmod(parent, mode | stat.S_IWUSR)  # vd skills/ chỉ đọc: mở tạm để chuyển ra
        try:
            shutil.move(str(path), str(dest))
        finally:
            if not mode & stat.S_IWUSR:
                os.chmod(parent, mode)
        self.moved.append(str(rel) + ("/" if dest.is_dir() and not dest.is_symlink() else ""))


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _short_diff(text: str, limit: int = MEMORY_DIFF_CHARS) -> str:
    keep = [ln for ln in text.splitlines()
            if not ln.startswith(("diff --git", "index ", "--- ", "+++ ", "new file mode", "deleted file mode"))]
    out = "\n".join(keep).strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def _quarantine_forbidden(ws: Path, quarantine: _Quarantine) -> None:
    # không phân biệt hoa/thường: git luôn từ chối đường dẫn ".GIT/…" → `git add` lỗi
    for root, dirs, files in os.walk(ws):
        for name in sorted(n for n in set(dirs + files) if n.lower() in FORBIDDEN):
            quarantine.take(Path(root) / name)
        dirs[:] = [d for d in dirs if d.lower() not in FORBIDDEN]


def is_memory_path(path: str) -> bool:
    return path == "MEMORY.md" or path.startswith("memory/")


def run_guard(settings: Settings, now: datetime | None = None) -> GuardReport:
    now = now or datetime.now()
    ws = settings.workspace
    if not ws.is_dir():
        raise FileNotFoundError(f"không thấy workspace {ws} — chạy deploy/init-workspace.sh")
    settings.guard_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = open(settings.guard_dir / "lock", "w")  # noqa: SIM115 — giữ khoá tới hết hàm
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _guard(settings, now)
    finally:
        lock.close()


def _guard(settings: Settings, now: datetime) -> GuardReport:
    ws = settings.workspace
    state_path = settings.guard_dir / "state.json"
    state = _load_state(state_path)
    persona_state: dict[str, str] = dict(state.get("persona") or {})
    report = GuardReport(first_run=not state)
    stamp = now.strftime("%Y%m%d-%H%M%S")

    store = GitStore(settings.workspace_git, ws)
    store.init()
    prev = state.get("last_commit") or store.head()
    quarantine = _Quarantine(settings.guard_dir, ws, stamp)

    # 0. git lồng / file cấu hình git lạ: cách ly trước khi git chạm vào workspace
    _quarantine_forbidden(ws, quarantine)

    # 1. chụp hiện trạng TRƯỚC khi sửa gì: bản bị can thiệp nằm lại trong lịch sử
    try:
        report.snapshot = store.commit_all(f"guard {stamp}: chụp") or store.head()
    except GitError as exc:
        report.git_error = str(exc)

    # 2. file nhân cách
    for name in PERSONA:
        src, dst = settings.persona_dir / name, ws / name
        want = _sha(src)
        if want is None:
            if dst.exists() or dst.is_symlink():
                quarantine.take(dst)  # agent tự tạo file nhân cách mà chủ không có
            persona_state.pop(name, None)
            continue
        if dst.is_dir() and not dst.is_symlink():
            quarantine.take(dst)
        if persona_state.get(name) != want:
            _write_readonly(dst, src.read_bytes())
            persona_state[name] = want
            report.applied.append(name)
        elif _sha(dst) != want:
            if report.git_error and (dst.exists() or dst.is_symlink()):
                quarantine.take(dst)  # không chụp được git: giữ bản bị sửa làm bằng chứng
            _write_readonly(dst, src.read_bytes())
            report.restored.append(name)
        elif stat.S_IMODE(dst.stat().st_mode) != PERSONA_MODE:
            os.chmod(dst, PERSONA_MODE)

    # 3. skills/ rỗng + chỉ đọc; quét lại file git lạ (có thể vừa xuất hiện)
    skills = ws / "skills"
    if skills.is_symlink() or (skills.exists() and not skills.is_dir()):
        quarantine.take(skills)
    skills.mkdir(exist_ok=True)
    for entry in sorted(skills.iterdir()):
        quarantine.take(entry)
    os.chmod(skills, SKILLS_MODE)
    _quarantine_forbidden(ws, quarantine)

    report.quarantined = quarantine.moved
    if quarantine.moved:
        report.quarantine_dir = quarantine.dir
    tags = [f"{label} {', '.join(items)}" for label, items in
            ((RESTORED_TAG, report.restored), ("áp dụng", report.applied), (QUARANTINED_TAG, report.quarantined))
            if items]
    last = prev
    if not report.git_error:
        try:
            if tags:
                store.commit_all(f"guard {stamp}: " + "; ".join(tags))
            last = store.head()
            # 4. bộ nhớ: so tới commit CUỐI (thay đổi lọt vào commit thứ hai cũng được báo); lần đầu chỉ lấy mốc
            if prev and last and prev != last:
                report.memory_changes = [(st, p) for st, p in store.changed(prev, last) if is_memory_path(p)]
                if report.memory_changes:
                    report.memory_diff = _short_diff(store.diff(prev, last, ("MEMORY.md", "memory")))
        except GitError as exc:
            report.git_error, last = str(exc), prev  # giữ mốc cũ: lần sau so lại từ đó

    _save_state(state_path, {"persona": persona_state, "last_commit": last, "last_run": now.isoformat()})
    return report


def deliver_alert(settings: Settings, alert: str | None, send: Callable[[str], None]) -> bool:
    """Gửi cảnh báo kèm các cảnh báo trước còn nằm chờ. Gửi lỗi → lưu lại (600) để lần chạy sau gửi bù, ném lại lỗi.
    Trả True nếu có gửi."""
    settings.guard_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    pending = settings.guard_dir / "pending-alert.txt"
    with open(settings.guard_dir / "alert.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            old = pending.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            old = ""
        text = "\n\n".join(part for part in (old, (alert or "").strip()) if part)
        if not text:
            return False
        if old and alert:
            text = "(gửi bù cảnh báo trước)\n" + text
        try:
            send(text)
        except BaseException:
            tmp = pending.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text[-20000:])  # giới hạn: phần mới nhất
            os.replace(tmp, pending)
            raise
        pending.unlink(missing_ok=True)
        return True
