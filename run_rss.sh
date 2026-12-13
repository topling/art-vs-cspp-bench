#!/bin/bash
# Fill-only runs used for the RSS memory comparison.  The benchmark prints
# both the index-reported bytes/key and the RSS delta; this matrix keeps the
# phase set to a single fill so the RSS numbers are comparable across
# batch sizes and thread counts.
set -euo pipefail
cd "$(dirname "$0")"

# cspp_bench links librocksdb.so; put the ToplingDB build tree on the path.
TOPLINGDB_ROOT=${TOPLINGDB_ROOT:-$(cd "$(dirname "$0")/../toplingdb" && pwd)}
export LD_LIBRARY_PATH="${TOPLINGDB_ROOT}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"

OUT=results
REPS=${REPS:-3}
mkdir -p "$OUT"

run_fill() {
  local backend=$1 num=$2 threads=$3 batch=$4 out_tag=$5 key_tag=$6
  for r in $(seq 1 "$REPS"); do
    local f="$OUT/${out_tag}_${backend}_n${num}_v8_t${threads}_r${r}.txt"
    echo ">>> $f"
    "./${backend}_bench" \
           --key_file="data/wiki_${key_tag}_rand.txt" \
           --num="$num" --value_size=8 --threads="$threads" \
           --batch_size="$batch" --bench=fillrandom >"$f" 2>&1
  done
}

for backend in art cspp; do
  run_fill "$backend" 1000000 8 1 wiki_fill 1m
  run_fill "$backend" 1000000 8 100 wiki_fill_b100 1m
  run_fill "$backend" 10000000 8 1 wiki_fill 10m
  run_fill "$backend" 10000000 8 100 wiki_fill_b100 10m
  run_fill "$backend" 10000000 16 1 wiki_fill 10m
  run_fill "$backend" 29000000 8 1 wiki_fill 29m
  run_fill "$backend" 29000000 8 100 wiki_fill_b100 29m
done

echo "done: $OUT"
