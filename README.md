# ART (X-Engine) vs CSPP (ToplingDB) memtable index benchmark

Compares the memtable index structures of two LSM engines on the same
workload:

* **ART** — X-Engine's Adaptive Radix Tree memtable index, from
  `polardbx-engine/storage/xengine/core/memtable/{art,art_node,artrep}.*`
  (PolarDB-X / GalaxyEngine, Apache-2.0).
* **CSPP** — ToplingDB's Crash-Safe Parallel Patricia trie memtable
  (`sideplugin/cspp-memtable`), used through the production
  `MemTableRep` / `EasyNewMemTableRep("cspp", ...)` interface.

## Provenance

The ART benchmark compiles X-Engine straight from a
[polardbx-engine](https://github.com/polardb/polardbx-engine) clone
(`XE_CLONE`, default `../polardbx-engine-gh`), pinned to branch
`polardbx-8.0.18`, commit `2c1b76d27a63657994871476ecaabb250700533f`.  Only the `.o` files that
`memtable/artrep.cc` depends on are compiled, directly from that tree.  The
clone receives exactly one patch, `patches/xengine-compile.patch`: it drops a
stray `const` from `memory::xstring`'s allocator, which libstdc++ >= 12
rejects.  No other X-Engine file is modified, copied or replaced.

`art_bench` uses the production path: `ARTFactory` -> `ARTRep`, with
`MemTable::KeyComparator` over an `InternalKeyComparator`, and a
`ConcurrentArena` behind `MemTableAllocator`, exactly as `MemTable` builds it.
Point lookups use `LookupKey(user_key, snapshot_seq)` + `MemTableRep::Get`;
inserts use `Allocate`/`Insert` (or `InsertConcurrently`/`InsertWithHint`).

`cspp_bench` is a separate program: it includes no X-Engine headers and links
ToplingDB's `librocksdb.so`; run the matrix scripts (they put the ToplingDB
build tree on `LD_LIBRARY_PATH`) or export `LD_LIBRARY_PATH=$TOPLINGDB_ROOT`
yourself.  The two programs share no backend code, so the
X-Engine and ToplingDB headers never meet in one translation unit.  Both are
built with the same compiler (`g++`, C++17).

## What the benchmark does

Both backends index the same RocksDB-style memtable entry:

```
varint32(internal_key_size) | user_key + fixed64(seq << 8 | type)
                            | varint32(value_size) | value
```

User keys come from `--key_file` (one key per line, required).  The article
uses real Wikipedia titles:

```bash
# once; 29,381,583 unique titles, 550 MB, sorted (LC_ALL=C)
LC_ALL=C sort -u /data/wikipedia-title-seq.txt > data/wiki_titles_uniq.txt
```

The benchmark mmaps the key file once and splits it in place into a
`vector<Slice>`; no stdio and no per-key copy.  mmap, parsing and tag
computation all happen before any timed phase, and the timed loops walk the
slice vector **sequentially**.

Each run reads a **single** key file.  Random workloads use a pre-shuffled
file (`gen_keys.py` writes a shuffled and a sorted file per size); the timed loops then walk the
`vector<Slice>` front to back so the memtable sees random keys while the input
mmap is read sequentially.  Every thread takes one contiguous range of that
vector.  `fillseq` uses the matching sorted file (`wiki_{10m,29m}_seq.txt`);
the full sorted set is `data/wiki_titles_uniq.txt`.

Key sequences, value sizes, thread partitioning and the number of operations
are identical for both backends.  The CSPP side uses
`InsertKeyValue[Concurrently]` (the production path).  The ART side goes
through `ARTRep`'s `Allocate`/`Insert` (`InsertConcurrently` when threads > 1,
`InsertWithHint` for batches), with value nodes from `ConcurrentArena` via
`MemTableAllocator`, not one malloc per key.  After each fill/update phase the
ART benchmark runs X-Engine's EBR reclaim pass (X-Engine does this on flush,
not on the insert path).

