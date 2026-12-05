"""Provider-free tests of shared calling policy and project boundaries."""

import sys
from pathlib import Path
import pytest

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "services" / "phone_alerts")
)
from dispatcher import Dispatcher, MemoryStore


@pytest.fixture
def service():
    calls = []
    store = MemoryStore()
    d = Dispatcher(
        store,
        lambda job, attempt: (
            calls.append((job["id"], attempt, job["message_key"]))
            or "contact-" + str(attempt)
        ),
        {
            "laundry": {
                "principal_id": "ROLE1",
                "daily_limit": 10,
                "messages": ["laundry-01", "laundry-02", "test"],
            }
        },
        clock=lambda: 1000,
    )
    return d, store, calls


def test_same_event_creates_one_call_and_transport_retry_is_idempotent(service):
    d, s, c = service
    a = d.create("laundry", "event", "owner", "laundry-01", "ROLE1")
    b = d.create("laundry", "event", "owner", "laundry-01", "ROLE1")
    assert a["id"] == b["id"] and len(c) == 1


def test_cross_project_and_unapproved_destination_or_asset_are_denied(service):
    d, s, c = service
    for project, recipient, message, principal in [
        ("other", "owner", "test", "ROLE1"),
        ("laundry", "stranger", "test", "ROLE1"),
        ("laundry", "owner", "https://evil", "ROLE1"),
        ("laundry", "owner", "test", "ROLE2"),
    ]:
        with pytest.raises(ValueError):
            d.create(project, "event", recipient, message, principal)
    assert c == []


def test_explicit_test_call_retries_once_after_two_minutes_with_same_clip(service):
    d, s, c = service
    j = d.create("laundry", "event", "owner", "test", "ROLE1")
    d.outcome(j["id"], "contact-1", "no_answer")
    d.tick()
    assert len(c) == 1
    d.clock = lambda: 1121
    d.tick()
    assert c[-1][1:] == (2, "test")
    d.outcome(j["id"], "contact-2", "no_answer")
    d.clock = lambda: 1400
    d.tick()
    assert len(c) == 2 and s.get(j["id"])["status"] == "failed"


def test_completed_playback_is_terminal_even_with_late_disconnect(service):
    d, s, c = service
    j = d.create("laundry", "event", "owner", "test", "ROLE1")
    d.outcome(j["id"], "contact-1", "completed")
    d.outcome(j["id"], "contact-1", "no_answer")
    d.clock = lambda: 1200
    d.tick()
    assert len(c) == 1 and s.get(j["id"])["status"] == "completed"


def test_expired_or_canceled_jobs_never_redial(service):
    d, s, c = service
    j = d.create("laundry", "event", "owner", "test", "ROLE1")
    d.cancel("laundry", "event", "ROLE1")
    d.clock = lambda: 2000
    d.tick()
    assert len(c) == 1 and s.get(j["id"])["status"] == "canceled"


def test_daily_quota_and_unknown_outcome_do_not_dial_indefinitely(service):
    d, s, c = service
    d.projects["laundry"]["daily_limit"] = 1
    j = d.create("laundry", "event", "owner", "test", "ROLE1")
    with pytest.raises(ValueError):
        d.create("laundry", "next", "owner", "test", "ROLE1")
    d.outcome(j["id"], "contact-1", "unknown")
    d.clock = lambda: 1200
    d.tick()
    assert len(c) == 1


def test_cancel_before_delayed_submission_leaves_tombstone(service):
    d, s, c = service
    d.cancel("laundry", "late", "ROLE1")
    result = d.create("laundry", "late", "owner", "test", "ROLE1")
    assert result["status"] == "canceled" and c == []


def test_duplicate_final_no_answer_event_cannot_postpone_retry(service):
    d, s, c = service
    j = d.create("laundry", "event", "owner", "test", "ROLE1")
    d.outcome(j["id"], "contact-1", "no_answer")
    d.clock = lambda: 1100
    d.outcome(j["id"], "contact-1", "no_answer")
    d.clock = lambda: 1121
    d.tick()
    assert len(c) == 2


