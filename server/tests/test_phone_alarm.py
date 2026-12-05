"""The dev alarm must signal promptly and allow sparse AWS metrics to clear."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "phone_alarm", Path(__file__).resolve().parents[2] / "scripts/test-phone-alarm.py"
)
alarm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(alarm)


def run_check(monkeypatch, states):
    elapsed = 0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    logs = SimpleNamespace(
        create_log_stream=lambda **kw: None, put_log_events=lambda **kw: None
    )
    cw = SimpleNamespace(
        describe_alarms=lambda **kw: {"MetricAlarms": [{"StateValue": states(elapsed)}]}
    )
    monkeypatch.setattr(
        alarm.boto3, "client", lambda name, **kw: {"logs": logs, "cloudwatch": cw}[name]
    )
    monkeypatch.setattr(alarm.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(alarm.time, "sleep", sleep)
    alarm.main()
    return elapsed


def test_prompt_alarm_survives_eight_minute_sparse_metric_recovery(monkeypatch):
    assert run_check(monkeypatch, lambda s: "ALARM" if 90 <= s < 480 else "OK") == 480


def test_slow_alarm_entry_still_fails(monkeypatch):
    with pytest.raises(SystemExit):
        run_check(monkeypatch, lambda s: "ALARM" if 240 <= s < 270 else "OK")
