#!/usr/bin/env bash
# Phase 9: synthesize your processor and measure it.
#
#   scripts/synth_report.sh <design_dir> [output_dir]
#
#   <design_dir>  folder with your design's .v files (hart.v and the rest,
#                 subfolders such as cache/ included). hart_tb.v and
#                 main_memory.v are supplied by the flow and skipped.
#   [output_dir]  where results go (default: output/ in the phase_9 folder).
#                 It is cleared at the start of every run.
#
# The flow runs inside the course Docker image (Yosys, OpenROAD, Icarus
# Verilog and the sky130 cell library; about 200 MB to download), so the only
# thing you need installed is Docker. It takes about 10-15 minutes. When it
# finishes, upload <output_dir>/synthesis_report.log.
#
# Environment:
#   PHASE9_JOBS   parallel gate-level simulations (default 3; use 1 if
#                 Docker has less than 4 GB of memory)
set -euo pipefail

IMAGE="ghcr.io/fdn1010/comparch-synth:2026.11"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PHASE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ $# -lt 1 || $# -gt 2 ]]; then
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
fi
if [[ ! -d "$1" ]]; then
    echo "ERROR: design folder not found: $1" >&2
    exit 1
fi
DESIGN_DIR="$(cd "$1" && pwd)"
OUT_DIR="${2:-${PHASE_DIR}/output}"
OUT_CREATED=0
if [[ ! -d "${OUT_DIR}" ]]; then
    mkdir -p "${OUT_DIR}"
    OUT_CREATED=1
fi
OUT_DIR="$(cd "${OUT_DIR}" && pwd)"

case "${OUT_DIR}/" in
    "${DESIGN_DIR}/"*)
        # Don't leave behind the folder this run just created.
        if [[ "${OUT_CREATED}" == 1 ]]; then rmdir "${OUT_DIR}" 2>/dev/null || true; fi
        echo "ERROR: the output folder must not be inside your design folder." >&2
        exit 1 ;;
esac

if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: docker not found. Install Docker (see documentation/README.md)." >&2
    exit 1
fi
if ! docker info >/dev/null 2>&1; then
    echo "ERROR: Docker is installed but not running (or you lack permission)." >&2
    echo "Start Docker Desktop (macOS/Windows) or the docker service (Linux) and retry." >&2
    exit 1
fi
if ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
    echo "Downloading the course image ${IMAGE} (about 200 MB, once)..."
    docker pull "${IMAGE}"
fi

echo "Design: ${DESIGN_DIR}"
echo "Output: ${OUT_DIR}"
echo

# --user: files written to the output folder belong to you, not root.
docker run --rm \
    --user "$(id -u):$(id -g)" \
    -e HOME=/tmp \
    -e PHASE9_IMAGE="${IMAGE}" \
    -e PHASE9_HOST_OUT="${OUT_DIR}" \
    -v "${PHASE_DIR}/source:/flow:ro" \
    -v "${DESIGN_DIR}:/design:ro" \
    -v "${OUT_DIR}:/out" \
    "${IMAGE}" \
    python3 -B /flow/flow/run_flow.py --design /design --out /out --jobs "${PHASE9_JOBS:-3}"