def test_silent_keypress_timeout_callback_retries_once_without_late_event_regression(
    service, monkeypatch
):
    import handler as cloud

    d, store, calls = service
    job = d.create("laundry", "silent-test", "owner", "test", "ROLE1")
    monkeypatch.setattr(cloud, "engine", lambda: d)
    monkeypatch.setenv("INSTANCE_ID", "instance")

    def callback(contact):
        return cloud.handler(
            {
                "Details": {
                    "ContactData": {
                        "InstanceARN": "arn:aws:connect:us-west-2:123:instance/instance",
                        "ContactId": contact,
                        "Attributes": {"job_id": job["id"]},
                    },
                    "Parameters": {"outcome": "no_answer"},
                }
            },
            None,
        )

    assert callback("contact-1") == {"ok": "true"}
    d.outcome(job["id"], "contact-1", "unknown")
    d.clock = lambda: 1121
    d.tick()
    assert len(calls) == 2
    callback("contact-2")
    d.clock = lambda: 1400
    d.tick()
    assert len(calls) == 2
    assert store.get(job["id"])["status"] == "failed"


@pytest.mark.parametrize(
    "outcome,delay", [("snooze_15m", 900), ("snooze_1h", 3600), ("snooze_4h", 14400)]
)
def test_selected_snooze_is_relative_to_keypress_and_survives_duplicate_events(
    service, outcome, delay
):
    d, store, calls = service
    job = d.create("laundry", "wash", "owner", "laundry-01", "ROLE1", 1800)
    d.clock = lambda: 1010
    d.outcome(job["id"], "contact-1", outcome)
    d.outcome(job["id"], "contact-1", "unknown")
    d.outcome(job["id"], "contact-1", outcome)
    assert store.get(job["id"])["next_at"] == 1010 + delay
    d.clock = lambda: 1009 + delay
    d.tick()
    assert len(calls) == 1
    d.clock = lambda: 1010 + delay
    d.tick()
    assert [call[1] for call in calls] == [1, 2]
    d.outcome(job["id"], "contact-1", "completed")
    d.outcome(job["id"], "contact-2", "completed")
    d.clock = lambda: 90000
    d.tick()
    assert len(calls) == 2 and store.get(job["id"])["status"] == "completed"


def test_unanswered_laundry_backs_off_then_respects_selected_snooze(service):
    d, store, calls = service
    job = d.create("laundry", "wash", "owner", "laundry-02", "ROLE1")
    now = 1000
    for attempt, delay in enumerate([900, 3600, 14400], 1):
        d.outcome(job["id"], f"contact-{attempt}", "no_answer")
        assert store.get(job["id"])["next_at"] == now + delay
        now += delay
        d.clock = lambda: now
        d.tick()
    assert len(calls) == 4
    d.outcome(job["id"], "contact-4", "snooze_15m")
    now += 900
    d.tick()
    d.outcome(job["id"], "contact-5", "no_answer")
    assert store.get(job["id"])["next_at"] == now + 900


def test_connected_hangup_waits_for_keypad_callback_before_redial(service):
    d, store, calls = service
    job = d.create("laundry", "wash", "owner", "laundry-01", "ROLE1")
    d.outcome(job["id"], "contact-1", "disconnected")
    d.clock = lambda: 1100
    d.outcome(job["id"], "contact-1", "disconnected")
    d.tick()
    assert store.get(job["id"])["status"] == "unknown"
    d.clock = lambda: 1120
    d.tick()
    assert store.get(job["id"])["next_at"] == 2020
    d.clock = lambda: 2020
    d.tick()
    assert len(calls) == 2
    d.outcome(job["id"], "contact-2", "disconnected")
    d.outcome(job["id"], "contact-2", "snooze_1h")
    d.clock = lambda: 2150
    d.tick()
    assert store.get(job["id"])["next_at"] == 5620
