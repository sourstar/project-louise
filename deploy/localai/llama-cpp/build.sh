#!/bin/sh
# Builds LocalAI's llama.cpp backend WITH OUR PATCHES (deploy/localai/patches:
# the series' base plus `git am` of each, in order) as the LocalAI backend
# image upstream publishes — the same Dockerfile and build arguments as its CI
# matrix (.github/backend-matrix.yml at the base) — and saves it as a tar that
# LocalAI installs from (Backends → From URL, `ocifile://<tar>`).
#
#   sh deploy/localai/llama-cpp/build.sh <variant> <out dir>
#
# <variant>: `cpu`       — ubuntu:24.04, llama-cpp-cpu-all
#            `sycl_f16`  — intel/oneapi-basekit, the node's Arc (upstream's
#                          intel-sycl-f16-llama-cpp)
#            `hipblas`   — an AMD card (upstream's rocm-llama-cpp), built FROM
#                          SOURCE on ROCm 10.1, pinned (below); AMDGPU_TARGETS
#                          (gfx1200 unset: the RX 9060 XT) names the cards
# Out: <out dir>/louise-llama-cpp-<variant>-<series digest>.tar, and the image
# tagged louise-llama-cpp:<variant>-<series digest>; a hipblas build adds its
# targets (-gfx1200) and writes <tar>.stack.lock (the ROCm image, the targets).
#
# THE AMD ENGINE ON ROCm 10.1 (2026-12-16, the operator: "port the latest engine for the AMD GPU as well", for
# Perugia's RX 9060 XT under WSL2; then "move to it", 10.1). 10.1 is what LocalAI v5.2.0 builds on, and its runtime
# carries the WSL2 bridge itself (librocdxg 1.1.0 in amdrocm-runtime10.1). AMD's WSL list still ends at 7.2.1:
# the card is the test (docs/notes/perugia-16gb-test.md §4). Upstream's ROCm builder
# (ci-cache:base-grpc-rocm-amd64) is a moving tag, so the hipblas build takes LocalAI's own from-source stage
# on the pinned 10.1 image with upstream's 10.1 package (ROCM_PACKAGES, .docker/install-base-deps.sh). The
# backend ships its ROCm libraries (package-gpu-libs.sh), so they are the pinned image's whatever the host's
# LocalAI image carries; only librocdxg, which the runtime loads by name, comes from the host's image.
#
# PLAN_ONLY=1: print the build's name and the arguments that choose its toolchain, and stop (nothing fetched,
# nothing built); not for INTEL_STACK, whose name is its debs, read at build time.
#
# SERIES_FILE=<path> builds from another series file: a CANDIDATE engine on a
# newer base, beside the live one, relative or absolute (it is resolved: the
# name covers the file, its base line included). Its lines are read as the series' are;
# patch names resolve in deploy/localai/patches; the series and its tag are
# unchanged when it is unset. (2026-11-02: the candidate on LocalAI master
# 16acc89, llama.cpp ddf48f8, passed its checks and became the series, the
# operator's A: one llama.cpp engine for every model.)
#
# SYCL_DEVICE_ARCH=<arch> (sycl_f16 only) compiles the device code ahead of time for that card
# (-DGGML_SYCL_DEVICE_ARCH, e.g. bmg-g31 for the B70) instead of shipping SPIR-V the driver compiles at first use.
# INTEL_STACK=<file> (sycl_f16 only) builds on a pinned Intel stack (intel-stack-*.conf): LocalAI's own
# Dockerfile.base-grpc-builder on the file's ONEAPI_IMAGE, then its debs, each checked against its sha256, on top
# (Dockerfile.intel-stack). Either one makes ANOTHER engine: its tag says so (-aot-<arch>, -stack-<digest>), and
# <out dir>/<tar>.stack.lock records the arch, the image and every deb's sha256. Unset, the build is unchanged.
#
# Needs git, docker (BuildKit) and the network; nothing from Louise's image.
# The engine it builds is a NEW engine (another tree than upstream's): each
# model on it is a new run, gated once (docs/03 §3.3), measured for bitwise
# reproducibility first (CLAUDE.md invariant 12).
set -eu
VARIANT=${1:?variant: cpu | sycl_f16 | hipblas}
OUT=${2:?out dir}
HERE=$(cd "$(dirname "$0")" && pwd)
PATCHES=$HERE/../patches
SERIES_FILE=${SERIES_FILE:-$PATCHES/series}
# THE SERIES FILE BY ITS ABSOLUTE PATH (2026-11-12, the context-on-request
# session's finding): the name below is the digest of the series file and its
# patches, taken inside $PATCHES. A relative SERIES_FILE was lost by that cd,
# cat's error was hidden by the pipe, and the name covered the patches alone,
# not the series' `base` line (LocalAI's commit): two bases with the same
# patches would have shared a name. Unreadable, it stops here.
[ -f "$SERIES_FILE" ] && [ -r "$SERIES_FILE" ] || { echo "series file not readable: $SERIES_FILE" >&2; exit 2; }
SERIES_FILE=$(cd "$(dirname "$SERIES_FILE")" && pwd)/$(basename "$SERIES_FILE")
BASE=$(sed -n 's/^base //p' "$SERIES_FILE")
SERIES=$(grep -v '^#' "$SERIES_FILE" | grep -v '^base ' | grep .)
for p in $SERIES; do
  [ -r "$PATCHES/$p" ] || { echo "patch not readable: $PATCHES/$p" >&2; exit 2; }
