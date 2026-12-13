# ART (X-Engine) vs CSPP (ToplingDB) memtable-index benchmarks.
#
# Two independent programs:
#   art_bench   -- X-Engine ART, built from a polardbx-engine clone
#                  (XE_ROOT).  Only the .o files ARTRep needs are compiled,
#                  straight from that tree; the clone receives one 1-line
#                  compile fix from patches/xengine-compile.patch.
#   cspp_bench  -- ToplingDB cspp MemTableRep, linked against librocksdb.so.
#
# Both programs are built with the same compiler and language standard.

CXX := g++
STD := gnu++17

DBG := -g
OPT := -O2 -DNDEBUG
COMMON_FLAGS := -std=$(STD) -pthread $(DBG) $(OPT) \
  -Wno-unused-parameter -Wno-deprecated-declarations

# ---------------------------------------------------------------------------
# ART: compile the X-Engine sources from the clone
# ---------------------------------------------------------------------------

XE_CLONE ?= ../polardbx-engine-gh
XE_ROOT ?= $(XE_CLONE)/storage/xengine/core
XE_REPO ?= https://github.com/polardb/polardbx-engine.git
XE_BRANCH ?= polardbx-8.0.18
XE_COMMIT ?= 2c1b76d27a63657994871476ecaabb250700533f
XE_PATCH := $(CURDIR)/patches/xengine-compile.patch

XE_FLAGS := $(COMMON_FLAGS) \
  -DOS_LINUX -DROCKSDB_PLATFORM_POSIX \
  -ffunction-sections -fdata-sections \
  -I$(XE_ROOT) -I$(XE_ROOT)/include

# Dependency closure of memtable/artrep.cc, i.e. the production ARTRep path.
# Nothing here is copied; the files are compiled from $(XE_ROOT).
XE_SRCS := \
  memtable/art.cc \
  memtable/art_node.cc \
  memtable/artrep.cc \
  memtable/memtable_allocator.cc \
  db/memtable.cc \
  db/dbformat.cc \
  util/arena.cc \
  util/concurrent_arena.cc \
  util/ebr.cc \
  util/coding.cc \
  util/slice.cc \
  util/to_string.cc \
  util/comparator.cc \
  util/misc_utility.cc \
  util/thread_local.cc \
  util/random.cc \
  logger/logger.cc \
  memory/alloc_mgr.cc \
  memory/mod_info.cc \
  port/port_posix.cc

XE_OBJDIR := xe_obj
XE_OBJS := $(addprefix $(XE_OBJDIR)/,$(notdir $(XE_SRCS:.cc=.o)))

define XE_RULE
$(XE_OBJDIR)/$(notdir $(basename $(1))).o: $(XE_ROOT)/$(1) | $(XE_OBJDIR)
	$(CXX) $(XE_FLAGS) -c $$< -o $$@
endef
$(foreach s,$(XE_SRCS),$(eval $(call XE_RULE,$(s))))

$(XE_OBJDIR):
	mkdir -p $@

# Fetch the pinned X-Engine tree if it is not there yet, then apply the
# compile fix.  An existing clone is used as-is; `make xe-check` verifies it
# is at XE_COMMIT.
$(XE_CLONE)/.git:
	git clone --depth 1 --branch $(XE_BRANCH) --filter=blob:none --sparse \
	  $(XE_REPO) $(XE_CLONE)
	git -C $(XE_CLONE) sparse-checkout set storage/xengine/core
	git -C $(XE_CLONE) checkout $(XE_COMMIT)

xe-clone: $(XE_CLONE)/.git

xe-patch: xe-clone
	@if git -C $(XE_CLONE) apply --check $(XE_PATCH) 2>/dev/null; then \
	  git -C $(XE_CLONE) apply $(XE_PATCH) && echo "applied $(notdir $(XE_PATCH))"; \
	elif git -C $(XE_CLONE) apply --check --reverse $(XE_PATCH) 2>/dev/null; then \
	  :; \
	else \
	  echo "error: $(XE_PATCH) does not apply to $(XE_CLONE)"; exit 1; \
	fi

