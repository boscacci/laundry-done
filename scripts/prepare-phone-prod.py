#!/usr/bin/env python
"""Prepare the approved production stack and the worker's restricted identity."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys

import boto3

ROOT = Path(__file__).resolve().parents[1]
PROD = ROOT / "infra/phone-alerts-prod"


def run(*cmd, **kwargs):
    return subprocess.run(cmd, check=True, **kwargs)


def output(stack, key):
    return subprocess.check_output(
        ["tofu", f"-chdir={stack}", "output", "-raw", key], text=True
    ).strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cloud-hash", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    env = dict(os.environ)
    folder = ROOT / "data/phone-identity-prod"
    run(
        "scripts/prepare-phone-identity.sh",
        env=dict(env, LAUNDRY_PHONE_ENV="prod", LAUNDRY_IDENTITY_DIR=str(folder)),
    )
    dev = ROOT / "infra/phone-alerts"
    source = output(dev, "source_number")
    # Discover the same registered caller ID in the shared Connect instance.
    connect = boto3.client("connect", region_name="us-west-2")
    alias = (
        "personal-alerts-"
        + boto3.client("sts", region_name="us-west-2").get_caller_identity()["Account"]
    )
    instances = [
        i
        for page in connect.get_paginator("list_instances").paginate()
        for i in page["InstanceSummaryList"]
        if i["InstanceAlias"] == alias and i["InstanceStatus"] == "ACTIVE"
    ]
    if len(instances) != 1:
        raise ValueError("Expected one active shared Connect instance")
    numbers = connect.get_paginator("list_phone_numbers_v2").paginate(
        TargetArn=instances[0]["Arn"]
    )
    if (
        sum(
            n["PhoneNumber"] == source
            for page in numbers
            for n in page["ListPhoneNumbersSummaryList"]
        )
        != 1
    ):
        raise ValueError(
            "Shared originating number is not registered on the expected instance"
        )
    archive = ROOT / f"outputs/releases/{args.commit}.zip"
    env.update(
        TF_VAR_source_number=source,
        TF_VAR_certificate_bundle=(folder / "ca.pem").read_text(),
        TF_VAR_dispatcher_zip=str(archive),
        TF_VAR_calls_enabled="true",
    )
    # A saved plan contains the source number. Keep it private and remove it after use.
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        plan = str(Path(tmp) / "phone.plan")
        run("tofu", f"-chdir={PROD}", "init", "-input=false", stdout=subprocess.DEVNULL)
        run(
            "tofu",
            f"-chdir={PROD}",
            "plan",
            "-input=false",
            f"-out={plan}",
            env=env,
            stdout=subprocess.DEVNULL,
        )
        doc = json.loads(
            subprocess.check_output(["tofu", f"-chdir={PROD}", "show", "-json", plan])
        )
        for item in doc["resource_changes"]:
            if "delete" in item["change"]["actions"]:
                raise ValueError(
                    "Production plan would delete or replace " + item["address"]
                )
        run(
            "tofu",
            f"-chdir={PROD}",
            "apply",
            "-input=false",
            plan,
            env=env,
            stdout=subprocess.DEVNULL,
        )
    run(
        sys.executable,
        "scripts/phone-artifacts.py",
        "configure",
        "--approved-hash",
        args.cloud_hash,
    )
    fn = boto3.client("lambda", region_name="us-west-2").get_function_configuration(
        FunctionName="personal-phone-alerts-prod"
    )
    if (
        base64.b64decode(fn["CodeSha256"])
        != hashlib.sha256(archive.read_bytes()).digest()
    ):
        raise ValueError("Deployed dispatcher digest mismatch")
    worker = folder / "worker"
    worker.mkdir(mode=0o700, exist_ok=True)
    for name in ("worker.key", "worker.pem"):
        dest = worker / name
        dest.write_bytes((folder / name).read_bytes())
        dest.chmod(0o600)
    config = worker / "config"
    config.write_text(
        "[default]\nregion = us-west-2\ncredential_process = /usr/local/bin/aws_signing_helper credential-process --certificate /credentials/worker.pem --private-key /credentials/worker.key --trust-anchor-arn "
        + output(PROD, "trust_anchor_arn")
        + " --profile-arn "
        + output(PROD, "profile_arn")
        + " --role-arn "
        + output(PROD, "role_arn")
        + "\n"
    )
    config.chmod(0o600)
    run(
        "docker",
        "run",
        "--rm",
        "--user",
        "0",
        "--network",
        "none",
        "--mount",
        f"type=bind,src={worker},dst=/worker",
        "--entrypoint",
        "sh",
        args.image,
        "-ec",
        "chgrp 10001 /worker /worker/worker.key /worker/worker.pem /worker/config && chmod 750 /worker && chmod 640 /worker/worker.key /worker/worker.pem /worker/config",
    )


if __name__ == "__main__":
    main()
