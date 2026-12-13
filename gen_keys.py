#!/usr/bin/env python3
"""Build the key files for the ART-vs-CSPP benchmark.

Input:  data/wiki_titles_uniq.txt  (sorted, deduplicated, 550 MB)
Output: data/wiki_{1m,10m,29m}_rand.txt  (one shuffled file per size)
        data/wiki_{10m,29m}_seq.txt     (the same key set, sorted)

The benchmark reads one file per run and walks it sequentially; each thread
takes one contiguous range.  Shuffling is done here, ahead of time, so the
timed loops never random-access the input mmap.
"""
import mmap
import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "data/wiki_titles_uniq.txt")
SIZES = [(1_000_000, "1m"), (10_000_000, "10m"), (29_000_000, "29m")]
SEED = 2026


def main():
    with open(SRC, "rb") as f:
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)

    starts = []
    pos = 0
    size = len(mm)
    while pos < size:
        nl = mm.find(b"\n", pos)
        starts.append(pos)
        if nl < 0:
            break
        pos = nl + 1
    total = len(starts)
    print(f"{SRC}: {total} lines")

    def line_at(i):
        p = starts[i]
        e = mm.find(b"\n", p)
        if e < 0:
            e = size
        n = e - p
        if n > 0 and mm[e - 1:e] == b"\r":
            n -= 1
        return p, n

    def write_lines(path, order):
        with open(path, "wb") as o:
            buf = bytearray()
            for idx in order:
                p, ln = subset[idx]
                buf += mm[p:p + ln]
                buf += b"\n"
                if len(buf) >= 1 << 20:
                    o.write(buf)
                    buf.clear()
            o.write(buf)
        print(f"{path}: {len(order)} lines, {os.path.getsize(path)} bytes")

    for n, tag in SIZES:
        subset = [line_at(i * total // n) for i in range(n)]
        # Sorted view of the same subset.
        write_lines(os.path.join(HERE, f"data/wiki_{tag}_seq.txt"),
                    range(n))
        # One shuffled order.
        order = list(range(n))
        random.Random(SEED).shuffle(order)
        write_lines(os.path.join(HERE, f"data/wiki_{tag}_rand.txt"), order)


if __name__ == "__main__":
    main()
