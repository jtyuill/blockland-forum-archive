#!/usr/bin/env python3
"""Assemble the deposit package for the archive.

    .venv/bin/python scrape/package.py --out data/package/blockland-forums-archive-2026-11

Layout of the package directory:
    README.md              package description (copied from course/DEPOSIT.md)
    forum.db.zst           the archive database (zstd -19 --long)
    raw/*.tar              gzipped HTML pages exactly as fetched, tarred by kind
                           (topic pages split into blocks of 50 id-shards)
    raw_superseded.tar     earlier copies of pages that were refetched
    probes.db, raw_probes.tar
                           the November 2026 live probes (sign-up sample, hidden boards,
                           live re-check, clock) and the pages they fetched
    exports/               Parquet + CSV export (scrape/export.py)
    analysis/              reports, figures and tables (analysis/out)
    report/                final report (PDF + Markdown) and presentation
    source.tar             the code at HEAD (git archive)
    SHA256SUMS             checksums of every file above

Files inside the package are new copies (tar/zstd) or hard links (exports,
analysis, report), so the package costs ~1x the raw data in extra disk. Tars and the
compressed database are rebuilt only when their source changed since the last run.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
TOPIC_SHARDS_PER_TAR = 50
REPORT_FILES = ["report.pdf", "report.md", "blockland-forum-archive.pptx"]


def log(msg):
    print(msg, flush=True)


def newest_mtime(base, members):
    newest = 0.0
    for m in members:
        for d, _, files in os.walk(os.path.join(base, m)):
            for f in files:
                newest = max(newest, os.stat(os.path.join(d, f)).st_mtime)
    return newest


def tar_dirs(dest, base, members):
    """Uncompressed tar (members are already gzip) with paths relative to base."""
    if os.path.exists(dest) and os.path.getmtime(dest) >= newest_mtime(base, members):
        log(f"  {os.path.relpath(dest, ROOT)} (up to date)")
        return
    tmp = dest + ".tmp"
    with tarfile.open(tmp, "w", format=tarfile.PAX_FORMAT) as tf:
        for m in members:
            tf.add(os.path.join(base, m), arcname=m)
    os.replace(tmp, dest)
    log(f"  {os.path.relpath(dest, ROOT)}")


def pack_raw(out):
    raw = os.path.join(DATA, "raw")
    os.makedirs(os.path.join(out, "raw"), exist_ok=True)
    for kind in sorted(os.listdir(raw)):
        if kind == "topic":
            shards = sorted(os.listdir(os.path.join(raw, "topic")))
            for i in range(0, len(shards), TOPIC_SHARDS_PER_TAR):
                block = shards[i:i + TOPIC_SHARDS_PER_TAR]
                name = f"raw/topic-{block[0]}-{block[-1]}.tar"
                tar_dirs(os.path.join(out, name), raw, [f"topic/{s}" for s in block])
        else:
            tar_dirs(os.path.join(out, f"raw/{kind}.tar"), raw, [kind])
    sup = os.path.join(DATA, "raw_superseded")
    if os.path.isdir(sup):
        tar_dirs(os.path.join(out, "raw_superseded.tar"), DATA, ["raw_superseded"])


def link_tree(src, dst, skip_suffix=None):
    for d, _, files in os.walk(src):
        rel = os.path.relpath(d, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for f in files:
            if skip_suffix and f.endswith(skip_suffix):
                continue
            target = os.path.join(dst, rel, f)
            if os.path.exists(target):
                os.remove(target)
            os.link(os.path.join(d, f), target)


def compress_db(db, dest):
    if os.path.exists(dest) and os.path.getmtime(dest) >= os.path.getmtime(db):
        log(f"  {os.path.relpath(dest, ROOT)} (up to date)")
        return
    subprocess.run(["zstd", "-q", "-19", "--long=27", "-T0", "-f", db, "-o", dest + ".tmp"],
                   check=True)
    os.replace(dest + ".tmp", dest)
    log(f"  {os.path.relpath(dest, ROOT)}")


def link_files(paths, dst):
    os.makedirs(dst, exist_ok=True)
    for p in paths:
        target = os.path.join(dst, os.path.basename(p))
        if os.path.exists(target):
            os.remove(target)
        os.link(p, target)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def write_sums(out):
    lines = []
    for d, _, files in os.walk(out):
        for f in files:
            if f == "SHA256SUMS":
                continue
            p = os.path.join(d, f)
            lines.append(f"{sha256(p)}  {os.path.relpath(p, out)}\n")
    lines.sort(key=lambda s: s.split("  ", 1)[1])
    with open(os.path.join(out, "SHA256SUMS"), "w") as f:
        f.writelines(lines)
    log(f"  SHA256SUMS ({len(lines)} files)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--db", default=os.path.join(DATA, "forum.db"))
    ap.add_argument("--exports", default=os.path.join(DATA, "exports", "full"))
    args = ap.parse_args()
    wal = args.db + "-wal"
    if os.path.exists(wal) and os.path.getsize(wal) > 0:
        raise SystemExit(f"{wal} is not empty: checkpoint the database first")
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)

    log("README"); shutil.copyfile(os.path.join(ROOT, "course", "DEPOSIT.md"),
                                   os.path.join(out, "README.md"))
    log("source"); subprocess.run(
        ["git", "-C", ROOT, "archive", "--format=tar", "-o", os.path.join(out, "source.tar"),
         "HEAD"], check=True)
    log("exports"); link_tree(args.exports, os.path.join(out, "exports"))
    # analysis/out/**/*.parquet are regenerable caches (gitignored), not results
    log("analysis"); link_tree(os.path.join(ROOT, "analysis", "out"),
                               os.path.join(out, "analysis"), skip_suffix=".parquet")
    log("report"); link_files([os.path.join(ROOT, "course", f) for f in REPORT_FILES],
                              os.path.join(out, "report"))
    log("raw pages"); pack_raw(out)
    log("probes")
    shutil.copyfile(os.path.join(DATA, "probes.db"), os.path.join(out, "probes.db"))
    tar_dirs(os.path.join(out, "raw_probes.tar"), DATA, ["raw_probes"])
    log("database"); compress_db(args.db, os.path.join(out, "forum.db.zst"))
    log("checksums"); write_sums(out)


if __name__ == "__main__":
    main()
