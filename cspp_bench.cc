// CSPP (ToplingDB) memtable-index benchmark, standalone.
//
// The CSPP side is built against a release librocksdb.a from ToplingDB and
// goes through the production cspp MemTableRep (EasyNewMemTableRep("cspp")).
// It includes no X-Engine code; the ART benchmark lives in art_bench.cc.
//
// Entry layout (same as RocksDB's MemTable::Add):
//   varint32(internal_key_size) | internal_key | varint32(value_size) | value
// where internal_key = user_key + fixed64(seq << 8 | kTypeValue).
//
// User keys come from --key_file (one key per line, e.g. Wikipedia titles).

#include <algorithm>
#include <chrono>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <memory>
#include <string>
#include <sys/mman.h>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>
#include <vector>

#include "db/memtable.h"
#include "memory/arena.h"
#include "rocksdb/comparator.h"
#include "rocksdb/memtablerep.h"
#include "rocksdb/options.h"
#include "rocksdb/slice.h"

namespace ROCKSDB_NAMESPACE {

extern std::shared_ptr<MemTableRepFactory> EasyNewMemTableRep(Slice class_name,
                                                              Slice params);

// Observable sink so the compiler keeps the key/value reads in Scan().
volatile uint64_t g_scan_bytes = 0;

// Versions inserted by the phases that ran; used for the payload accounting.
uint64_t g_versions = 0;

using Clock = std::chrono::steady_clock;

constexpr size_t kTagSize = 8;
// Seek keys carry kValueTypeForSeek, which is kTypeWideColumnEntity.
constexpr ValueType kSeekValueType = kTypeWideColumnEntity;
// Multi-version workload: 99% of keys keep a single version; the hottest 1%
// get 2..kMaxVersions versions with a Zipf (1/v) distribution.
constexpr uint64_t kHotPeriod = 100;
constexpr uint32_t kMaxVersions = 1000;

// Deterministic Zipf sample for hot key i: P(v) ~ 1/v, v in [2, kMaxVersions].
uint32_t HotKeyVersions(uint64_t i) {
  uint64_t x = i + 0x9E3779B97F4A7C15ULL;
  x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
  x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
  x ^= x >> 31;
  const double u = double(x >> 11) * (1.0 / 9007199254740992.0);
  static const std::vector<double> cdf = [] {
    std::vector<double> c(kMaxVersions + 1, 0.0);
    double sum = 0;
    for (uint32_t v = 2; v <= kMaxVersions; ++v) {
      sum += 1.0 / v;
      c[v] = sum;
    }
    for (double& x : c) x /= sum;
    return c;
  }();
  const double target = u * cdf[kMaxVersions];
  auto it = std::lower_bound(cdf.begin() + 2, cdf.begin() + kMaxVersions + 1,
                             target);
  uint32_t v = uint32_t(it - cdf.begin());
  return v < 2 ? 2 : (v > kMaxVersions ? kMaxVersions : v);
}

constexpr SequenceNumber kMaxSeq = kMaxSequenceNumber;

struct BenchOptions {
  std::string bench = "fillrandom,readrandom,readseq";
  std::string key_file;
  uint64_t num = 1000000;
  size_t value_size = 8;
  int threads = 1;
  int rw_write_period = 10;  // one write out of every N readwrite ops
  uint64_t batch_size = 1;   // entries per WriteBatch in fill/update
  double read_seconds = 30.0;  // run the point-read phase at least this long
  int scan_repeat = 5;       // repeat each scan phase this many times
  std::string cspp_params = R"({"mem_cap":"16G"})";
};

uint64_t NowMicros() {
  return std::chrono::duration_cast<std::chrono::microseconds>(
             Clock::now().time_since_epoch())
      .count();
}

size_t RssBytes() {
  FILE* f = fopen("/proc/self/statm", "r");
  if (f == nullptr) {
    return 0;
  }
  size_t resident = 0;
  const int n = fscanf(f, "%*zu %zu", &resident);
  fclose(f);
  if (n != 1) {
    return 0;
  }
  return resident * sysconf(_SC_PAGESIZE);
}

// User keys plus the storage they point into.  File keys are mmapped once and
// parsed in place into a vector<Slice>; no stdio, no per-key copy.  The
// mmap stays alive for the process lifetime.
//
// A tag is (seq << 8) | kTypeValue.  Seq follows the key position (i + 1),
// mirroring the consecutive seqs a WriteBatch assigns to its entries; the
// low bits leave room for the newer versions used by `update` (+256) and
// `readwrite` (+512).
struct KeySet {
  const char* map = nullptr;
  size_t map_size = 0;
  std::vector<Slice> keys;
  std::vector<uint64_t> tags;

