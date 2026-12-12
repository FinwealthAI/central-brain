# central-brain — lệnh thường dùng. Thứ tự lần đầu trên máy chạy:
#   make venv → deploy/install-openclaw.sh → cp .env.example .env (điền, chmod 600) → make init → make check
#   → sudo deploy/install-units.sh --start → make hardening → make egress-test
.PHONY: venv test lint init check tokens hardening dry-digest dry-proactive guard backup egress-test

PY := briefing/.venv/bin/python
# CENTRAL_BRAIN_DIR tường minh: không phụ thuộc nơi cài gói briefing
BIN := CENTRAL_BRAIN_DIR=$(CURDIR) briefing/.venv/bin/brain-briefing

venv:
	python3 -m venv briefing/.venv
	$(PY) -m pip install -q -c briefing/constraints.txt -e 'briefing[dev]' pyflakes

NODE ?= node

test:
	cd briefing && .venv/bin/python -m pytest -q
	cd plugins/alias-guard && $(NODE) --test
	cd masking-proxy && $(NODE) --test

lint:
	$(PY) -m pyflakes briefing/brain_briefing briefing/tests deploy/hardening_check.py deploy/egress.py deploy/stage_data.py deploy/privacy_audit.py deploy/pushrelay.py
	for f in deploy/*.sh; do bash -n "$$f" || exit 1; done
	@if command -v shellcheck >/dev/null; then shellcheck -x deploy/*.sh; else echo "(bỏ qua shellcheck: chưa cài)"; fi

init:
	deploy/init-workspace.sh

# kiểm tĩnh: lint + test + cấu hình (không gọi MCP, không cần dịch vụ đang chạy)
check: lint test
	$(PY) -I deploy/hardening_check.py --no-tokens

tokens:
	$(BIN) --env-file .env check-tokens --expect comm-radar

# đầy đủ: cấu hình + token MCP + dịch vụ đang chạy (systemd, cổng, egress)
hardening:
	$(PY) -I deploy/hardening_check.py --runtime

# xem thử báo cáo cuối ngày (không gửi, không dời mốc)
dry-digest:
	$(BIN) --env-file .env digest --dry-run

# xem thử nhắc chủ động (không gửi, không ghi trạng thái)
dry-proactive:
	$(BIN) --env-file .env proactive --dry-run

guard:
	$(BIN) --env-file .env guard

backup:
	deploy/backup.sh

# thử chặn mạng ra thật (cần sudo): example.com phải BỊ CHẶN, api.telegram.org phải QUA
egress-test:
	deploy/egress-test.sh
