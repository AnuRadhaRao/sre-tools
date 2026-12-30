#!/usr/bin/env sh
# Builds the agent image for a release and pushes it to the private registry.
#
#   scripts/release.sh          # dry run: build, tag, and print what would be pushed
#   scripts/release.sh --push   # also push (run `docker login` first)
#
# CI runs it with --push when VERSION changes on main (triage-agent-release.yaml).
#
# The version comes from the VERSION file, so a release is a reviewed change to
# that file. The image is tagged anuradhaarao12/devopslearning:triage-agent-<version>
# and labelled with the version and the git commit it was built from. It refuses
# to release from uncommitted changes, so the label always names real code, and
# refuses to push over a tag that's already in the registry. The pushed image is
# built for linux/amd64 and linux/arm64 (override with PLATFORMS).
set -eu
cd "$(dirname "$0")/.."

REPO=${REGISTRY_REPO:-anuradhaarao12/devopslearning}
PLATFORMS=${PLATFORMS:-linux/amd64,linux/arm64}
VERSION=$(tr -d ' \n' < VERSION)
TAG="$REPO:triage-agent-$VERSION"

case "${1:-}" in
  "") PUSH=no ;;
  --push) PUSH=yes ;;
  *) echo "usage: $0 [--push]" >&2; exit 2 ;;
esac

if ! printf '%s' "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; then
  echo "FAIL: VERSION must look like 1.2.3, got '$VERSION'" >&2
  exit 1
fi
if [ -n "$(git status --porcelain -- .)" ]; then
  echo "FAIL: triage-agent has uncommitted changes; commit them before a release" >&2
  exit 1
fi
REVISION=$(git rev-parse HEAD)
# A new key every run, so `apk upgrade` runs again instead of coming from a
# cached layer that still has old, vulnerable packages.
UPGRADE_KEY="release-$(date +%s)"

echo "Building $TAG from $REVISION"
docker build --build-arg VERSION="$VERSION" --build-arg REVISION="$REVISION" \
  --build-arg APK_UPGRADE_KEY="$UPGRADE_KEY" -t "$TAG" .

labels=$(docker image inspect "$TAG" --format \
  '{{index .Config.Labels "org.opencontainers.image.version"}} {{index .Config.Labels "org.opencontainers.image.revision"}}')
if [ "$labels" != "$VERSION $REVISION" ]; then
  echo "FAIL: image labels are '$labels', expected '$VERSION $REVISION'" >&2
  exit 1
fi
echo "ok: $TAG is labelled version $VERSION, revision $REVISION"

if [ "$PUSH" = yes ]; then
  # A released tag is never replaced: a new release needs a new VERSION.
  if docker buildx imagetools inspect "$TAG" >/dev/null 2>&1; then
    echo "FAIL: $TAG is already in the registry; bump VERSION for a new release" >&2
    exit 1
  fi
  # Build once more for every platform and push them under one tag, so the
  # image runs natively on Intel and ARM machines (CI runners and Apple silicon).
  echo "Pushing $TAG for $PLATFORMS"
  docker buildx build --platform "$PLATFORMS" --push -t "$TAG" \
    --build-arg VERSION="$VERSION" --build-arg REVISION="$REVISION" \
    --build-arg APK_UPGRADE_KEY="$UPGRADE_KEY" .
  # The registry's digest for what was just pushed. Unlike the tag, it can't be
  # moved to another image, so it's what a deploy should pin.
  digest=$(docker buildx imagetools inspect "$TAG" --format '{{.Manifest.Digest}}')
  case "$digest" in
    sha256:*) ;;
    *) echo "FAIL: pushed $TAG but found no registry digest for it" >&2; exit 1 ;;
  esac
  echo "ok: pushed $TAG"
  echo "ok: digest $digest"
  echo "To deploy exactly this image, set in .env: TRIAGE_VERSION=$VERSION TRIAGE_DIGEST=$digest"
else
  echo "Dry run: nothing pushed. Run '$0 --push' after 'docker login' to push $TAG"
fi
