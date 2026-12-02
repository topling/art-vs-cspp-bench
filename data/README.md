# Data

`wiki_titles_uniq.txt.gz.part-*` is the full deduplicated, sorted Wikipedia
title corpus used by the benchmark:

- 29,381,583 unique titles (derived from a 38,508,221-line Wikipedia title
  dump; duplicates removed)
- 550 MiB uncompressed
- average title length 18.6 bytes, maximum 255 bytes
- compressed with gzip -9 (143 MiB) and split into < 100 MiB parts, because
  GitHub rejects single files above 100 MiB

SHA-256 of the concatenated gzip stream:

```
4f66dd62880741a6c588d387da9270f80b94526cda3719c6e16112c64a490ee8
```

Reassemble and generate the per-size key files:

```bash
./prepare_data.sh
```

which is equivalent to:

```bash
cat data/wiki_titles_uniq.txt.gz.part-* | gzip -d > data/wiki_titles_uniq.txt
python3 gen_keys.py
```

`gen_keys.py` writes, for 1M/10M/29M keys:

- `wiki_<size>_rand.txt` — a shuffled file, used by fill/read/update
- `wiki_<size>_seq.txt` — the same key set in sorted order, used by fillseq

The generated files are git-ignored; only the compressed corpus is committed.

Wikipedia content is available under CC BY-SA.  The titles are used here as a
key corpus only.
