from pathlib import Path

from test_durability import child


def test_nothing_connects_when_telemetry_is_off(tmp_path: Path) -> None:
    done = child("telemetry-off", tmp_path / "flow.db")
    assert "TRIED []" in done.stdout, done.stdout[-500:] + done.stderr[-2000:]


def test_the_check_would_notice_telemetry(tmp_path: Path) -> None:
    done = child("telemetry-on", tmp_path / "flow.db")
    assert "crewai.com" in done.stdout.split("TRIED")[-1], done.stdout[-500:] + done.stderr[-2000:]
