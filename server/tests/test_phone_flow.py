"""Check the deployed Connect graph from answer through acknowledgement or snooze."""

import json
from pathlib import Path

import pytest

FLOW = (
    Path(__file__).resolve().parents[2] / "infra/phone-alerts/outbound-flow.json.tftpl"
)


def flow_actions():
    flow = json.loads(FLOW.read_text())
    return flow["StartAction"], {a["Identifier"]: a for a in flow["Actions"]}


def test_recording_precedes_keypad_menu_without_requiring_input():
    start, actions = flow_actions()
    greeting = actions[start]
    assert greeting["Type"] == "MessageParticipant"
    recording = actions[greeting["Transitions"]["NextAction"]]
    assert recording["Type"] == "MessageParticipant"
    assert recording["Parameters"]["Media"]["Uri"] == "$.Attributes.audio_uri"
    assert (
        actions[recording["Transitions"]["NextAction"]]["Type"] == "GetParticipantInput"
    )
    assert recording["Transitions"]["Errors"][0]["NextAction"] == "failed"


@pytest.mark.parametrize(
    "digit,outcome",
    [("1", "completed"), ("2", "snooze_15m"), ("3", "snooze_1h"), ("4", "snooze_4h")],
)
def test_menu_records_only_the_selected_outcome(digit, outcome):
    _, actions = flow_actions()
    menu = actions[actions["play"]["Transitions"]["NextAction"]]
    prompt = menu["Parameters"]["Text"]
    for choice in ["15 minutes", "1 hour", "4 hours"]:
        assert choice in prompt
    (target,) = [
        c["NextAction"]
        for c in menu["Transitions"]["Conditions"]
        if c["Condition"] == {"Operator": "Equals", "Operands": [digit]}
    ]
    callback = actions[target]
    assert callback["Parameters"]["LambdaInvocationAttributes"]["outcome"] == outcome
    assert (
        actions[callback["Transitions"]["NextAction"]]["Type"]
        == "DisconnectParticipant"
    )


def test_missing_or_invalid_menu_choice_does_not_acknowledge():
    _, actions = flow_actions()
    menu = actions[actions["play"]["Transitions"]["NextAction"]]
    assert {e["ErrorType"] for e in menu["Transitions"]["Errors"]} == {
        "InputTimeLimitExceeded",
        "NoMatchingCondition",
        "NoMatchingError",
    }
    for error in menu["Transitions"]["Errors"]:
        assert (
            actions[error["NextAction"]]["Parameters"]["LambdaInvocationAttributes"][
                "outcome"
            ]
            == "no_answer"
        )
