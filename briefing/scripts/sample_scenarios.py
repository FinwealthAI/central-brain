"""Chạy các kịch bản kiểm thử trên DỮ LIỆU MẪU (scripts/sample_data.py) với server MCP giả trong tiến trình, ghi kết quả
ra file để so hai bản mã (vd origin/main và nhánh đang làm). Không gọi mạng, không LLM, không gửi gì ra Gateway.

  python scripts/sample_scenarios.py --repo /đường/dẫn/central-brain --data /tmp/cb-sample --out /tmp/kq-nhanh
  diff -r /tmp/kq-main /tmp/kq-nhanh

--repo: bản mã cần chạy (đọc briefing/brain_briefing, briefing/sources.toml, config/openclaw.json của bản đó).
--data: thư mục dữ liệu mẫu; được CHÉP sang thư mục tạm trước khi chạy (kịch bản ghi trạng thái nhắc chủ động).

Kịch bản (mỗi kịch bản một file trong --out):
  settings.json     nạp Settings + sources.toml từ các biến thể .env (bí danh, token finwealth tên mới/cũ)
  write_tools.json  tool ghi được mở: write_tools trong sources.toml, toolFilter.include trong openclaw.json (cần node)
  briefing.txt      bản tin sáng / tổng kết tuần dựng KHÔNG LLM: kết quả từng bước sources.toml, đã đổi bí danh → tên
  check_tokens.txt  brain-briefing check-tokens trên các server giả (có tool ghi set_insurance / propose_insurance_claim)
  proactive_list.txt  `proactive --list` với / không cấu hình riêng (TRADE_DIRECTIVE_INVESTOR, PROACTIVE_CASH_CHATS)
  proactive_run.json  các lượt nhắc chủ động ở thời điểm cố định: tin gửi, tool đã gọi, trạng thái cuối
  stores.json       kho phone (phone.sqlite) và hàng đợi lời nhắc (remind.sqlite)
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
FAKE_BASE_DIR = "/srv/cb/central-brain"  # CENTRAL_BRAIN_DIR giả: đường dẫn mặc định của bảng bí danh dựa vào đây
OLD_TOKEN = "fake-old-name-" + "o" * 32  # giá trị đặt ở tên cũ FINWEALTH_MCP_TOKEN


@contextlib.contextmanager
def environ(env: dict[str, str]):
    """Đặt os.environ đúng bằng env (một số hàm đọc thẳng os.environ), trả lại như cũ khi xong."""
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def copy_data(src: Path) -> Path:
    dst = Path(tempfile.mkdtemp(prefix="cb-run-")) / "data-mau"
    shutil.copytree(src, dst)
    env = dst / "sample.env"
    env.write_text(env.read_text(encoding="utf-8").replace(str(src), str(dst)), encoding="utf-8")
    return dst


def node_eval_json5(path: Path) -> dict | None:
    """openclaw.json là JSON5 (khoá không nháy, dấu phẩy cuối): đọc bằng node như một biểu thức JS. Không có node → None."""
    node = shutil.which("node")
    if not node:
        return None
    script = ("const fs=require('fs');const t=fs.readFileSync(process.argv[1],'utf8');"
              "process.stdout.write(JSON.stringify(new Function('return ('+t+')')()))")
    out = subprocess.run([node, "-e", script, str(path)], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(out.stdout)


class Runner:
    def __init__(self, repo: Path, data: Path, out: Path) -> None:
        self.repo, self.data, self.out = repo, data, out
        sys.path[:0] = [str(repo / "briefing"), str(HERE)]
        from brain_briefing.settings import parse_env_file

        self.base_env = parse_env_file(data / "sample.env")[0]
        self.base_env |= {"CENTRAL_BRAIN_DIR": FAKE_BASE_DIR, "BRIEFING_SOURCES": str(repo / "briefing" / "sources.toml"),
                          "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        self.base_date = date.fromisoformat(json.loads((data / "mcp" / "comm-radar.json").read_text())["base_date"])

    def norm(self, text: str) -> str:
        return text.replace(str(self.data), "<DATA>").replace(str(self.repo), "<REPO>")

    def write(self, name: str, content) -> None:
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=1, sort_keys=True)
        (self.out / name).write_text(self.norm(text) + "\n", encoding="utf-8")

    def connector(self, log: list | None = None):
        import fake_mcp

        return fake_mcp.inproc_connector(fake_mcp.load_servers(self.data / "mcp", log))

    # ------------------------------------------------------------------ biến thể .env
    def env_variants(self) -> dict[str, dict[str, str]]:
        b = self.base_env
        no_fw = {k: v for k, v in b.items() if k != "FINWEALTH_VN_MCP_TOKEN"}
        return {
            "mau": b,
            "finwealth_chi_ten_cu": no_fw | {"FINWEALTH_MCP_TOKEN": OLD_TOKEN},
            "finwealth_ca_hai_ten": b | {"FINWEALTH_MCP_TOKEN": OLD_TOKEN},
            "finwealth_khong_dat": no_fw,
            "bi_danh_systemd_va_env": b | {"CENTRAL_BRAIN_ALIASES": str(self.data / "aliases-systemd.yaml")},
            "bi_danh_khong_dat": {k: v for k, v in b.items() if k != "BRAIN_ALIASES_FILE"},
        }

    def settings(self) -> None:
        from brain_briefing import sources
        from brain_briefing.settings import Settings

        token_names = {self.base_env["FINWEALTH_VN_MCP_TOKEN"]: "giá trị FINWEALTH_VN_MCP_TOKEN",
                       OLD_TOKEN: "giá trị FINWEALTH_MCP_TOKEN (tên cũ)", "": "(trống)"}
        result = {}
        for name, env in self.env_variants().items():
            s = Settings.from_env(env)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                servers, _ = sources.load(self.repo / "briefing" / "sources.toml", env)
            fw = servers["finwealth"]
            result[name] = {
                "aliases_file": str(s.aliases_file),
                "finwealth_configured": fw.configured,
                "finwealth_token": token_names.get(fw.token, "khác"),
                "configured_servers": sorted(n for n, sv in servers.items() if sv.configured),
                "stderr": err.getvalue().strip(),
            }
        self.write("settings.json", result)

    # ------------------------------------------------------------------ tool ghi
    def write_tools(self) -> None:
        from brain_briefing import sources
        from brain_briefing.mcpcall import WRITE_NAME

        servers, _ = sources.load(self.repo / "briefing" / "sources.toml", {})
        out: dict = {"sources.toml": {n: sorted(s.write_tools) for n, s in servers.items() if s.write_tools}}
        try:
            cfg = node_eval_json5(self.repo / "config" / "openclaw.json")
        except (subprocess.SubprocessError, ValueError) as exc:
            cfg, out["openclaw.json"] = None, f"không đọc được: {exc}"
        if cfg is not None:
            mcp = (cfg.get("mcp") or {}).get("servers") or {}
            out["openclaw.json"] = {
                n: {"auth": srv.get("headers", {}).get("Authorization"),
                    "write_include": sorted(t for t in srv.get("toolFilter", {}).get("include", []) if WRITE_NAME.match(t))}
                for n, srv in mcp.items()}
            out["controlUi.allowedOrigins"] = cfg.get("gateway", {}).get("controlUi", {}).get("allowedOrigins")
        self.write("write_tools.json", out)

    # ------------------------------------------------------------------ bản tin không LLM
    def briefing(self) -> None:
        import anyio
        from brain_briefing import main as cli, mcpcall, sources
        from brain_briefing.settings import Settings

        parts = []
        variants = {"mau+CENTRAL_BRAIN_ALIASES": self.base_env | {"CENTRAL_BRAIN_ALIASES": str(self.data / "aliases.yaml")},
                    "finwealth_chi_ten_cu": self.env_variants()["finwealth_chi_ten_cu"]
                    | {"CENTRAL_BRAIN_ALIASES": str(self.data / "aliases.yaml")}}
        for vname, env in variants.items():
            settings = Settings.from_env(env)
            err = io.StringIO()
            with environ(env), contextlib.redirect_stderr(err):
                servers, briefs = sources.load(settings.sources, env)
                for kind in ("morning", "weekly"):
                    outcomes = anyio.run(lambda: mcpcall.run_steps(servers, briefs[kind], connect=self.connector()))
                    lines = [f"===== {vname} · {kind}"]
                    for o in outcomes:
                        body = o.text if o.ok else f"⚠ lỗi: {o.error}"
                        body = json.dumps(json.loads(body), ensure_ascii=False, sort_keys=True) if o.ok and \
                            body.lstrip().startswith("{") else body
                        lines.append(f"## {o.step.title} [{o.step.server}.{o.step.tool}]\n{body}")
                    parts.append(cli._to_names(settings, "\n".join(lines)))
            if err.getvalue().strip():
                parts.append(f"(stderr {vname}) " + err.getvalue().strip())
        self.write("briefing.txt", "\n\n".join(parts))

    # ------------------------------------------------------------------ check-tokens
    def check_tokens(self) -> None:
        import anyio
        from brain_briefing import main as cli, mcpcall
        from brain_briefing.settings import Settings

        env = self.base_env
        settings = Settings.from_env(env)
        saved = mcpcall.http_connect
        mcpcall.http_connect = self.connector()
        out, err = io.StringIO(), io.StringIO()
        try:
            with environ(env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = anyio.run(cli._check_tokens, settings, ["comm-radar"])
        finally:
            mcpcall.http_connect = saved
        self.write("check_tokens.txt", out.getvalue() + f"(mã thoát {code})\n" + err.getvalue())

    # ------------------------------------------------------------------ nhắc chủ động
    def proactive_envs(self) -> dict[str, dict[str, str]]:
        b = self.base_env | {"CENTRAL_BRAIN_ALIASES": str(self.data / "aliases.yaml")}
        return {"cau_hinh_rieng": b,
                "khong_cau_hinh_rieng": {k: v for k, v in b.items()
                                         if k not in ("TRADE_DIRECTIVE_INVESTOR", "PROACTIVE_CASH_CHATS")}}

    def proactive_list(self) -> None:
        parts = []
        for name, env in self.proactive_envs().items():
            with environ(env):
                from brain_briefing import proactive
                parts.append(f"===== {name}\n{proactive.describe()}")
            # cùng lệnh qua CLI thật (--env-file), để thấy đường nạp .env của main()
            env_file = self.data / f"{name}.env"
            env_file.write_text("".join(f"{k}={v}\n" for k, v in env.items()
                                        if k not in ("PATH", "CENTRAL_BRAIN_DIR", "BRIEFING_SOURCES")), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-m", "brain_briefing", "--env-file", str(env_file), "proactive",
                                   "--list"], capture_output=True, text=True, timeout=120,
                                  env={"PATH": env["PATH"], "PYTHONPATH": os.pathsep.join(sys.path[:2] + [
                                      os.environ.get("PYTHONPATH", "")]), "CENTRAL_BRAIN_DIR": FAKE_BASE_DIR})
            parts.append(f"----- CLI {name} (mã thoát {proc.returncode})\n{proc.stdout}{proc.stderr}")
        self.write("proactive_list.txt", "\n".join(parts))

    def times(self) -> dict[str, list[datetime]]:
        d = self.base_date
        at = lambda off, h, m=0: datetime.combine(d + timedelta(days=off), time(h, m), tzinfo=TZ)  # noqa: E731
        first = d.replace(day=1)
        while first.weekday() >= 5:
            first += timedelta(days=1)
        return {
            "dau_thang": [datetime.combine(first, time(8, 45), tzinfo=TZ)],
            "ngay_goc": [at(0, 9, 30), at(0, 12, 15), at(0, 15, 20), at(0, 16, 30), at(0, 21, 10), at(0, 22, 30),
                         at(1, 7, 5)],
        }

    def proactive_run(self) -> None:
        import anyio
        from brain_briefing import main as cli, sources
        from brain_briefing.settings import Settings

        result: dict = {}
        state_seed = (self.data / "notify" / "proactive.json").read_text(encoding="utf-8")
        for ename, env in self.proactive_envs().items():
            for seq, moments in self.times().items():
                notify = Path(tempfile.mkdtemp(prefix="cb-notify-"))
                (notify / "proactive.json").write_text(state_seed, encoding="utf-8")
                env2 = env | {"CENTRAL_BRAIN_NOTIFY_DIR": str(notify)}
                settings = Settings.from_env(env2)
                runs = []
                with environ(env2):
                    from brain_briefing import proactive
                    servers, _ = sources.load(settings.sources, env2)
                    policy = proactive.Policy.from_env(env2)
                    for now in moments:
                        log: list = []
                        sent: list = []

                        async def send(text, title, _sent=sent):
                            _sent.append({"title": title, "text": text})

                        err = io.StringIO()
                        with contextlib.redirect_stderr(err):
                            n = anyio.run(lambda: proactive.run(servers, settings, now, policy,
                                                                lambda t: cli._to_names(settings, t),
                                                                connect=self.connector(log), send=send))
                        runs.append({"now": now.isoformat(), "sent": n, "messages": sent,
                                     "calls": sorted({f"{s}.{t} {json.dumps(a, ensure_ascii=False, sort_keys=True)}"
                                                      for s, t, a in log}),
                                     "stderr": sorted(set(err.getvalue().strip().splitlines()))})
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                        anyio.run(lambda: proactive.run(servers, settings, moments[0], policy,
                                                        lambda t: cli._to_names(settings, t),
                                                        connect=self.connector(), dry_run=True))
                state = json.loads((notify / "proactive.json").read_text(encoding="utf-8"))
                result[f"{ename}/{seq}"] = {"runs": runs, "final_state": state,
                                            "dry_run_first_moment": out.getvalue().splitlines()}
                shutil.rmtree(notify, ignore_errors=True)
        self.write("proactive_run.json", result)

    # ------------------------------------------------------------------ kho phone / lời nhắc
    def stores(self) -> None:
        out: dict = {}
        phone_db = self.data / "phone" / "phone.sqlite"
        with contextlib.closing(sqlite3.connect(phone_db)) as db:
            out["phone.sqlite"] = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
                                   for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"
                                                          " ORDER BY name")}
        try:
            from brain_briefing import phone
        except ImportError as exc:
            out["phone.agenda"] = f"không nạp được phone.py: thiếu {exc.name}"
        else:
            now = datetime.combine(self.base_date, time(9, 30), tzinfo=TZ)
            out["phone.agenda"] = phone.agenda(phone.Store(phone_db), phone.GoogleCalendar(()), now, 7)
            out["phone.health_message"] = phone.health_message(phone.Store(phone_db), now)
        from brain_briefing import remind

        q = remind.Queue(self.data / "phone" / "remind.sqlite")
        now = datetime.combine(self.base_date, time(9, 30), tzinfo=TZ)
        out["remind.due"] = [r["key"] for r in q.due(now)]
        out["remind.alerted_at"] = q.get_meta("alerted_at")
        self.write("stores.json", out)


SCENARIOS = ("settings", "write_tools", "briefing", "check_tokens", "proactive_list", "proactive_run", "stores")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--repo", type=Path, default=HERE.parents[1], help="bản mã central-brain cần chạy")
    ap.add_argument("--data", type=Path, required=True, help="thư mục dữ liệu mẫu (sample_data.py --out)")
    ap.add_argument("--out", type=Path, required=True, help="thư mục ghi kết quả")
    ap.add_argument("--only", action="append", choices=SCENARIOS, help="chỉ chạy kịch bản này (lặp lại được)")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    data = copy_data(args.data.resolve())
    runner = Runner(args.repo.resolve(), data, args.out)
    failed = 0
    for name in args.only or SCENARIOS:
        try:
            getattr(runner, name)()
        except Exception as exc:  # noqa: BLE001 — một kịch bản hỏng không chặn kịch bản khác; ghi lại để so
            failed += 1
            runner.write(f"{name}.ERROR.txt", f"{type(exc).__name__}: {exc}")
    shutil.rmtree(data.parent, ignore_errors=True)
    print(f"xong: {args.out} ({failed} kịch bản lỗi)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
