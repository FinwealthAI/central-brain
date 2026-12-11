"""Lịch sử workspace của agent bằng git, với thư mục .git NẰM NGOÀI workspace (agent không với tới được).

Lý do: agent ghi được mọi file trong workspace. Nếu .git ở trong, agent (bị prompt injection) có thể sửa .git/config
(core.fsmonitor, hook, textconv…) → lệnh git của guard/bản tin chạy mã tuỳ ý. Ở đây git dir ở data/workspace.git,
cấu hình hệ thống/toàn cục bị tắt, diff luôn ép dạng văn bản (.gitattributes của agent không giấu được nội dung).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


class GitError(RuntimeError):
    pass


@dataclass(frozen=True)
class GitStore:
    git_dir: Path
    work_tree: Path

    def _env(self) -> dict[str, str]:
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.git_dir),  # không đọc ~/.gitconfig
            "LC_ALL": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
        }

    def run(self, *args: str, check: bool = True, index: Path | None = None) -> str:
        cmd = ["git", f"--git-dir={self.git_dir}", f"--work-tree={self.work_tree}",
               "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.quotepath=false",
               "-c", "core.attributesFile=/dev/null",
               # chỉ chụp trên Linux, không bao giờ checkout ra NTFS/HFS: tắt để tên như "GIT~1", ".git." (agent tạo
               # được) không làm `git add` lỗi; biến thể hoa/thường của .git thì guard cách ly trước
               "-c", "core.protectNTFS=false", "-c", "core.protectHFS=false",
               "-c", "user.name=central-brain",
               "-c", "user.email=guard@localhost", "-c", "commit.gpgSign=false", *args]
        env = self._env() if index is None else {**self._env(), "GIT_INDEX_FILE": str(index)}
        proc = subprocess.run(cmd, cwd=self.work_tree, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60, check=False)
        if check and proc.returncode != 0:
            raise GitError(f"git {args[0]}: {proc.stderr.strip()[:300]}")
        return proc.stdout

    @property
    def exists(self) -> bool:
        return (self.git_dir / "HEAD").is_file()

    def init(self) -> None:
        self.git_dir.parent.mkdir(parents=True, exist_ok=True)
        if not self.exists:
            subprocess.run(["git", "init", "-q", "--bare", str(self.git_dir)], env=self._env(), check=True,
                           capture_output=True, timeout=60)
            # bare + work-tree tường minh: không có .git nào trong workspace
            self.run("config", "core.bare", "false")
        os.chmod(self.git_dir, 0o700)

    def head(self) -> str | None:
        out = self.run("rev-parse", "--verify", "-q", "HEAD", check=False).strip()
        return out or None

    def commit_all(self, message: str) -> str | None:
        """Chụp TOÀN BỘ workspace (kể cả file agent tự thêm vào .gitignore: -f). Trả commit mới, None nếu không đổi."""
        self.run("add", "-A", "-f", "--", ".")
        if self.head() and not self.run("diff", "--cached", "--name-only").strip():
            return None
        if not self.head() and not self.run("ls-files").strip():
            return None
        self.run("commit", "-q", "--no-verify", "-m", message)
        return self.head()

    def worktree_tree(self) -> str:
        """Cây (tree) của workspace HIỆN TẠI, chụp qua index tạm: không commit, không đổi HEAD/index thật
        (chỉ thêm object rời vào kho, git gc tự dọn). Dùng cho xem thử báo cáo."""
        fd, name = tempfile.mkstemp(prefix="index-preview-", dir=self.git_dir)
        os.close(fd)
        index = Path(name)
        index.unlink()  # git cần tự tạo index
        try:
            if self.head():
                self.run("read-tree", "HEAD", index=index)
            self.run("add", "-A", "-f", "--", ".", index=index)
            return self.run("write-tree", index=index).strip()
        finally:
            index.unlink(missing_ok=True)

    def changed(self, base: str | None, head: str = "HEAD") -> list[tuple[str, str]]:
        """[(trạng thái A/M/D/R…, đường dẫn)] giữa base (None = cây rỗng) và head."""
        out = self.run("diff", "--no-renames", "--name-status", "-z", base or EMPTY_TREE, head)
        parts = out.split("\0")
        return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2) if parts[i]]

    def diff(self, base: str | None, head: str = "HEAD", paths: tuple[str, ...] = ()) -> str:
        return self.run("diff", "--text", "--no-ext-diff", "--no-textconv", "--no-color", "--unified=1",
                        base or EMPTY_TREE, head, "--", *paths)

    def base_before(self, since: str) -> str | None:
        """Commit cuối cùng TRƯỚC mốc `since` (vd '7 days ago'); None nếu lịch sử ngắn hơn mốc đó."""
        out = self.run("rev-list", "-1", f"--before={since}", "HEAD", check=False).strip()
        return out or None

    def log_subjects(self, since: str) -> list[str]:
        if not self.head():
            return []
        return [s for s in self.run("log", f"--since={since}", "--format=%s", check=False).splitlines() if s]

    def log_count(self, since: str) -> int:
        out = self.run("rev-list", "--count", f"--since={since}", "HEAD", check=False).strip()
        return int(out) if out.isdigit() else 0
