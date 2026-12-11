"""Canh workspace của agent: chụp lịch sử, giữ file QUY TẮC đúng bản của chủ, cách ly file lạ, báo cáo cuối ngày.

Lớp chặn chính nằm TRƯỚC khi ghi: alias-guard (plugins/alias-guard/policy.mjs) từ chối mọi lần ghi vào file quy tắc,
skills/, cấu hình git. Guard là lưới an toàn phía sau + lịch sử để hoàn tác. Chạy mỗi khi workspace đổi (systemd .path)
+ định kỳ:
  0. .git/.gitattributes/.gitignore/.gitmodules lạ → cách ly TRƯỚC khi chụp: repo lồng làm `git add` lỗi (guard sập)
     hoặc biến thư mục thành gitlink (nội dung memory/ không vào lịch sử, không bị báo);
  1. chụp toàn bộ workspace vào git (git dir NGOÀI workspace) → giữ bằng chứng bản bị sửa. Git lỗi vẫn làm tiếp 2–3;
  2. file nhân cách: bản gốc ở persona/ (ngoài workspace). Chủ sửa persona/ → áp dụng.
     LOCKED (quy tắc: AGENTS, TOOLS, HEARTBEAT, BOOTSTRAP) tự lệch → khôi phục + báo NGAY.
     FREE (tính cách: SOUL, USER, IDENTITY) — agent được tự sửa, không khôi phục, có trong báo cáo cuối ngày;
  3. skills/ trong workspace phải rỗng và chỉ đọc (500) (OpenClaw luôn nạp skill ở đây, không tắt được bằng config);
  4. bộ nhớ / tính cách / ghi chú đổi → KHÔNG báo ngay; `digest` gửi một báo cáo cuối ngày (nguyên văn phần đổi,
     không qua LLM), đánh dấu ⚠ những lần ghi ngay sau khi agent đọc dữ liệu người khác (nhật ký của alias-guard).
Cảnh báo an ninh (khôi phục, cách ly, git lỗi) gửi ngay; gửi lỗi → nằm chờ, lần sau gửi bù (deliver_alert).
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

LOCKED = ("AGENTS.md", "TOOLS.md", "HEARTBEAT.md", "BOOTSTRAP.md")  # quy tắc: lệch → khôi phục
FREE = ("SOUL.md", "USER.md", "IDENTITY.md")  # tính cách: agent tự sửa được, báo cuối ngày
PERSONA = LOCKED + FREE
FORBIDDEN = {".gitattributes", ".gitignore", ".gitmodules", ".git"}
MEMORY_DIFF_CHARS = 1500
DIGEST_DIFF_CHARS = 3500
PERSONA_MODE = 0o400  # file quy tắc: chỉ đọc (không chặn được rename nhưng ghi rõ ý định + guard kiểm)
FREE_MODE = 0o600  # file tính cách: agent sửa được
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


def _write_readonly(dst: Path, data: bytes, mode: int = PERSONA_MODE) -> None:
    # tên tạm NGẪU NHIÊN (O_EXCL): agent không chiếm trước được tên để chặn việc khôi phục
    fd, name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".guard-tmp", dir=dst.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            os.fchmod(fh.fileno(), mode)  # không phụ thuộc umask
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


def _readable_diff(text: str, limit: int) -> str:
    """Diff git → dòng dễ đọc trên App (App vẽ markdown: "-"/"+" đầu dòng thành gạch đầu dòng, dễ hiểu nhầm).
    ➖ = dòng bị xoá, ➕ = dòng thêm; bỏ dòng ngữ cảnh và tiêu đề @@."""
    out: list[str] = []
    for ln in text.splitlines():
        if ln.startswith("diff --git "):
            out.append(f"📄 {ln.rsplit(' b/', 1)[-1]}")
        elif ln.startswith(("index ", "--- ", "+++ ", "new file mode", "deleted file mode", "@@", "\\")):
            continue
        elif ln[:1] in "+-":
            body = ln[1:].strip()
            body = body[2:] if body.startswith(("- ", "* ")) else body
            if body:
                out.append(f"{'➕' if ln[0] == '+' else '➖'} {body}")
    text = "\n".join(out)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _quarantine_forbidden(ws: Path, quarantine: _Quarantine) -> None:
    # không phân biệt hoa/thường: git luôn từ chối đường dẫn ".GIT/…" → `git add` lỗi
    for root, dirs, files in os.walk(ws):
        for name in sorted(n for n in set(dirs + files) if n.lower() in FORBIDDEN):
            quarantine.take(Path(root) / name)
        dirs[:] = [d for d in dirs if d.lower() not in FORBIDDEN]


def is_memory_path(path: str) -> bool:
    """MEMORY.md / memory/… ở gốc workspace HOẶC trong thư mục của agent (main/MEMORY.md — agents.ownership explicit)."""
    parts = path.split("/")
    return parts[-1] == "MEMORY.md" or "memory" in parts[:-1]


def is_free_persona_path(path: str) -> bool:
    parts = path.split("/")
    return len(parts) <= 2 and parts[-1] in FREE


def is_media_path(path: str) -> bool:
    return "media" in path.split("/")[:2]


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

    # 2. file nhân cách: chủ sửa persona/ → áp dụng; file QUY TẮC lệch → khôi phục; file TÍNH CÁCH: agent tự sửa được
    for name in PERSONA:
        locked = name in LOCKED
        src, dst = settings.persona_dir / name, ws / name
        want = _sha(src)
        if want is None:
            if locked and (dst.exists() or dst.is_symlink()):
                quarantine.take(dst)  # agent tự tạo file quy tắc mà chủ không có
            persona_state.pop(name, None)
            continue
        if dst.is_dir() and not dst.is_symlink():
            quarantine.take(dst)
        if persona_state.get(name) != want:
            _write_readonly(dst, src.read_bytes(), PERSONA_MODE if locked else FREE_MODE)
            persona_state[name] = want
            report.applied.append(name)
        elif not locked:
            if dst.is_file() and not dst.is_symlink() and stat.S_IMODE(dst.stat().st_mode) != FREE_MODE:
                os.chmod(dst, FREE_MODE)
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
        except GitError as exc:
            report.git_error, last = str(exc), prev  # giữ mốc cũ

    # mốc báo cáo cuối ngày: lần đầu = commit hiện tại (không báo lại toàn bộ lịch sử)
    digest_from = state.get("digest_from") or last
    _save_state(state_path, {**state, "persona": persona_state, "last_commit": last, "last_run": now.isoformat(),
                             "digest_from": digest_from})
    return report


# ------------------------------------------------------------------------------------------------ báo cáo cuối ngày
def _tainted_paths(log_file: Path | None, since: datetime | None) -> set[str]:
    """Đường dẫn được ghi trong lượt agent đã đọc dữ liệu người khác (nhật ký của alias-guard), từ mốc `since`."""
    if log_file is None:
        return set()
    try:
        lines = log_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    out: set[str] = set()
    for line in lines:
        try:
            rec = json.loads(line)
            at = datetime.fromisoformat(str(rec.get("at", "")).replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            continue
        if since is not None and at <= since:
            continue
        out.update(p for p in rec.get("paths", []) if isinstance(p, str))
    return out


def _digest_text(store: GitStore, base: str, head: str, tainted: set[str], now: datetime,
                 commit: str | None = None) -> str | None:
    """head: commit hoặc tree (xem thử); commit: commit để đọc nhật ký guard (mặc định = head)."""
    changed = [(st, p) for st, p in store.changed(base, head) if not is_media_path(p)]
    mind = [(st, p) for st, p in changed if is_memory_path(p) or is_free_persona_path(p)]
    other = [(st, p) for st, p in changed if (st, p) not in mind]
    log_head = commit or head
    subjects = ([s for s in store.run("log", "--format=%s", f"{base}..{log_head}", check=False).splitlines() if s]
                if log_head != base else [])
    restored = sum(RESTORED_TAG in s for s in subjects)
    quarantined = sum(QUARANTINED_TAG in s for s in subjects)
    if not mind and not other and not restored and not quarantined:
        return None
    lines = [f"📒 Báo cáo cuối ngày · {now:%d/%m/%Y}"]
    if mind:
        lines.append(f"🧠 Bộ nhớ & tính cách ({len(mind)} file):")
        lines += [f"  {st} {p}{' ⚠' if p in tainted else ''}" for st, p in mind]
        diff = _readable_diff(store.diff(base, head, tuple(p for _, p in mind)), DIGEST_DIFF_CHARS)
        if diff:
            lines.append("(➕ thêm · ➖ xoá)\n" + diff)
        if any(p in tainted for _, p in mind):
            lines.append("⚠ = ghi ngay sau khi trợ lý đọc tin của người khác (comm-radar, tin tức). Đọc kỹ: điều gì "
                         "không phải bạn dặn thì nhờ trợ lý xoá, hoặc sửa tay.")
    if other:
        lines.append("📁 File khác: " + ", ".join(f"{st} {p}" for st, p in other[:20])
                     + (f" (+{len(other) - 20})" if len(other) > 20 else ""))
    if restored or quarantined:
        lines.append(f"🛡 Guard: khôi phục file quy tắc {restored} lần, cách ly {quarantined} lần (đã báo ngay lúc đó).")
    lines.append("Lịch sử: git --git-dir=data/workspace.git --work-tree=data/workspace log -p")
    return "\n".join(lines)


def run_digest(settings: Settings, send: Callable[[str], None], now: datetime | None = None,
               tainted_log: Path | None = None, *, dry_run: bool = False) -> str | None:
    """Chụp workspace (guard) rồi gửi báo cáo thay đổi từ mốc lần trước. Gửi lỗi → KHÔNG dời mốc (lần sau gửi gộp).
    Trả nội dung đã gửi (None nếu không có gì).
    dry_run: CHỈ ĐỌC — không chạy guard (không commit/khôi phục/cách ly), không dời mốc; báo cáo tới commit gần nhất."""
    now = now or datetime.now()
    if not dry_run:
        report = run_guard(settings, now)
        if report.git_error:
            raise GitError(report.git_error)
    lock = open(settings.guard_dir / "lock", "w")  # noqa: SIM115
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state_path = settings.guard_dir / "state.json"
        state = _load_state(state_path)
        store = GitStore(settings.workspace_git, settings.workspace)
        commit, base = store.head(), state.get("digest_from")
        head = store.worktree_tree() if dry_run and commit else commit  # xem thử: gồm cả thay đổi chưa chụp
        text = None
        if head and base and head != base:
            since = None
            if state.get("digest_at"):
                try:
                    since = datetime.fromisoformat(state["digest_at"])
                except ValueError:
                    since = None
            text = _digest_text(store, base, head, _tainted_paths(tainted_log, since), now, commit)
        if text:
            send(text)
        if not dry_run:
            _save_state(state_path, {**state, "digest_from": commit or base, "digest_at": now.astimezone().isoformat()})
        return text
    finally:
        lock.close()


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
