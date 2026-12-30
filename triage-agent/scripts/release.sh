#!/usr/bin/env sh
# Builds the agent image for a release and pushes it to the private registry.
#
#   scripts/release.sh          # dry run: build, tag, and print what would be pushed
#   scripts/release.sh --push   # also push (run `docker login` first)
#
# The version comes from the VERSION file, so a release is a reviewed change to
# that file. The image is tagged anuradhaarao12/devopslearning:triage-agent-<version>
# and labelled with the version and the git commit it was built from. It refuses
# to release from uncommitted changes, so the label always names real code.
set -eu
cd "$(dirname "$0")/.."

REPO=${REGISTRY_REPO:-anuradhaarao12/devopslearning}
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

echo "Building $TAG from $REVISION"
docker build --build-arg VERSION="$VERSION" --build-arg REVISION="$REVISION" -t "$TAG" .

labels=$(docker image inspect "$TAG" --format \
  '{{index .Config.Labels "org.opencontainers.image.version"}} {{index .Config.Labels "org.opencontainers.image.revision"}}')
if [ "$labels" != "$VERSION $REVISION" ]; then
  echo "FAIL: image labels are '$labels', expected '$VERSION $REVISION'" >&2
  exit 1
fi
echo "ok: $TAG is labelled version $VERSION, revision $REVISION"

if [ "$PUSH" = yes ]; then
  docker push "$TAG"
  # The registry's digest for what was just pushed. Unlike the tag, it can't be
  # moved to another image, so it's what a deploy should pin.
  digest=$(docker image inspect "$TAG" --format '{{range .RepoDigests}}{{println .}}{{end}}' \
    | grep "^$REPO@" | head -n 1)
  digest=${digest#*@}
  if [ -z "$digest" ]; then
    echo "FAIL: pushed $TAG but found no registry digest for it" >&2
    exit 1
  fi
  echo "ok: pushed $TAG"
  echo "ok: digest $digest"
  echo "To deploy exactly this image, set in .env: TRIAGE_VERSION=$VERSION TRIAGE_DIGEST=$digest"
else
  echo "Dry run: nothing pushed. Run '$0 --push' after 'docker login' to push $TAG"
fi
