#!/bin/bash
# WriteBatch matrix.  Each thread writes in batches of B entries; B=100 uses
# CSPP's hinted insert path (InsertKeyValueWithHintConcurrently) and calls
# FinishHint once per batch, mirroring WriteBatchInternal's hint_per_batch
# flow.  B=1 is the per-entry baseline, measured with the same binary and the
# same mem_cap so the two rows are directly comparable.
set -euo pipefail
cd "$(dirname "$0")"

# cspp_bench links librocksdb.so; put the ToplingDB build tree on the path.
TOPLINGDB_ROOT=${TOPLINGDB_ROOT:-$(cd "$(dirname "$0")/../toplingdb" && pwd)}
export LD_LIBRARY_PATH="${TOPLINGDB_ROOT}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"

OUT=results
REPS=${REPS:-3}
mkdir -p "$OUT"

run_batch() {
  local backend=$1 num=$2 threads=$3 batch=$4 key_tag=$5
  for r in $(seq 1 "$REPS"); do
    local f="$OUT/wiki_b${batch}_${backend}_n${num}_v8_t${threads}_r${r}.txt"
    echo ">>> $f"
    "./${backend}_bench" \
           --key_file="data/wiki_${key_tag}_rand.txt" \
           --num="$num" --value_size=8 --threads="$threads" \
           --batch_size="$batch" --bench=fillrandom,update >"$f" 2>&1
  done
}

for backend in art cspp; do
  for batch in 1 100; do
    run_batch "$backend" 1000000 8 "$batch" 1m
    run_batch "$backend" 10000000 8 "$batch" 10m
    run_batch "$backend" 10000000 16 "$batch" 10m
    run_batch "$backend" 29000000 8 "$batch" 29m
    run_batch "$backend" 29000000 16 "$batch" 29m
  done
done

echo "done: $OUT"