Benchmarks: `fillseq`, `fillrandom`, `readrandom`, `readseq`, `readreverse`,
`update`, `readwrite`.  Point lookups use `GetPIK`/`ParsedInternalKey` on CSPP and
`LookupKey` + `MemTableRep::Get` on ART (user key + snapshot sequence,
newest visible version).
`update` uses a Zipf version distribution: 99% of keys keep one version; the
hottest 1% get 2..1000 versions with P(v) ~ 1/v, so versions/key is about 2.6.
Point-read phases run for at least 30 seconds by default (`--read_seconds=S`);
scan phases repeat 5 times (`--scan_repeat=N`).  ns/op is reported over the
total operations.  `readwrite` is a concurrent mixed workload: every
`--rw_write_period`-th operation inserts a new version, the rest are point
reads, and all `--threads` threads run simultaneously.  Each program runs
one backend; index memory and RSS are reported after the phases.

## Build

Requires g++ and a release static library of ToplingDB.  The public path uses
ToplingDB's trial objects (no private `topling-rocks` tree):

```bash
git clone https://github.com/topling/toplingdb.git ../toplingdb
mkdir -p ../toplingdb/sideplugin/cspp-memtable
(cd ../toplingdb && make -j$(nproc) static_lib DEBUG_LEVEL=0 \
    WITH_TOPLING_ROCKS=1 TOPLING_ZIP_TABLE_TRIAL_DAYS=90 \
    TRIAL_urldir=toplingdb/gpl-trial/lto-0-jemalloc-1-dyna_tls-0/Linux-x86_64-bmi2-1/r)

make xe-setup      # clone polardbx-engine at XE_COMMIT and apply the one-line patch
make -j$(nproc) TOPLINGDB_ROOT=../toplingdb
```

The Makefile picks the terark static libraries from the first
`sideplugin/topling-zip/build/Linux-*` directory it finds.  Override
`ROCKSDB_LIB`, `TERARK_LIB_DIR`, `XE_CLONE` and `CXX` when needed.

## CI

`.github/workflows/ci.yml` builds the full library with the public trial
objects and runs both backends on every push.  `.github/workflows/matrix.yml`
(`workflow_dispatch`) runs the complete benchmark matrix and uploads
`results/summary.md` as the `summary` artifact.  The numbers in the article
come from local runs, not CI; the matrix workflow needs comparable hardware
to be meaningful.

## Run

```bash
./art_bench \
    --key_file=data/wiki_10m_rand.txt \
    --num=10000000 --value_size=8 --threads=8 \
    --bench=fillrandom,readrandom,readseq,update,readwrite
./cspp_bench \
    --key_file=data/wiki_10m_rand.txt \
    --num=10000000 --value_size=8 --threads=8 \
    --bench=fillrandom,readrandom,readseq,update,readwrite
```

`run_bench.sh` runs the matrix used in the article (1M/10M/29M titles,
1/2/4/8/16/32 threads, 3 repetitions each, plus the single-threaded sorted-key
scan runs on 1M/10M/29M);
`summarize.py results` prints median
ns/op, index bytes/key, RSS MiB and RSS bytes/key.

`python3 make_figs.py results article` regenerates the 12 article figures from
`results/summary.md`; the style rules are in `FIGURES.md`. Figure generation
uses `inkscape` for text bounding boxes (left/right ink margins and axis-title
alignment).

`run_rss.sh` runs fill-only configurations (1M/10M/29M, batch 1 and 100) for
the RSS comparison; `summarize.py` reports both index bytes/key and the RSS
delta converted to bytes/key.

`run_batch.sh` runs the WriteBatch variant for batch sizes 1 and 100 on the
same binary and the same `mem_cap`, so the two are directly comparable.  At
B=100 CSPP inserts through `InsertKeyValueWithHintConcurrently` and calls
`FinishHint` once per batch, mirroring `WriteBatchInternal`'s `hint_per_batch`
flow; ART has no hint API.

