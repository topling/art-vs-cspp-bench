#!/bin/bash
# Reassemble the compressed Wikipedia title corpus and generate the per-size
# key files used by the benchmark.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f data/wiki_titles_uniq.txt ]; then
  echo "decompressing data/wiki_titles_uniq.txt.gz.part-*"
  cat data/wiki_titles_uniq.txt.gz.part-* | gzip -d > data/wiki_titles_uniq.txt
fi

python3 gen_keys.py
