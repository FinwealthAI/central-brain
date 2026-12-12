from pathlib import Path

from brain_briefing.aliases import load_display_map, to_names


def test_display_map_and_reverse(tmp_path: Path):
    p = tmp_path / "aliases.yaml"
    p.write_text('entries:\n  - {alias: KH-A, names: ["Anh Hùng", "Hùng"]}\n'
                 '  - {alias: Boss, names: ["Tài"], display: "anh"}\n  - {alias: TÔI, names: []}\n', encoding="utf-8")
    m = load_display_map(p)
    assert m == {"KH-A": "Anh Hùng", "Boss": "anh"}
    assert to_names("• KH-A nhờ Boss gửi báo cáo (boss khác, KH-AB giữ nguyên)", m) == \
        "• Anh Hùng nhờ anh gửi báo cáo (boss khác, KH-AB giữ nguyên)"
    assert to_names("[SĐT KH-A]", m) == "[SĐT Anh Hùng]"


def test_missing_table_keeps_aliases(tmp_path: Path):
    assert load_display_map(tmp_path / "khong-co.yaml") == {}
    assert load_display_map(None) == {}
    assert to_names("KH-A", {}) == "KH-A"
