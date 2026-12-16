#!/bin/sh
# Builds LocalAI's SERVER image WITH OUR SERVER PATCHES (deploy/localai/patches/v520/server*.series: the base plus
# `git am` of each, in order) with LocalAI's own Dockerfile and the build arguments of its CI (image_build.yml),
# from a standalone clone that holds the base's tag, so `local-ai --version` reads v5.2.0-<n>-g<hash> and not `dev`
# (v520/README.md: a git worktree's .git is a file, and the Dockerfile's `COPY ./.git` copies only that).
#
#   sh deploy/localai/server/build.sh <variant>
#
# <variant>: `hipblas` — an AMD card: rocm/dev-ubuntu-24.04:7.2.1, pinned, with the 7.x package names LocalAI's
#                        Dockerfile takes (ROCM_PACKAGES). The release the WSL2 bridge supports (librocdxg: ROCm
#                        7.2.x, 7.13, 7.14; upstream's -gpu-hipblas is ROCm 10.1): Perugia's RX 9060 XT,
#                        deploy/localai-desktop
#            `cpu`     — ubuntu:24.04, no GPU driver
# SERIES_FILE=<path>: another server series (default: v520/server-groups.series, the newest).
# PLAN_ONLY=1: print the image's tag and its build arguments, and stop (nothing fetched, nothing built).
# Out: the image tagged louise-localai:<variant>-<series digest>.
#
# The node's server is built by München on its own host; this script is for the hosts that are not the node.
# Needs git, docker (BuildKit) and the network; nothing from Louise's image.
set -eu
VARIANT=${1:?variant: hipblas | cpu}
HERE=$(cd "$(dirname "$0")" && pwd)
PATCHES=$HERE/../patches
SERIES_FILE=${SERIES_FILE:-$PATCHES/v520/server-groups.series}
[ -f "$SERIES_FILE" ] && [ -r "$SERIES_FILE" ] || { echo "series file not readable: $SERIES_FILE" >&2; exit 2; }
SERIES_FILE=$(cd "$(dirname "$SERIES_FILE")" && pwd)/$(basename "$SERIES_FILE")
BASE=$(sed -n 's/^base //p' "$SERIES_FILE")
[ -n "$BASE" ] || { echo "no base line in $SERIES_FILE" >&2; exit 2; }
SERIES=$(grep -v '^#' "$SERIES_FILE" | grep -v '^base ' | grep .)
for p in $SERIES; do
  [ -r "$PATCHES/$p" ] || { echo "patch not readable: $PATCHES/$p" >&2; exit 2; }
done
# the series file (its base line included) and its patches name the image, as build.sh names an engine
HEAD=$(cd "$PATCHES" && cat "$SERIES_FILE" $SERIES | sha256sum | cut -c1-12)

case $VARIANT in
  hipblas) BUILD_TYPE=hipblas
           BASE_IMAGE=rocm/dev-ubuntu-24.04:7.2.1@sha256:fe29799baf7b8db986a707110c15579dc0fb6e39d48973fbb82dfc33a0c7e179
           ROCM_PACKAGES="hipblas-dev hipblaslt-dev rocblas-dev" ;;
  cpu)     BUILD_TYPE=; BASE_IMAGE=ubuntu:24.04; ROCM_PACKAGES= ;;
  *) echo "unknown variant: $VARIANT" >&2; exit 2 ;;
esac
TAG=louise-localai:$VARIANT-$HEAD
if [ -n "${PLAN_ONLY:-}" ]; then
  echo "tag $TAG"
  echo "base $BASE"
  echo "build_type ${BUILD_TYPE:-none}"
  echo "base_image $BASE_IMAGE"
  [ -z "$ROCM_PACKAGES" ] || echo "rocm_packages $ROCM_PACKAGES"
  exit 0
fi

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
git -C "$WORK" init -q
git -C "$WORK" -c core.autocrlf=false fetch -q --depth 1 https://github.com/mudler/LocalAI.git "$BASE"
git -C "$WORK" -c core.autocrlf=false checkout -q FETCH_HEAD
# the tag on the base, if it has one, so `git describe` names the build after it
TAGNAME=$(git ls-remote --tags https://github.com/mudler/LocalAI.git | awk -v b="$BASE" '$1 == b {print $2; exit}')
if [ -n "$TAGNAME" ]; then
  git -C "$WORK" tag "${TAGNAME#refs/tags/}" FETCH_HEAD
fi
for p in $SERIES; do
  git -C "$WORK" -c user.name=build -c user.email=build@localhost -c core.autocrlf=false am -q "$PATCHES/$p"
done
DOCKER_BUILDKIT=1 docker build --progress=plain -f "$WORK/Dockerfile" \
  --build-arg BUILD_TYPE="$BUILD_TYPE" --build-arg BASE_IMAGE="$BASE_IMAGE" \
  --build-arg UBUNTU_VERSION=2404 --build-arg UBUNTU_CODENAME=noble \
  ${ROCM_PACKAGES:+--build-arg ROCM_PACKAGES="$ROCM_PACKAGES"} \
  -t "$TAG" "$WORK"
echo "built $TAG from $BASE + $(echo $SERIES | wc -w) patch(es), version $(git -C "$WORK" describe --always --tags)"
