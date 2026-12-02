#!/usr/bin/env python3
"""Summarize results/ produced by run_bench.sh / run_batch.sh / run_rss.sh.

Medians across repetitions.  Reports both the index-reported bytes/key and the
RSS delta, the latter converted to bytes/key using the same key count.
"""
import os
import re
import statistics
import sys

PHASE_RE = re.compile(
    r"^(\w+)\s+(\d+) ops\s+([\d.]+) s\s+([\d.]+) Mops/s\s+([\d.]+) ns/op")
MEM_RE = re.compile(r"index=(\d+) bytes \(([\d.]+) B/key\)")
RSS_RE = re.compile(r"rss_delta=([\d.]+) MiB")
HIT_RE = re.compile(r"read hits: (\d+) / (\d+)")
STRUCT_RE = re.compile(
    r"payload: ([\d.]+) B/key\s+struct: index=([\d.]+) B/key\s+"
    r"rss=([\d.]+) B/key")
NAME_RE = re.compile(
    r"^(wiki_fill_b100|wiki_fill|wiki_b100|wiki_b1|wiki|wiki_v100|wiki_seq)"
    r"_(art|cspp)_n(\d+)_v(\d+)_t(\d+)_r(\d+)\.txt$")


def parse(path):
    phases, mem, rss, hits, struct = {}, None, None, None, None
    for line in open(path):
        m = PHASE_RE.match(line)
        if m:
            phases[m.group(1)] = float(m.group(5))
            continue
        m = MEM_RE.search(line)
        if m:
            mem = (int(m.group(1)), float(m.group(2)))
        m = RSS_RE.search(line)
        if m:
            rss = float(m.group(1))
        m = HIT_RE.search(line)
        if m:
            hits = (int(m.group(1)), int(m.group(2)))
        m = STRUCT_RE.search(line)
        if m:
            struct = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
    return phases, mem, rss, hits, struct


def median(values):
    return statistics.median(values) if values else float("nan")


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "results"
    groups = {}
    for name in sorted(os.listdir(root)):
        m = NAME_RE.match(name)
        if not m:
            continue
        kind, backend, num, vsize, threads, _ = m.groups()
        parsed = parse(os.path.join(root, name))
        if not parsed[0] and parsed[1] is None:
            continue
        key = (kind, backend, int(num), int(vsize), int(threads))
        groups.setdefault(key, []).append(parsed)

    print("| workload | backend | num | v | threads | fill ns/op | read ns/op "
          "| scan ns/op | reverse ns/op | update ns/op | rw ns/op "
          "| index B/key | payload B/key | struct index | RSS MiB | "
          "RSS B/key | struct RSS |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for (kind, backend, num, vsize, threads), runs in sorted(groups.items()):
        phases = {}
        names = set()
        for p, _, _, _, _ in runs:
            names.update(p.keys())
        for n in names:
            phases[n] = median([p[n] for p, _, _, _, _ in runs if n in p])
        mem = median([m[1] for _, m, _, _, _ in runs if m])
        rss = median([r for _, _, r, _, _ in runs if r is not None])
        payload = median([s[0] for _, _, _, _, s in runs if s])
        struct_index = median([s[1] for _, _, _, _, s in runs if s])
        struct_rss = median([s[2] for _, _, _, _, s in runs if s])

        def col(prefix):
            for n in ("fillseq", "fillrandom"):
                if n in phases and n.startswith(prefix):
                    return f"{phases[n]:.1f}"
            return "-"

        read = f"{phases['readrandom']:.1f}" if "readrandom" in phases else "-"
        scan_name = "readseq" if "readseq" in phases else "readreverse"
        scan = (f"{phases[scan_name]:.1f}" if scan_name in phases else "-")
        rev = (f"{phases['readreverse']:.1f}" if "readreverse" in phases else "-")
        upd = f"{phases['update']:.1f}" if "update" in phases else "-"
        rw = f"{phases['readwrite']:.1f}" if "readwrite" in phases else "-"
        rss_bk = rss * 1048576.0 / num if rss is not None and num else float("nan")
        print(f"| {kind} | {backend} | {num} | {vsize} | {threads} | "
              f"{col('fill')} | {read} | {scan} | {rev} | {upd} | {rw} | "
              f"{mem:.2f} | {payload:.2f} | {struct_index:.2f} | "
              f"{rss:.1f} | {rss_bk:.2f} | {struct_rss:.2f} |")


if __name__ == "__main__":
    main()
