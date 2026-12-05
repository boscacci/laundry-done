# Shared phone alerts: development and release

The implementation uses Amazon Connect, private prerecorded audio, an
IAM-authenticated dispatcher, and a transactional local outbox. See PLAN.md for
policy and the real-load acceptance gate. The destination is kept in Secrets
Manager; browser and device payloads cannot choose phone numbers.

## Development

1. `scripts/validate.sh` runs application/provider-policy tests and validates IaC.
2. `scripts/test-container.sh` also runs the native firmware suite in isolation.
3. `conda run -n dell python scripts/generate-audio.py` generates twelve immutable
   clips (ten variations, test, fallback), with hashes and duration checks.
4. Review and commit. `scripts/deploy-phone-dev.sh` provisions the dedicated AWS
   dev stack from that clean commit, with calling disabled, and uploads audio.
5. Set LAUNDRY_REGISTRY to the IaC repository_url output and run
   `scripts/release-dev.sh`. It builds/publishes once, deploys by digest, and runs
   browser smoke checks at http://127.0.0.1:18088/monitor with simulated calls.

Install browser dependencies with `npm ci --prefix tests/browser` and
`tests/browser/node_modules/.bin/playwright install chromium`, or set
PLAYWRIGHT_MODULE and PLAYWRIGHT_CHROMIUM to existing installations.

The first cold test/toolchain build can exceed 90 seconds because it downloads
pinned compilers. Separate builders isolate cleanup from other projects. Normal
application tests take about 50 seconds; do not remove checks to shorten a cold run.

## Recipient and real-call testing

After the number/dispatcher exists, configure the confirmed recipient without
printing it:

```sh
conda run -n dell python scripts/configure-phone-worker.py --existing-destination-ending LAST_FOUR
```

The setup selects exactly one previously configured AWS destination. Pending
End User Messaging verification does not establish Connect authorization; Connect
outbound permissions and actual phone playback must be tested separately.

The certificate bootstrap leaves CA material outside Git. Only the worker leaf
certificate/key/config are mounted into the runtime. Set their ownership to UID
10001 before running the worker; keep CA keys restricted to the operator.
Renew the 90-day worker certificate before expiry and update the mounted leaf
files. Revoking the trust anchor/profile disables future temporary credentials.

Do not enable automatic calling until actual phone tests and detector acceptance
pass. Test calls must be deliberately initiated. Development defaults to a
simulation worker; changing the AWS enable flag does not itself connect dev to it.

## Status and failure recovery

The UI separates packet freshness, activity evidence, session status, and delivery
outcomes. A new alert has 15 minutes to reach the dispatcher. After the first call,
a reminder can run for up to 24 hours. Start, Cancel, Pause, and Resume are
idempotent. Pause, cancellation, and new activity cancel outstanding reminders.

The caller says hello, plays the recording, then offers a keypad menu. Press 1
to acknowledge with no callback, 2 for 15 minutes, 3 for one hour, or 4 for
four hours. Delays start when the service receives the choice. The dispatcher
checks due jobs every minute. Voicemail can record the greeting and message.

For unattended laundry calls, the intervals are 15 minutes, one hour, then four
hours between subsequent calls. Selecting a snooze resets that progression.
The original clip stays with the load. A test call can retry an unanswered
attempt once after two minutes. Ten laundry attempts per UTC day and twenty
across the service bound calling. A transport timeout uses the same attempt
token. A confirmed disconnect allows two minutes for a late keypad callback
before scheduling a missed-call reminder. A missing provider event alone cannot
trigger another attempt.

Inspect CloudWatch Lambda errors and job state independently when the local
service is unavailable. The owner selected dashboard-only operational reporting;
there are no outage emails or operational calls.

## Production and rollback

The dev and production dispatchers have independent state, IAM roles, worker
certificates, job tables, API stages, flows, audio buckets and recipient secrets.
Both use the registered caller ID on the shared Connect instance. Keep the
shared number and its inbound flow in the original state.

Deploy the cloud changes with `scripts/deploy-phone-dev.sh`, then run
`scripts/release-dev.sh` on the same clean commit. After the browser smoke test,
the release records the deployed Lambda archive, flow template hash and exact S3
object versions for all twelve recordings in a versioned manifest. The CloudWatch
dashboard and failed-call alarm use the environment-specific dispatcher name.
Run `scripts/test-phone-alarm.py` under the project's Conda environment to inject
a labeled dev log and verify alarm entry and recovery.

Select the dev-tested default-branch commit with a published annotated release
tag. Record one human approval after manual dev smoke with the tag, image,
cloud_sha256 from the phone manifest reference, production environment, approver,
time, manual_dev_smoke_passed and approval_url. Run `scripts/promote.sh TAG RECORD`.
It verifies both artifact identities, stores the approval in the versioned release
bucket, checks the registry scan, and deploys the sealed dispatcher and recordings.
The script backs up relay SQLite before migration. The existing Arduino continues
using its signed LAN telemetry endpoint. Firmware installation is independent.

Use the private HTTPS listener on port 18448 for production phone controls.
The original dashboard URL redirects to this private listener. The relay uses Gotify
only on the legacy release; the voice worker on the approved release delivers
calls. The production dashboard and cloud alarms surface delivery failures.

Rollback an approved phone release with its exact previously tested tag, cloud
manifest, and image through the same approval gate. Existing jobs retain their
original identity. Keep the first-cutover database backup and previous relay image
until the installation has completed physical acceptance.

Historical done_sent events retain unverified delivery status and are not replayed.
Retire Gotify only after real phone and load acceptance, preserving its data and
all unrelated shared front-door routes.

## Runtime image security

The previous Bookworm runtime had seven HIGH, two MEDIUM, and two LOW ECR
findings. It is replaced with a digest-pinned Python 3.13 Alpine 3.24 image,
including patched zlib 1.3.2-r1 and no mount/nsenter utilities. The official AWS
signing helper runs with Alpine's gcompat library; verify real Roles Anywhere
credentials after runtime changes.

The release scripts require a completed ECR scan of the exact runtime manifest
with zero findings at every severity. Failed, missing, incomplete, or ambiguous
scans block deployment. The scan record binds the image index and runtime digest;
there are no ignored CVEs or severity exceptions. Re-scan on promotion as well.

The image runs as UID 10001, strips setuid/setgid file bits, and dev/release
services drop all capabilities, prohibit privilege escalation, and use read-only
root filesystems. Python runtime dependency auditing is a separate required check.
