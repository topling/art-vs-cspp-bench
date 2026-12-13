#!/bin/bash
# Runs the ART-vs-CSPP matrix on the local Wikipedia title set and leaves raw
# output in results/.  One process per run: each memtable is filled once and
# never freed.
#
# Data (see gen_keys.py):
#   data/wiki_{1m,10m,29m}_rand.txt  one shuffled file per size
#   data/wiki_{10m,29m}_seq.txt      the same key set in sorted order
#
# Each run reads a single file; each thread walks one contiguous range of the
# mmap'd key vector.  Random workloads use the shuffled file, fillseq uses the
# sorted one.
set -euo pipefail
cd "$(dirname "$0")"

# cspp_bench links librocksdb.so; put the ToplingDB build tree on the path.
TOPLINGDB_ROOT=${TOPLINGDB_ROOT:-$(cd "$(dirname "$0")/../toplingdb" && pwd)}
export LD_LIBRARY_PATH="${TOPLINGDB_ROOT}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"

OUT=results
REPS=${REPS:-3}
mkdir -p "$OUT"

run_rand() {
  local backend=$1 num=$2 vsize=$3 threads=$4 out_tag=$5 key_tag=$6
  for r in $(seq 1 "$REPS"); do
    local f="$OUT/${out_tag}_${backend}_n${num}_v${vsize}_t${threads}_r${r}.txt"
    echo ">>> $f"
    "./${backend}_bench" \
           --key_file="data/wiki_${key_tag}_rand.txt" \
           --num="$num" --value_size="$vsize" --threads="$threads" \
           --bench=fillrandom,readrandom,readseq,readreverse,update,readwrite >"$f" 2>&1
  done
}

run_seq() {
  local backend=$1 num=$2 threads=$3 key_tag=$4
  for r in $(seq 1 "$REPS"); do
    local f="$OUT/wiki_seq_${backend}_n${num}_v8_t${threads}_r${r}.txt"
    echo ">>> $f"
    "./${backend}_bench" \
           --key_file="data/wiki_${key_tag}_seq.txt" \
           --num="$num" --value_size=8 --threads="$threads" \
           --bench=fillseq,readseq,readreverse >"$f" 2>&1
  done
}

for backend in art cspp; do
  for threads in 1 2 4 8 16 32; do
    run_rand "$backend" 1000000 8 "$threads" wiki 1m
  done
  for threads in 1 2 4 8 16 32; do
    run_rand "$backend" 10000000 8 "$threads" wiki 10m
  done
  for threads in 1 2 4 8 16 32; do
    run_rand "$backend" 29000000 8 "$threads" wiki 29m
  done
  run_seq "$backend" 1000000 1 1m
  run_seq "$backend" 10000000 1 10m
  run_seq "$backend" 29000000 1 29m
done

echo "done: $OUT"
