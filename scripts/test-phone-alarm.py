#!/usr/bin/env python
"""Exercise the dev call-failure alarm with a labeled, non-dialing log event."""

import json
import time
import uuid

import boto3

REGION = "us-west-2"
ALARM = "personal-phone-alerts-dev-failed-calls"
GROUP = "/aws/lambda/personal-phone-alerts-dev"


def main():
    logs = boto3.client("logs", region_name=REGION)
    cloudwatch = boto3.client("cloudwatch", region_name=REGION)
    alarms = cloudwatch.describe_alarms(AlarmNames=[ALARM])["MetricAlarms"]
    if len(alarms) != 1 or alarms[0]["StateValue"] == "ALARM":
        raise SystemExit("Resolve the existing dev alarm before injecting a test event")
    stream = "alarm-test/" + uuid.uuid4().hex
    logs.create_log_stream(logGroupName=GROUP, logStreamName=stream)
    logs.put_log_events(
        logGroupName=GROUP,
        logStreamName=stream,
        logEvents=[
            {
                "timestamp": int(1000 * time.time()),
                "message": json.dumps(
                    {
                        "event": "call_state",
                        "job_id": "dev-alarm-test",
                        "status": "failed",
                        "attempt": 0,
                        "synthetic": True,
                    }
                ),
            }
        ],
    )
    deadline = time.monotonic() + 180
    seen = False
    while time.monotonic() < deadline:
        alarm = cloudwatch.describe_alarms(AlarmNames=[ALARM])["MetricAlarms"][0]
        if alarm["StateValue"] == "ALARM" and not seen:
            print("Dev failure alarm entered ALARM", flush=True)
            seen = True
            # CloudWatch can retain sparse datapoints for several more periods.
            deadline = time.monotonic() + 600
        if seen and alarm["StateValue"] == "OK":
            print("Dev failure alarm recovered", flush=True)
            return
        time.sleep(10)
    raise SystemExit(
        "Dev failure alarm did not recover"
        if seen
        else "Dev failure alarm did not signal within three minutes"
    )


if __name__ == "__main__":
    main()