done
# the series' own digest names the build: the same series file (its base
# included) and the same patches, the same tag
HEAD=$(cd "$PATCHES" && cat "$SERIES_FILE" $SERIES | sha256sum | cut -c1-12)
# NAME_ONLY=1: print that digest and stop (nothing fetched, nothing built)
if [ -n "${NAME_ONLY:-}" ]; then
  echo "$HEAD"; exit 0
fi

BUILDER_TARGET=builder-prebuilt
ROCM_PACKAGES=
case $VARIANT in
  cpu)      BUILD_TYPE=; BASE_IMAGE=ubuntu:24.04
            BUILDER=quay.io/go-skynet/ci-cache:base-grpc-amd64 ;;
  sycl_f16) BUILD_TYPE=sycl_f16; BASE_IMAGE=intel/oneapi-basekit:2025.3.0-0-devel-ubuntu24.04
            BUILDER=quay.io/go-skynet/ci-cache:base-grpc-intel-amd64 ;;
  # rocm/dev-ubuntu-24.04:10.1.0-full as Docker Hub served it on 2026-12-16 (pushed 2026-10-05, amd64): the
  # image is the toolchain, so a moved tag would be another engine under the same name
  hipblas)  BUILD_TYPE=hipblas
            BASE_IMAGE=rocm/dev-ubuntu-24.04:10.1.0-full@sha256:5ed1362ea542a928651e4c710b44024ebe98870f74159cb70f0265aec8ef0abe
            BUILDER=$BASE_IMAGE; BUILDER_TARGET=builder-fromsource
            ROCM_PACKAGES=amdrocm-blas-dev10.1
            AMDGPU_TARGETS=${AMDGPU_TARGETS:-gfx1200} ;;
  *) echo "unknown variant: $VARIANT" >&2; exit 2 ;;
esac
if [ -n "${SYCL_DEVICE_ARCH:-}${INTEL_STACK:-}" ] && [ "$VARIANT" != sycl_f16 ]; then
  echo "SYCL_DEVICE_ARCH and INTEL_STACK are for the sycl_f16 variant" >&2; exit 2
fi
if [ -n "${AMDGPU_TARGETS:-}" ] && [ "$VARIANT" != hipblas ]; then
  echo "AMDGPU_TARGETS is for the hipblas variant" >&2; exit 2
fi
NAME=$VARIANT-$HEAD
LOCK=
if [ "$VARIANT" = hipblas ]; then
  # the targets are compiled into the HIP kernels: other targets, another engine
  NAME=$NAME-$(printf '%s' "$AMDGPU_TARGETS" | tr ',;' '++')
  LOCK="rocm_image $BASE_IMAGE
rocm_packages $ROCM_PACKAGES
amdgpu_targets $AMDGPU_TARGETS"
fi
if [ -n "${SYCL_DEVICE_ARCH:-}" ]; then
  NAME=$NAME-aot-$SYCL_DEVICE_ARCH
fi
if [ -n "${PLAN_ONLY:-}" ]; then
  [ -z "${INTEL_STACK:-}" ] || { echo "PLAN_ONLY: an INTEL_STACK build is named by its debs, read at build time" >&2; exit 2; }
  echo "name $NAME"
  echo "builder_target $BUILDER_TARGET"
  echo "builder $BUILDER"
  [ -z "$LOCK" ] || printf '%s\n' "$LOCK"
  exit 0
fi

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
git -C "$WORK" init -q
git -C "$WORK" -c core.autocrlf=false fetch -q --depth 1 https://github.com/mudler/LocalAI.git "$BASE"
git -C "$WORK" -c core.autocrlf=false checkout -q FETCH_HEAD
for p in $SERIES; do
  git -C "$WORK" -c user.name=build -c user.email=build@localhost -c core.autocrlf=false \
    am -q "$PATCHES/$p"
done
CMAKE_ARGS=
if [ -n "${SYCL_DEVICE_ARCH:-}" ]; then
  CMAKE_ARGS="-DGGML_SYCL_DEVICE_ARCH=$SYCL_DEVICE_ARCH"
  LOCK="sycl_device_arch $SYCL_DEVICE_ARCH"
fi
if [ -n "${INTEL_STACK:-}" ]; then
  STACK_ON=image
  . "$INTEL_STACK"
  mkdir -p "$WORK/stack/debs"
  case $STACK_ON in
    image)    LOCK="$LOCK
oneapi_image $ONEAPI_IMAGE" ;;
    # the debs on LocalAI's own prebuilt builder, the one the live engine came from: its oneAPI, its libsycl and its
    # Level Zero loader stay (2026-11-08 on the node: loaders >= 1.32 refuse Level Zero, oneAPI 2026.2's libsycl 9
    # segfaults at load; the prebuilt's loader 1.27 with CR 26.40 runs, bit-identical to the live engine)
    prebuilt) LOCK="$LOCK
