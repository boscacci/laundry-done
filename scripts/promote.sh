#!/usr/bin/env bash
# Exactly one recorded human approval follows manual dev smoke testing.
set -euo pipefail
cd "$(dirname "$0")/.."
tag="${1:?Usage: promote.sh vMAJOR.MINOR.PATCH approval-record.json}"
approval="${2:?Approval record required}"
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
[[ -z "$(git status --porcelain)" ]] || { echo 'Clean checkout required' >&2; exit 1; }
commit="$(git rev-parse "$tag^{commit}")"
[[ "$(git cat-file -t "$tag")" == tag ]] || { echo 'Annotated immutable tag required' >&2; exit 1; }
export RELEASE_TAG="$tag" RELEASE_COMMIT="$commit" APPROVAL_RECORD="$approval"
# Approval record must identify the manually tested dev artifact and human approval.
export RELAY_IMAGE
RELAY_IMAGE="$(conda run --no-capture-output -n "${LAUNDRY_CONDA_ENV:-dell}" python -c 'import json,os;from pathlib import Path;c=os.environ["RELEASE_COMMIT"];d=json.loads(Path("outputs/releases",c+".json").read_text());a=json.loads(Path(os.environ["APPROVAL_RECORD"]).read_text());assert a["tag"]==os.environ["RELEASE_TAG"] and a["image"]==d["image"] and a["environment"]=="production" and a["manual_dev_smoke_passed"] is True and a["approved_by"] and a["approved_at"] and a["approval_url"];assert d["smoke"]=="passed";print(d["image"])')"
[[ "$(git rev-parse HEAD)" == "$commit" ]] || { echo 'Checkout exact tagged commit first' >&2; exit 1; }
git fetch --quiet origin main
git merge-base --is-ancestor "$commit" origin/main
remote=$(git ls-remote origin "refs/tags/$tag^{}" | cut -f1)
[[ "$remote" == "$commit" ]] || { echo "Publish the annotated release tag on the tested commit" >&2; exit 1; }
cloud_hash="$(jq -er '.cloud_sha256 | select(test("^[a-f0-9]{64}$"))' "$approval")"
[[ "$cloud_hash" == "$(jq -er .sha256 "outputs/releases/$commit.phone.json")" ]]
env_python=(conda run --no-capture-output -n "${LAUNDRY_CONDA_ENV:-dell}" python)
"${env_python[@]}" scripts/check-image-security.py --tag "git-$commit" --expected-digest "${RELAY_IMAGE##*@}" --record "outputs/releases/$commit.security.json"
"${env_python[@]}" scripts/phone-artifacts.py stage --approved-hash "$cloud_hash"
"${env_python[@]}" scripts/phone-artifacts.py record-approval --approved-hash "$cloud_hash" --approval-file "$approval"
# Resolve only the existing laundry Compose network and its Caddy peer.
proxy="$(docker compose -f compose.yaml ps -q caddy)"
network="$(docker inspect "$proxy" --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{end}}')"
LAUNDRY_TRUSTED_PROXY_IPS="$(docker inspect "$proxy" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')"
LAUNDRY_CONTROL_PROXY_IP="$(docker network inspect "$network" --format '{{(index .IPAM.Config 0).Gateway}}')"
[[ "$LAUNDRY_TRUSTED_PROXY_IPS" =~ ^[0-9.]+$ && "$LAUNDRY_CONTROL_PROXY_IP" =~ ^[0-9.]+$ ]]
export LAUNDRY_CONTROL_PROXY_IP
export LAUNDRY_TRUSTED_PROXY_IPS="$LAUNDRY_TRUSTED_PROXY_IPS,$LAUNDRY_CONTROL_PROXY_IP"
# The dedicated private listener is the sole metadata authority for phone controls.
port=18448
host="$(tailscale status --json | jq -er '.Self.DNSName | rtrimstr(".")')"
export LAUNDRY_CONTROL_URL="https://$host:$port/monitor"
tailscale serve status --json | jq -e --arg port "$port" '
  ((.TCP // {})[$port] == null) or
  ([.Web // {} | to_entries[] | select(.key|endswith(":"+$port)) | .value.Handlers] == [{"/":{"Proxy":"http://127.0.0.1:8088"}}])' >/dev/null
"${env_python[@]}" scripts/prepare-phone-prod.py --commit "$commit" --cloud-hash "$cloud_hash" --image "$RELAY_IMAGE"
VOICE_API_URL="$(tofu -chdir=infra/phone-alerts-prod output -raw api_url)"
export VOICE_API_URL
mkdir -p -m 700 data/release-backups
docker run --rm --pull=missing --user 0 --network none --read-only \
  -e RELEASE_COMMIT="$commit" -v "$PWD/data/relay:/data" -v "$PWD/data/release-backups:/backup" \
  -v "$PWD/scripts/prepare-relay-data.py:/prepare.py:ro" "$RELAY_IMAGE" python -B /prepare.py
docker compose -f compose.yaml -f compose.release.yaml up -d --no-deps --no-build --wait relay voice-worker
curl --fail --silent http://127.0.0.1:8088/healthz >/dev/null
tailscale serve --bg --https="$port" http://127.0.0.1:8088
printf 'Promoted %s at %s\n' "$tag" "$commit"