  size_t size() const { return keys.size(); }
  Slice slice(size_t i) const { return keys[i]; }
  const char* data(size_t i) const { return keys[i].data(); }
  size_t len(size_t i) const { return keys[i].size(); }
  uint64_t tag(size_t i) const { return tags[i]; }
};

void ComputeTags(KeySet* keys) {
  keys->tags.resize(keys->keys.size());
  for (size_t i = 0; i < keys->keys.size(); i++) {
    keys->tags[i] = (uint64_t(i + 1) << 8) | kTypeValue;
  }
}

bool LoadKeyFile(const std::string& path, uint64_t limit, KeySet* keys) {
  const int fd = open(path.c_str(), O_RDONLY);
  if (fd < 0) {
    perror(path.c_str());
    return false;
  }
  struct stat st;
  if (fstat(fd, &st) != 0 || st.st_size <= 0) {
    close(fd);
    return false;
  }
  void* base = mmap(nullptr, size_t(st.st_size), PROT_READ, MAP_PRIVATE, fd, 0);
  close(fd);
  if (base == MAP_FAILED) {
    perror("mmap");
    return false;
  }
  keys->map = (const char*)base;
  keys->map_size = size_t(st.st_size);

  // One key per line; gen_keys.py produced the deduplicated/subset file.
  std::vector<Slice> all;
  all.reserve(keys->map_size / 18);
  const char* p = keys->map;
  const char* end = keys->map + keys->map_size;
  while (p < end) {
    const char* nl = (const char*)memchr(p, '\n', end - p);
    const char* e = nl != nullptr ? nl : end;
    size_t n = size_t(e - p);
    if (n > 0 && p[n - 1] == '\r') {
      n--;
    }
    if (n > 0) {
      all.push_back(Slice(p, n));
    }
    if (nl == nullptr) {
      break;
    }
    p = nl + 1;
  }

  // Per-size key files are generated ahead of time; --num, if smaller,
  // truncates to the first N lines.  No stride sampling: a shuffled file's
  // prefix is already a random subset, and each thread walks one range.
  if (limit > 0 && limit < all.size()) {
    fprintf(stderr,
            "warning: --num=%" PRIu64 " < %zu lines; using the first %" PRIu64
            " lines of %s\n", limit, all.size(), limit, path.c_str());
    all.resize(size_t(limit));
  }
  keys->keys = std::move(all);
  return true;
}

// Production cspp MemTableRep, created through EasyNewMemTableRep and backed
// by a RocksDB Arena, mirroring MemTable::MemTable.
bool PikCallback(void* arg, const MemTableRep::KeyValuePair& /*kv*/) {
  *(bool*)arg = true;
  return false;  // stop after the first visible version
}

uint64_t ScanForward(MemTableRep* rep) {
  uint64_t n = 0;
  uint64_t bytes = 0;
  std::unique_ptr<MemTableRep::Iterator> it(rep->GetIterator());
  for (it->SeekToFirst(); it->Valid(); it->Next()) {
    bytes += it->key().size() + it->value().size();
    n++;
  }
  g_scan_bytes = bytes;
  return n;
}

uint64_t ScanReverse(MemTableRep* rep) {
  uint64_t n = 0;
  uint64_t bytes = 0;
  std::unique_ptr<MemTableRep::Iterator> it(rep->GetIterator());
  for (it->SeekToLast(); it->Valid(); it->Prev()) {
    bytes += it->key().size() + it->value().size();
    n++;
  }
  g_scan_bytes = bytes;
  return n;
}

// The three production insert paths, selected once per thread.
void InsertSequential(MemTableRep* rep, const KeySet& keys, uint64_t begin,
                      uint64_t end, uint64_t tag_delta, const Slice& value) {
  for (uint64_t i = begin; i < end; i++) {
    rep->InsertKeyValue(keys.tag(i) + tag_delta, keys.slice(i), value);
  }
}

void InsertConcurrent(MemTableRep* rep, const KeySet& keys, uint64_t begin,
                      uint64_t end, uint64_t tag_delta, const Slice& value) {
  for (uint64_t i = begin; i < end; i++) {
    rep->InsertKeyValueConcurrently(keys.tag(i) + tag_delta, keys.slice(i),
                                    value);
  }
}

void InsertBatched(MemTableRep* rep, const KeySet& keys, uint64_t begin,
                   uint64_t end, uint64_t tag_delta, const Slice& value,
                   uint64_t batch) {
  for (uint64_t i = begin; i < end;) {
    void* hint = nullptr;
    const uint64_t i_end = (i + batch < end) ? i + batch : end;
    for (; i < i_end; i++) {
      // The first hinted insert acquires a writer token and pins it; later
      // entries of the same batch reuse it until FinishHint().
      rep->InsertKeyValueWithHintConcurrently(keys.tag(i) + tag_delta,
                                              keys.slice(i), value, &hint);
    }
    rep->FinishHint(hint);
  }
}

struct PhaseResult {
  double seconds = 0;
  uint64_t ops = 0;
  double Mops() const { return seconds > 0 ? ops / seconds / 1e6 : 0; }
  double NsPerOp() const { return ops > 0 ? seconds * 1e9 / ops : 0; }
};

void PrintPhase(const char* name, const PhaseResult& r) {
  printf("%-12s %12" PRIu64 " ops  %9.3f s  %8.2f Mops/s  %8.1f ns/op\n",
         name, r.ops, r.seconds, r.Mops(), r.NsPerOp());
}

template <class Fn>
void ParallelRun(int threads, const Fn& fn) {
  if (threads <= 1) {
    fn(0, 1);
    return;
  }
  std::vector<std::thread> ts;
  ts.reserve(threads);
  for (int t = 0; t < threads; t++) {
    ts.emplace_back([&, t] { fn(t, threads); });
  }
  for (auto& th : ts) {
    th.join();
  }
}

PhaseResult RunFill(MemTableRep* rep, const BenchOptions& opt,
                    const KeySet& keys) {
  const uint64_t n = keys.size();

  PhaseResult result;
  const uint64_t t0 = NowMicros();
  ParallelRun(opt.threads, [&](int tid, int nthreads) {
    const uint64_t begin = n * tid / nthreads;
    const uint64_t end = n * (tid + 1) / nthreads;
    std::vector<char> value(opt.value_size, 0);
    const Slice value_slice(value.data(), opt.value_size);
    const uint64_t batch = opt.batch_size ? opt.batch_size : 1;
    if (batch > 1) {
      InsertBatched(rep, keys, begin, end, 0, value_slice, batch);
    } else if (nthreads > 1) {
      InsertConcurrent(rep, keys, begin, end, 0, value_slice);
    } else {
      InsertSequential(rep, keys, begin, end, 0, value_slice);
    }
  });
  result.seconds = (NowMicros() - t0) / 1e6;
  result.ops = n;
  g_versions += n;
  return result;
}

PhaseResult RunRandomRead(MemTableRep* rep, const ReadOptions& read_opts,
                          const BenchOptions& opt, const KeySet& keys) {
  const uint64_t n = keys.size();
  const double min_seconds = opt.read_seconds > 0 ? opt.read_seconds : 0.0;
  const uint64_t min_micros = uint64_t(min_seconds * 1000000.0);
  std::vector<uint64_t> hits(opt.threads);
  PhaseResult result;
  const uint64_t t0 = NowMicros();
  uint64_t passes = 0;
  do {
    ParallelRun(opt.threads, [&](int tid, int nthreads) {
      const uint64_t begin = n * tid / nthreads;
      const uint64_t end = n * (tid + 1) / nthreads;
      uint64_t& local_hits = hits[tid];
      for (uint64_t i = begin; i < end; i++) {
        const ParsedInternalKey pik(keys.slice(i), kMaxSeq, kSeekValueType);
        bool found = false;
        rep->GetPIK(read_opts, pik, &found, PikCallback);
        local_hits += found ? 1 : 0;
      }
    });
    passes++;
  } while (min_micros > 0 && (NowMicros() - t0) < min_micros);
  result.seconds = (NowMicros() - t0) / 1e6;
  result.ops = n * passes;
  uint64_t total_hits = 0;
  for (uint64_t h : hits) {
    total_hits += h;
  }
  printf("read hits: %" PRIu64 " / %" PRIu64 "\n", total_hits, result.ops);
  return result;
}

PhaseResult RunUpdate(MemTableRep* rep, const BenchOptions& opt,
                      const KeySet& keys) {
  const uint64_t n = keys.size();

  // Per-key plan: 99% of keys stay at one version; every kHotPeriod-th key
  // gets a Zipf-distributed number of extra versions.
  std::vector<uint64_t> seg_key;
  std::vector<uint64_t> seg_start;
  std::vector<uint32_t> seg_cnt;
  const uint64_t segs = n / kHotPeriod + 1;
  seg_key.reserve(segs);
  seg_start.reserve(segs);
  seg_cnt.reserve(segs);
  uint64_t updates = 0;
  for (uint64_t i = 0; i < n; ++i) {
    if (i % kHotPeriod != 0) continue;
    const uint32_t cnt = HotKeyVersions(i) - 1;
    if (cnt == 0) continue;
    seg_key.push_back(i);
    seg_start.push_back(updates);
    seg_cnt.push_back(cnt);
    updates += cnt;
  }

  PhaseResult result;
  const uint64_t t0 = NowMicros();
  ParallelRun(opt.threads, [&](int tid, int nthreads) {
    const uint64_t begin = updates * tid / nthreads;
    const uint64_t end = updates * (tid + 1) / nthreads;
    if (begin >= end) return;
    std::vector<char> value(opt.value_size, 0);
    const Slice value_slice(value.data(), opt.value_size);
    const uint64_t batch = opt.batch_size ? opt.batch_size : 1;
    auto s = size_t(std::upper_bound(seg_start.begin(), seg_start.end(), begin) -
                    seg_start.begin()) - 1;
    uint64_t off = begin - seg_start[s];
    uint64_t e = begin;
    void* hint = nullptr;
    uint64_t next_flush = batch > 1 ? std::min(end, begin + batch) : 0;
    while (e < end) {
      while (s < seg_cnt.size() && off >= seg_cnt[s]) {
        ++s;
        off = 0;
      }
      if (s >= seg_cnt.size()) break;
      const uint64_t i = seg_key[s];
      const uint64_t tag = keys.tag(i) + 256 * (off + 1);
      if (batch > 1) {
        rep->InsertKeyValueWithHintConcurrently(tag, keys.slice(i), value_slice,
                                                &hint);
      } else if (nthreads > 1) {
        rep->InsertKeyValueConcurrently(tag, keys.slice(i), value_slice);
      } else {
        rep->InsertKeyValue(tag, keys.slice(i), value_slice);
      }
      ++e;
      ++off;
      if (batch > 1 && e == next_flush) {
        rep->FinishHint(hint);
        hint = nullptr;
        next_flush = std::min(end, e + batch);
      }
    }
    if (batch > 1 && hint) rep->FinishHint(hint);
  });
  result.seconds = (NowMicros() - t0) / 1e6;
  result.ops = updates;
  g_versions += updates;
  return result;
}

// Concurrent mixed read/write: every `rw_write_period`-th operation inserts a
// new version of the key at that position; the rest are point lookups of the
// originally inserted version.  All threads run at the same time.  The key
// file is pre-shuffled, so the loop reads it sequentially.
PhaseResult RunReadWrite(MemTableRep* rep, const ReadOptions& read_opts,
                         const BenchOptions& opt, const KeySet& keys) {
  const uint64_t n = keys.size();
  std::vector<uint64_t> reads(opt.threads);
  std::vector<uint64_t> writes(opt.threads);
  std::vector<uint64_t> hits(opt.threads);

  PhaseResult result;
  const uint64_t t0 = NowMicros();
  ParallelRun(opt.threads, [&](int tid, int nthreads) {
    const bool concurrent = nthreads > 1;
    const uint64_t begin = n * tid / nthreads;
    const uint64_t end = n * (tid + 1) / nthreads;
    std::vector<char> value(opt.value_size, 0);
    const Slice value_slice(value.data(), opt.value_size);
    // Same write positions as (i % period == 0), without a modulo per op.
    const uint64_t period =
        opt.rw_write_period > 0 ? uint64_t(opt.rw_write_period) : 0;
    uint64_t next_write = UINT64_MAX;
    if (period > 0) {
      next_write = (begin + period - 1) / period * period;
    }
    uint64_t local_reads = 0;
    uint64_t local_writes = 0;
    uint64_t local_hits = 0;
    for (uint64_t i = begin; i < end; i++) {
      if (i == next_write) {
        // Above all 15 update versions of this key.
        const uint64_t tag = keys.tag(i) + 256 * (kMaxVersions + 1);
        if (concurrent) {
          rep->InsertKeyValueConcurrently(tag, keys.slice(i), value_slice);
        } else {
          rep->InsertKeyValue(tag, keys.slice(i), value_slice);
        }
        local_writes++;
        next_write += period;
      } else {
        const ParsedInternalKey pik(keys.slice(i), kMaxSeq, kSeekValueType);
        bool found = false;
        rep->GetPIK(read_opts, pik, &found, PikCallback);
        local_hits += found ? 1 : 0;
        local_reads++;
      }
    }
    reads[tid] = local_reads;
    writes[tid] = local_writes;
    hits[tid] = local_hits;
  });
  result.seconds = (NowMicros() - t0) / 1e6;
  result.ops = n;
  uint64_t total_reads = 0, total_writes = 0, total_hits = 0;
  for (int t = 0; t < opt.threads; t++) {
    total_reads += reads[t];
    total_writes += writes[t];
    total_hits += hits[t];
  }
  g_versions += total_writes;
  printf("readwrite reads: %" PRIu64 " writes: %" PRIu64 " hits: %" PRIu64
         "\n", total_reads, total_writes, total_hits);
  return result;
}

PhaseResult RunScan(MemTableRep* rep, bool reverse, int repeat,
                    uint64_t expected) {
  uint64_t visited = 0;
  const uint64_t t0 = NowMicros();
  for (int i = 0; i < repeat; i++) {
    visited += reverse ? ScanReverse(rep) : ScanForward(rep);
  }
  PhaseResult result;
  result.seconds = (NowMicros() - t0) / 1e6;
  result.ops = visited;
  if (visited != expected * (repeat > 0 ? repeat : 1)) {
    fprintf(stderr,
            "scan count mismatch: visited %" PRIu64 " expected %" PRIu64 "\n",
            visited, expected * (repeat > 0 ? repeat : 1));
  }
  return result;
}

void Usage(const char* prog) {
  fprintf(stderr,
          "usage: %s [options]\n"
          "  --bench=LIST         fillseq,fillrandom,readrandom,readseq,"
          "readreverse,update,readwrite\n"
          "  --key_file=PATH      one user key per line (required)\n"
          "  --num=N              number of user keys (default 1000000)\n"
          "  --value_size=N       value bytes (default 8)\n"
          "  --threads=N          threads for fill/read/update/readwrite "
          "(default 1)\n"
          "  --rw_write_period=N  readwrite: one write per N ops (default 10)\n"
          "  --read_seconds=S     point-read phase minimum seconds (default "
          "30)\n"
          "  --scan_repeat=N      scan repetitions (default 5)\n"
          "  --batch_size=N       entries per WriteBatch in fill/update "
          "(default 1)\n"
          "  --cspp_params=JSON   cspp factory params (default 16G mem_cap)\n",
          prog);
}

bool StartsWith(const std::string& s, const char* prefix) {
  return s.rfind(prefix, 0) == 0;
}

int BenchMain(int argc, char** argv) {
  BenchOptions opt;
  for (int i = 1; i < argc; i++) {
    std::string arg = argv[i];
    auto value = [&]() -> std::string {
      const size_t eq = arg.find('=');
      return eq == std::string::npos ? std::string() : arg.substr(eq + 1);
    };
    if (StartsWith(arg, "--bench=")) {
      opt.bench = value();
    } else if (StartsWith(arg, "--key_file=")) {
      opt.key_file = value();
    } else if (StartsWith(arg, "--num=")) {
      opt.num = strtoull(value().c_str(), nullptr, 10);
    } else if (StartsWith(arg, "--value_size=")) {
      opt.value_size = strtoul(value().c_str(), nullptr, 10);
    } else if (StartsWith(arg, "--threads=")) {
      opt.threads = atoi(value().c_str());
    } else if (StartsWith(arg, "--rw_write_period=")) {
      opt.rw_write_period = atoi(value().c_str());
    } else if (StartsWith(arg, "--read_seconds=")) {
      opt.read_seconds = strtod(value().c_str(), nullptr);
    } else if (StartsWith(arg, "--scan_repeat=")) {
      opt.scan_repeat = atoi(value().c_str());
    } else if (StartsWith(arg, "--batch_size=")) {
      opt.batch_size = strtoull(value().c_str(), nullptr, 10);
    } else if (StartsWith(arg, "--cspp_params=")) {
      opt.cspp_params = value();
    } else if (arg == "--help" || arg == "-h") {
      Usage(argv[0]);
      return 0;
    } else {
      fprintf(stderr, "unknown argument: %s\n", arg.c_str());
      Usage(argv[0]);
      return 1;
    }
  }
  if (opt.threads < 1) {
    opt.threads = 1;
  }

  // All preprocessing -- mmap, line splitting and tag computation -- happens
  // here, before any phase is timed.  The timed loops walk the resulting
  // vector<Slice> in order; each thread takes one contiguous range.
  const uint64_t preprocess_t0 = NowMicros();
  if (opt.key_file.empty()) {
    fprintf(stderr, "--key_file is required\n");
    Usage(argv[0]);
    return 1;
  }
  KeySet keys;
  if (!LoadKeyFile(opt.key_file, opt.num, &keys) || keys.size() == 0) {
    fprintf(stderr, "failed to load keys from %s\n", opt.key_file.c_str());
    return 1;
  }
  ComputeTags(&keys);
  opt.num = keys.size();

  const double preprocess_ms = (NowMicros() - preprocess_t0) / 1e3;

  size_t total_key_bytes = 0;
  for (size_t i = 0; i < keys.size(); i++) {
    total_key_bytes += keys.len(i);
  }
  const double avg_key_len = opt.num ? double(total_key_bytes) / opt.num : 0.0;
  printf("backend=cspp num=%" PRIu64 " value_size=%zu threads=%d"
         " key_file=%s avg_key_len=%.1f preprocess_ms=%.1f\n",
         opt.num, opt.value_size, opt.threads, opt.key_file.c_str(),
         avg_key_len, preprocess_ms);

  // MemTable derives arena_block_size = min(1 MiB, write_buffer_size / 8);
  // ToplingDB's default write_buffer_size is 64 MiB, so use 1 MiB.
  Arena arena(1024 * 1024);
  InternalKeyComparator icmp{BytewiseComparator()};
  MemTable::KeyComparator key_cmp(icmp);
  ReadOptions read_opts;
  std::shared_ptr<MemTableRepFactory> factory =
      EasyNewMemTableRep("cspp", opt.cspp_params);
  std::unique_ptr<MemTableRep> rep(
      factory->CreateMemTableRep(key_cmp, &arena, nullptr, nullptr));
  if (rep == nullptr) {
    fprintf(stderr, "failed to create cspp MemTableRep\n");
    abort();
  }

  const size_t rss_before = RssBytes();

  std::string rest = opt.bench;
  bool filled = false;
  while (!rest.empty()) {
    const size_t comma = rest.find(',');
    const std::string name = rest.substr(0, comma);
    rest = comma == std::string::npos ? std::string() : rest.substr(comma + 1);
    if (name.empty()) {
      continue;
    }

    if (name == "fillseq") {
      PrintPhase(name.c_str(), RunFill(rep.get(), opt, keys));
      filled = true;
    } else if (name == "fillrandom") {
      PrintPhase(name.c_str(), RunFill(rep.get(), opt, keys));
      filled = true;
    } else if (name == "readrandom") {
      if (!filled) {
        RunFill(rep.get(), opt, keys);
        filled = true;
      }
      PrintPhase(name.c_str(), RunRandomRead(rep.get(), read_opts, opt, keys));
    } else if (name == "readseq" || name == "readreverse") {
      if (!filled) {
        RunFill(rep.get(), opt, keys);
        filled = true;
      }
      PrintPhase(name.c_str(),
                 RunScan(rep.get(), name == "readreverse",
                         opt.scan_repeat > 0 ? opt.scan_repeat : 1,
                         keys.size()));
    } else if (name == "update") {
      if (!filled) {
        RunFill(rep.get(), opt, keys);
        filled = true;
      }
      PrintPhase(name.c_str(), RunUpdate(rep.get(), opt, keys));
    } else if (name == "readwrite") {
      if (!filled) {
        RunFill(rep.get(), opt, keys);
        filled = true;
      }
      PrintPhase(name.c_str(), RunReadWrite(rep.get(), read_opts, opt, keys));
    } else {
      fprintf(stderr, "unknown benchmark: %s\n", name.c_str());
      return 1;
    }
  }

  const size_t rss_after = RssBytes();
  const size_t index_bytes =
      rep->ApproximateMemoryUsage() + arena.ApproximateMemoryUsage();
  const double index_bk = opt.num ? double(index_bytes) / opt.num : 0.0;
  const double rss_bk = opt.num && rss_after > rss_before
          ? double(rss_after - rss_before) / opt.num
          : 0.0;
  size_t value_overhead = opt.value_size + VarintLength(opt.value_size);
  value_overhead = (value_overhead + 3) & ~size_t(3);
  const double versions_per_key = opt.num ? double(g_versions) / opt.num : 0.0;
  const double payload =
      avg_key_len + versions_per_key * (8.0 + value_overhead);
  printf("memory: index=%zu bytes (%.2f B/key)  rss_delta=%.2f MiB\n",
         index_bytes, index_bk,
         rss_after > rss_before
             ? double(rss_after - rss_before) / 1048576.0
             : 0.0);
  printf("payload: %.2f B/key  struct: index=%.2f B/key  rss=%.2f B/key"
         "  versions/key=%.3f\n",
         payload, index_bk - payload, rss_bk - payload, versions_per_key);
  return 0;
}

}  // namespace ROCKSDB_NAMESPACE

int main(int argc, char** argv) {
  return ROCKSDB_NAMESPACE::BenchMain(argc, argv);
}