xe-setup: xe-clone xe-patch xe-check

xe-check: xe-clone
	@test "$$(git -C $(XE_CLONE) rev-parse HEAD)" = "$(XE_COMMIT)" || { \
	  echo "error: $(XE_CLONE) is not at $(XE_COMMIT)"; exit 1; }

art_bench: art_bench.o $(XE_OBJS)
	$(CXX) $(COMMON_FLAGS) -o $@ art_bench.o $(XE_OBJS) \
	  -Wl,--gc-sections -Wl,--no-as-needed -ljemalloc -Wl,--as-needed -lpthread -ldl -lrt

art_bench.o: art_bench.cc
	$(CXX) $(XE_FLAGS) -c $< -o $@

# A fresh clone must receive the compile fix before anything is built.
art_bench.o $(XE_OBJS): $(XE_PATCH) | xe-setup

# ---------------------------------------------------------------------------
# CSPP: ToplingDB
# ---------------------------------------------------------------------------

TOPLINGDB_ROOT ?= ../toplingdb
ROCKSDB_LIB ?= $(TOPLINGDB_ROOT)/librocksdb.so

DB_FLAGS := $(COMMON_FLAGS) \
  -DGFLAGS=1 -DGFLAGS_IS_A_DLL=0 -DOS_LINUX \
  -DROCKSDB_PLATFORM_POSIX -DROCKSDB_LIB_IO_POSIX \
  -DROCKSDB_PTHREAD_ADAPTIVE_MUTEX -DROCKSDB_MALLOC_USABLE_SIZE \
  -DROCKSDB_FALLOCATE_PRESENT -DROCKSDB_RANGESYNC_PRESENT \
  -DROCKSDB_SCHED_GETCPU_PRESENT -DROCKSDB_AUXV_GETAUXVAL_PRESENT \
  -DROCKSDB_NO_DYNAMIC_EXTENSION -DROCKSDB_USE_RTTI \
  -I$(TOPLINGDB_ROOT) -I$(TOPLINGDB_ROOT)/include \
  -I$(TOPLINGDB_ROOT)/sideplugin/rockside/src \
  -I$(TOPLINGDB_ROOT)/sideplugin/topling-zip/src \
  -I$(TOPLINGDB_ROOT)/sideplugin/topling-zip/boost-include \
  -I$(TOPLINGDB_ROOT)/sideplugin/topling-sst/src \
  -I$(TOPLINGDB_ROOT)/sideplugin/topling-zip_table_reader/src

# Auto-detect the release terark libs for whatever clang version built them.
TERARK_LIB_DIR ?= $(firstword $(dir $(wildcard \
    $(TOPLINGDB_ROOT)/sideplugin/topling-zip/build/Linux-*/lib_static/libterark-core-*-r.a)))
TERARK_LIBS := $(firstword $(wildcard $(TERARK_LIB_DIR)/libterark-core-*-r.a)) \
               $(firstword $(wildcard $(TERARK_LIB_DIR)/libterark-zbs-*-r.a))

LDLIBS := -lpthread -ldl -lrt -lz -lbz2 -llz4 -lzstd -lsnappy -lgflags \
          -luring -laio -ljemalloc -lcurl $(TERARK_LIBS)

cspp_bench: cspp_bench.o $(ROCKSDB_LIB)
	$(CXX) $(COMMON_FLAGS) -o $@ cspp_bench.o $(ROCKSDB_LIB) $(LDLIBS)

cspp_bench.o: cspp_bench.cc
	$(CXX) $(DB_FLAGS) -c $< -o $@

# ---------------------------------------------------------------------------

.DEFAULT_GOAL := all

all: art_bench cspp_bench

clean:
	rm -f art_bench cspp_bench art_bench.o cspp_bench.o
	rm -rf $(XE_OBJDIR)

.PHONY: all clean xe-clone xe-patch xe-check xe-setup
