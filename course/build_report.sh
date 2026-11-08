#!/bin/sh
# Build course/report.pdf from course/report.md (pandoc + typst; figures come from analysis/out).
# Needs pandoc >= 3 and typst on PATH, or nix: the script re-runs itself inside a nix shell.
set -e
cd "$(dirname "$0")"
if ! command -v pandoc >/dev/null || ! command -v typst >/dev/null; then
    exec nix shell nixpkgs#pandoc nixpkgs#typst --command sh "$0"
fi
# --wrap=none: typst reads "9999. Text" at the start of a source line as a numbered list.
pandoc report.md -o report.pdf --pdf-engine=typst --pdf-engine-opt=--root=.. --wrap=none \
    -V papersize=us-letter -V margin.x=1in -V "mainfont=Liberation Serif" -V fontsize=10.5pt
echo "wrote $(pwd)/report.pdf"