stack_on prebuilt $BUILDER" ;;
    *) echo "STACK_ON in $INTEL_STACK: image | prebuilt, not $STACK_ON" >&2; exit 2 ;;
  esac
  echo "$DEBS" | while read -r want url; do
    [ -n "$url" ] || continue
    f="$WORK/stack/debs/$(basename "$url")"
    curl -fsSL -o "$f" "$url"
    got=$(sha256sum "$f" | cut -d' ' -f1)
    if [ "$want" != - ] && [ "$want" != "$got" ]; then
      echo "sha256 mismatch: $url ($got, the stack pins $want)" >&2; exit 3
    fi
    echo "deb $got $(basename "$url")" >> "$WORK/stack/debs.lock"
  done
  LOCK="$LOCK
$(cat "$WORK/stack/debs.lock")
stack_layer $(sha256sum "$HERE/Dockerfile.intel-stack" | cut -d' ' -f1)"
  # the stack is its debs AND the layer that installs them: a changed layer is another engine, another tag
  STACK=$(printf '%s\n' "$LOCK" | sha256sum | cut -c1-12)
  NAME=$NAME-stack-$STACK
  if [ "$STACK_ON" = image ]; then
    # LocalAI's own grpc builder base, on the stack's oneAPI image, then the pinned debs on top
    DOCKER_BUILDKIT=1 docker build --progress=plain -f "$WORK/backend/Dockerfile.base-grpc-builder" \
      --build-arg BASE_IMAGE="$ONEAPI_IMAGE" --build-arg BUILD_TYPE="$BUILD_TYPE" --build-arg UBUNTU_VERSION=2404 \
      -t "louise-base-grpc-intel:$STACK-base" "$WORK"
    STACK_BASE=louise-base-grpc-intel:$STACK-base
  else
    STACK_BASE=$BUILDER
  fi
  DOCKER_BUILDKIT=1 docker build --progress=plain -f "$HERE/Dockerfile.intel-stack" \
    --build-arg BUILDER_BASE="$STACK_BASE" -t "louise-base-grpc-intel:$STACK" "$WORK/stack"
  BUILDER=louise-base-grpc-intel:$STACK
fi
TAG=louise-llama-cpp:$NAME

DOCKER_BUILDKIT=1 docker build --progress=plain -f "$WORK/backend/Dockerfile.llama-cpp" \
  --build-arg BUILD_TYPE="$BUILD_TYPE" --build-arg BASE_IMAGE="$BASE_IMAGE" \
  --build-arg BUILDER_TARGET="$BUILDER_TARGET" --build-arg BUILDER_BASE_IMAGE="$BUILDER" \
  --build-arg UBUNTU_VERSION=2404 ${AMDGPU_TARGETS:+--build-arg AMDGPU_TARGETS="$AMDGPU_TARGETS"} \
  ${ROCM_PACKAGES:+--build-arg ROCM_PACKAGES="$ROCM_PACKAGES"} \
  ${CMAKE_ARGS:+--build-arg CMAKE_ARGS="$CMAKE_ARGS"} \
  -t "$TAG" "$WORK"
mkdir -p "$OUT"
docker save "$TAG" -o "$OUT/louise-llama-cpp-$NAME.tar"
if [ -n "${INTEL_STACK:-}" ]; then
  # what the tag cannot say: the base image's content digest, the libigc ocloc compiled the device code with, and
  # the Level Zero loader the package ships (the builder's own, unless the stack pins libze1)
  if [ "$STACK_ON" = image ]; then DIGESTED="oneapi_image_digest $ONEAPI_IMAGE"; else DIGESTED="builder_image_digest $STACK_BASE"; fi
  LOCK="$LOCK
${DIGESTED% *} $(docker buildx imagetools inspect "${DIGESTED#* }" | awk '/^Digest:/ {print $2; exit}')
ocloc_igc $(docker run --rm --entrypoint cat "$BUILDER" /intel-stack.ocloc)
ze_loader $(docker run --rm --entrypoint sh "$BUILDER" -c 'readlink -f $(ldconfig -p | awk "/libze_loader.so.1 / {print \$NF; exit}")')"
fi
if [ -n "${SYCL_DEVICE_ARCH:-}" ]; then
  # the AOT path itself, in the builder the device code was compiled in: the ocloc the SYCL driver execs and the
  # libigc that ocloc loads (aot-proof.sh); a build whose proof cannot be read writes no lock and fails
  PROOF=$(docker run --rm -v "$HERE/aot-proof.sh:/aot-proof.sh:ro" --entrypoint bash "$BUILDER" /aot-proof.sh "$SYCL_DEVICE_ARCH")
  LOCK="$LOCK
$PROOF"
fi
if [ -n "$LOCK" ]; then
  printf 'series %s\nbase %s\n%s\n' "$HEAD" "$BASE" "$LOCK" > "$OUT/louise-llama-cpp-$NAME.tar.stack.lock"
fi
echo "built $TAG from $BASE + $(echo $SERIES | wc -w) patch(es): $OUT/louise-llama-cpp-$NAME.tar"
