#!/usr/bin/env python
"""Bind the deployed dev dispatcher, flow, and private recordings to a release."""

import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[1]
REGION = "us-west-2"


def verified(data, digest):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Cloud release artifact digest mismatch")
    return data


def outputs(stack):
    raw = subprocess.check_output(
        ["tofu", f"-chdir={ROOT}/infra/{stack}", "output", "-json"]
    )
    return {key: item["value"] for key, item in json.loads(raw).items()}


def flow_actions(content):
    return (
        content["Version"],
        content["StartAction"],
        sorted(content["Actions"], key=lambda a: a["Identifier"]),
    )


def immutable_object(s3, bucket, key, data, content_type):
    digest = hashlib.sha256(data).hexdigest()
    try:
        result = s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            Metadata={"sha256": digest},
            IfNoneMatch="*",
        )
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
            raise
        result = s3.get_object(Bucket=bucket, Key=key)
        verified(result["Body"].read(), digest)
    return {"key": key, "version": result["VersionId"], "sha256": digest}


def seal(commit, release, s3):
    dev = outputs("phone-alerts")
    bucket = dev["audio_bucket"]
    cfg = boto3.client("lambda", region_name=REGION).get_function_configuration(
        FunctionName="personal-phone-alerts-dev"
    )
    archive = (ROOT / "outputs/phone-dispatcher.zip").read_bytes()
    digest = base64.b64decode(cfg["CodeSha256"]).hex()
    verified(archive, digest)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        names = {"handler.py", "dispatcher.py", "messages.json"}
        if set(z.namelist()) != names:
            raise ValueError("Unexpected files in dispatcher release")
        for name in names:
            if z.read(name) != (ROOT / "services/phone_alerts" / name).read_bytes():
                raise ValueError("Dispatcher differs from release source")
    env = cfg["Environment"]["Variables"]
    template = (ROOT / "infra/phone-alerts/outbound-flow.json.tftpl").read_bytes()
    expected = json.loads(
        template.decode().replace("${lambda_arn}", cfg["FunctionArn"])
    )
    flow = boto3.client("connect", region_name=REGION).describe_contact_flow(
        InstanceId=env["INSTANCE_ID"], ContactFlowId=env["FLOW_ID"]
    )["ContactFlow"]
    if flow_actions(json.loads(flow["Content"])) != flow_actions(expected):
        raise ValueError("Dev flow differs from release template")
    audio = []
    for record in json.loads((ROOT / "outputs/audio/v1/manifest.json").read_text()):
        key = f"laundry/{env['AUDIO_VERSION']}/{record['key']}.wav"
        response = s3.get_object(Bucket=bucket, Key=key)
        verified(response["Body"].read(), record["sha256"])
        audio.append(
            {"key": key, "version": response["VersionId"], "sha256": record["sha256"]}
        )
    if len(audio) != 12 or {a["key"].split("/")[-1][:-4] for a in audio} != set(
        json.loads((ROOT / "services/phone_alerts/messages.json").read_text())[
            "messages"
        ]
    ):
        raise ValueError("Incomplete recording library")
    manifest = {
        "commit": commit,
        "image": release["image"],
        "bucket": bucket,
        "audio": audio,
        "dispatcher": immutable_object(
            s3, bucket, f"releases/{digest}/dispatcher.zip", archive, "application/zip"
        ),
        "flow_sha256": hashlib.sha256(template).hexdigest(),
    }
    body = json.dumps(manifest, sort_keys=True).encode()
    ref = immutable_object(
        s3, bucket, f"releases/{commit}/phone.json", body, "application/json"
    )
    (ROOT / f"outputs/releases/{commit}.phone.json").write_text(
        json.dumps(dict(ref, bucket=bucket)) + "\n"
    )


def fetch(s3, bucket, ref):
    response = s3.get_object(Bucket=bucket, Key=ref["key"], VersionId=ref["version"])
    return verified(response["Body"].read(), ref["sha256"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["seal", "stage", "configure", "record-approval"]
    )
    parser.add_argument("--approved-hash")
    parser.add_argument("--approval-file", type=Path)
    args = parser.parse_args()
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    release = json.loads((ROOT / f"outputs/releases/{commit}.json").read_text())
    if release["commit"] != commit or release["smoke"] != "passed":
        raise ValueError("Dev release record required")
    s3 = boto3.client("s3", region_name=REGION)
    if args.action == "seal":
        seal(commit, release, s3)
        return
    ref = json.loads((ROOT / f"outputs/releases/{commit}.phone.json").read_text())
    if ref["sha256"] != args.approved_hash:
        raise ValueError("Approval must cover cloud artifacts")
    manifest = json.loads(fetch(s3, ref["bucket"], ref))
    if manifest["commit"] != commit or manifest["image"] != release["image"]:
        raise ValueError("Cloud release differs from relay release")
    verified(
        (ROOT / "infra/phone-alerts/outbound-flow.json.tftpl").read_bytes(),
        manifest["flow_sha256"],
    )
    if args.action == "record-approval":
        record = json.loads(args.approval_file.read_text())
        body = json.dumps(record, sort_keys=True).encode()
        approval_id = hashlib.sha256(body).hexdigest()
        immutable_object(
            s3,
            ref["bucket"],
            f"approvals/{commit}/{approval_id}.json",
            body,
            "application/json",
        )
        return
    if args.action == "stage":
        (ROOT / f"outputs/releases/{commit}.zip").write_bytes(
            fetch(s3, ref["bucket"], manifest["dispatcher"])
        )
        return
    prod = outputs("phone-alerts-prod")
    for obj in manifest["audio"]:
        body = fetch(s3, ref["bucket"], obj)
        immutable_object(s3, prod["audio_bucket"], obj["key"], body, "audio/wav")
    secrets = boto3.client("secretsmanager", region_name=REGION)
    source = secrets.get_secret_value(
        SecretId=outputs("phone-alerts")["recipient_secret_arn"]
    )["SecretString"]
    try:
        existing = secrets.get_secret_value(SecretId=prod["recipient_secret_arn"])[
            "SecretString"
        ]
    except secrets.exceptions.ResourceNotFoundException:
        secrets.put_secret_value(
            SecretId=prod["recipient_secret_arn"], SecretString=source
        )
    else:
        if source != existing:
            raise ValueError("Configured production recipient differs")


if __name__ == "__main__":
    main()
