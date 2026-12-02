# 巅峰对决：ToplingDB CSPP vs X-Engine ART

## 引言

X-Engine 是 PolarDB-X（GalaxyEngine）内置的 LSM 存储引擎，ART（Adaptive Radix Tree）是它可选的一种 memtable 结构。

[ToplingDB](https://github.com/topling/toplingdb) 是从 RocksDB 分支出来的高性能 KV 存储，CSPP（Crash-Safe Parallel Patricia）是它的 memtable 结构。

本文把这两个 memtable 放进同一个 C++ 基准，用真实的 Wikipedia 标题作为 key，比较插入、点查、正反向扫描、更新、并发读写与内存占用。

![图 1：29M 个标题、8 线程下的延迟与内存](fig-art-vs-cspp.svg)

图 1 是总览：所有指标都是越低越好，横轴是每次操作的纳秒数，右侧是每 key 的内存占用。后面各节把每一项拆开。

由此可见，X-Engine ART 虽然落后很多，但实际它是 [ToplingDB](https://github.com/topling/toplingdb) CSPP 最能打的对手。

## （一）源码简介

[ToplingDB](https://github.com/topling/toplingdb) 的 CSPPMemTable 是基于底层开源的 [Topling CSPP Trie](https://github.com/topling/topling-zip/tree/master/src/terark/fsa/cspptrie.cpp) 的 [MemTableRep](https://github.com/topling/toplingdb/blob/memtable_as_log_index/include/rocksdb/memtablerep.h) 实现，CSPPMemTable 是 GPL 框架内的私有实现，允许试用。

X-Engine 在 [art.cc](https://github.com/polardb/polardbx-engine/blob/polardbx-8.0.18/storage/xengine/core/memtable/art.cc)、[art_node.cc](https://github.com/polardb/polardbx-engine/blob/polardbx-8.0.18/storage/xengine/core/memtable/art_node.cc) 与 [artrep.cc](https://github.com/polardb/polardbx-engine/blob/polardbx-8.0.18/storage/xengine/core/memtable/artrep.cc) 中使用了 ART。`ARTRep` 是 `MemTableRep` 接口的实现，`ARTFactory` 通过 `memtable_factory=art` 选择；X-Engine 的默认工厂仍是 SkipList（[advanced_options.h](https://github.com/polardb/polardbx-engine/blob/polardbx-8.0.18/include/xengine/advanced_options.h)），ART 是显式可选的实现。

本文的两份代码：

| 实现 | 来源 | 版本 |
|---|---|---|
| ToplingDB CSPP | [cspp-memtable](https://github.com/topling/toplingdb)（GPL 框架内的私有实现，允许试用），trie 在 [fsa](https://github.com/topling/topling-zip/tree/master/src/terark/fsa) | f5df97d0e |
| X-Engine ART | [memtable](https://github.com/polardb/polardbx-engine/tree/polardbx-8.0.18/storage/xengine/core/memtable) | 2c1b76d（`polardbx-8.0.18`） |

许可不同：ToplingDB 主体是 Apache-2.0 + GPL v2；CSPP memtable 组件是 GPL 框架内的私有实现，下载的预编译 .o 允许试用；ART 源文件是 Apache-2.0。

## （二）memtable 的能力与实现

约定缩写：
 - **user key 简称 uk**，**user key 比较器简称 ucmp**
 - **internal key 简称 ik**（ik = uk + 版本标记 tag），**internal key 比较器简称 icmp**

LSM 引擎的 memtable 不是普通容器。它应当具备核心能力：

1. **有序**：范围扫描、前缀扫描要按 ik 顺序输出；
2. **点查**：给定 uk 与快照序号，找到可见版本；
3. **并发写**：多个写入线程同时插入，读线程不被阻塞；
4. **多版本**：同一 uk 的多个 seq 共存，按 seq 倒序可见；
5. **崩溃安全**：ToplingDB 独有 [Crash Safe](https://zhuanlan.zhihu.com/p/2089474695586375583)。

CSPP 与 ART 都是 Patricia Trie，都做路径压缩：连续无分叉的串（公共前缀和中间的串都算）折进节点，都支持无锁读与并发写。两者的树都只按 uk 分叉；差别在于「版本放在哪里」：CSPP 把同一个 uk 的所有版本收进一个版本向量，扫描按 trie DFS 走；ART 把同一 uk 的最新版本挂在该树位置（值指针），所有版本再串进一条横跨整棵树的全局双向链表，扫描沿链表走。

这一条分歧，决定了后文的全部数字。把两边的能力与实现放在一张表里：

| 能力 | ToplingDB CSPP | X-Engine ART |
|---|---|---|
| 点查 | trie 搜索 + 版本向量搜索 | trie 搜索 + 比较 ik |
| 范围 / 反向扫描 | trie DFS 遍历 + 重建 key | 双向链表遍历 |
| 多版本 | 每 uk 一个`版本+Value`向量 | 每版本一个 KV 节点 |
| 并发写 | COW + 原子发布 | OLC + EBR，两阶段提交 |
| 崩溃安全 | Topling 独有 | 不支持 |
| 值存储 | 内联，或指针到 WAL 内 | 内联在值节点 |
| 转化 SST | 支持（memtable 直接转化成 SST） | 不支持 |
| 前缀计数 | 有（prefix_cnt） | 无内建 |
| 比较器 | (Reverse)Bytewise | 树按 uk 字节，排序先比 uk |
| 内存上限 | mmap 预留地址空间 | allocator 计数 |
| 内存计量 | 准确（自报 ≈ RSS） | 不准（自报明显低于 RSS） |

## （三）ToplingDB CSPP：Patricia Trie 加版本向量

### 3.1 节点只有 4 字节

CSPP 是路径压缩的 Patricia Trie。每个节点只有 4 字节，用一个联合体保存计数/类型、final/lazy-free/lock 标志、zpath 长度、两个 label 字节，或子节点下标；代码里有静态断言保证其大小。路径压缩不只压公共前缀，也把中间连续无分叉的串折进一个节点；高位节点最多 256 扇出。

节点不逐个堆分配，而是来自固定容量的 mempool；CSPP 可以整块 mmap 一段地址空间（`mem_cap` 最大 16G），只有真正写入的页才占物理内存。

### 3.2 版本向量，而不是全局链表

CSPP 的 trie 只索引 uk。一个 uk 对应一个版本向量，元素是「版本标记 + value 位置」，按 seq 排序。插入新版本时：

- 容量足够且 seq 更大：原子地追加，一次 store 发布；
- 容量不足：分配新向量、复制旧元素、插入新元素，再原子切换指针，旧向量延迟释放（COW）；
- 相同 ik：拒绝。

这条路径没有跨 key 的链表，也没有前驱锁。插入只锁当前 uk 的版本向量，写者之间的冲突面小。

值有两种存法。本文的基准没有开启 `memtable_as_log_index`，值内联在 mempool 的 entry 里。生产配置可以打开它，此时 entry 只存 WAL 文件号与偏移：短值直接内联，长值留在 WAL。索引里不再保存值的内容。

### 3.3 并发与崩溃安全

CSPP 的并发级别从 `NoWriteReadOnly`、`SingleThreadStrict`、`SingleThreadShared`、`OneWriteMultiRead` 到 `MultiWriteMultiRead`。memtable 使用最高一级：多写多读。

写路径用 copy-on-write 与原子发布：节点更新先写新副本，再用一次 release store 换指针；读路径只沿指针走，不取锁。这套不变量同时给出两个结果：读侧无等待，以及进程在任意时刻崩溃时 mmap 上的 trie 是一致的。Crash-Safe 不是额外加的日志，而是并发读所需结构不变量的副产品。

### 3.4 从 MemTable 到 SST

`memtable_as_log_index` 与 `convert_to_sst=kFileMmap` 配套使用时，memtable 的存储本身就是文件 mmap：

- Active 期间，写入直接落在 mmap 的页上，脏页由内核回写；
- 冻结为 Immutable 时，文件被 truncate 到真实大小；
- ConvertToSST 不扫描 memtable 重建 SST，只在文件尾部追加 SST Footer，并把引用的 WAL 文件硬链接成 blob；
- LSM 树拿到的是一个「内容就是 memtable」的 SST，Flush 被 ConvertToSST 取代；配合 `memtable_as_log_index`，L0 也可以省略。

这条路径是第七节硬盘用量差异的来源。它不在本次索引基准的测量范围内。

## （四）X-Engine ART：内节点 + 值节点 + 全局链

### 4.1 内节点：四种扇出

ART 的内节点按扇出分为 4、16、48、256 四类。实测结构体大小（x86_64）：

| 节点 | sizeof | 子指针数组 | 索引结构 |
|---|---:|---:|---|
| `ARTNodeBase` | 64 | – | 锁、前缀、计数、value_ptr |
| `ARTNode4` | 104 | 4 × 8B | 有序 key 数组，线性查找 |
| `ARTNode16` | 208 | 16 × 8B | SIMD 比较 |
| `ARTNode48` | 704 | 48 × 8B | 256 字节间接表 |
| `ARTNode256` | 2112 | 256 × 8B | 直接下标 |

每个内节点只保存「本层分支的那个字节」，其余公共部分放在前缀里。前缀不超过 16 字节时内联在节点内，超过则单独分配。节点上的 `value_ptr_` 处理一种特殊情况：一个 key 是另一个 key 的前缀。这时前缀链的末端没有独立的值节点，值挂在内节点的 `value_ptr_` 上。

### 4.2 值节点、版本链与比较

`ARTValue` 只有两个 8 字节原子量，再加变长的 entry：

```
prev_and_commit_ : 1 bit commit flags + 63 bit prev
next_and_lock_   : 1 bit lock flag    + 63 bit next
entry_[]         : varint32(ikey_len) | internal_key | varint32(value_len) | value
```

因为 ART 使用路径压缩（代码注释称 suffix compression），内节点只保留公共前缀、不保留完整 key，所以值节点必须保存完整的 ik：它直接保存 memtable 的原始编码，扫描时原样交给上层。

所有值节点按 ik 顺序串成一条带哨兵的双向链表。这条链表同时承担三件事：范围扫描、同一 uk 的版本排序、以及反向遍历。

版本放在哪里、比较的到底是什么，是两个容易含糊的点：

- **树只按 uk 分叉。** ik 末尾的版本标记（seq 与类型）不参与树的路径：插入和查找都只沿 uk 的字节下行，路径压缩也只压 uk 的公共前缀。同一 uk 的多个版本共享同一条树路径，不会各占一个叶子。
- **叶子存的是最新版本的入口。** 最新版本节点挂在该 uk 的树位置；写入更新的版本时，入口改为指向新节点。同一 uk 的多版本是全局双向链表的一个切片，从入口沿链表向后走就是「新 → 旧」；取某个快照的可见版本，就是从入口向后找第一个 seq 不高于快照的节点。一个 uk 是另一个的前缀时，前缀键的值直接挂在内节点上，不需要独立叶子，因此也不会出现版本标记与下一个 uk 的字节比较的情况。
- **跨 uk 的顺序由 icmp 决定，而且它先比 uk。** ART 的版本排序与 seek 都走 icmp。icmp 的定义是：先调 ucmp 比较 uk，uk 相等才比末尾的版本标记，seq 大的在前（降序）。所以比较调用在字面上看不出层次，但第一步一定是 ucmp——不同 uk 之间的顺序和边界完全由这一步决定，版本标记只在 uk 相等之后才有意义。

### 4.3 并发：乐观锁耦合加 EBR

内节点的锁信息压在一个 64 位原子量里：节点类型、版本号、写锁位、废弃位。读路径不加锁，只读版本号，读完再校验一次；写路径用 CAS 升级写锁。版本在写期间变化，读者重试。重试超过 3 次就让出 CPU，否则原地自旋。

插入分两段：

1. 沿 uk 的字节下行，必要时分裂前缀、扩张节点（4→16→48→256）；
2. 把新值节点插入全局链表：先锁住前驱，再向后找到正确位置，改四个指针，最后置提交位。

树上的插入与链表上的插入不是一次原子操作。读者等待提交位，写者用链表指针上的锁位阻止其他写者看到中间状态。这是两阶段提交在内存结构上的最小化实现。

节点扩张会退休旧节点。旧节点不能立刻释放，否则并发读者会踩到已释放内存。X-Engine 用 EBR（epoch-based reclamation）延迟回收：读者进入临界区时记录 epoch，写者把退休节点挂进 limbo 链表，等到没有读者停留在旧 epoch 才真正释放。每次插入都包在 EBR 临界区里。

### 4.4 一次插入要做什么

按上面的路径，一次 ART 插入至少包含：

- 一次 EBR 进入/离开；
- 沿树下行，逐层读节点、比前缀、CAS 锁；
- 一次值节点分配（在 X-Engine 中走 `MemTableAllocator`，即 ConcurrentArena）；
- 链表插入：锁前驱、可能向后扫描、改四个指针、置 commit；
- 可能的节点分裂与扩张，以及退休旧节点。

这些步骤没有一步是多余的；它们共同定义了 ART 在写路径上的成本。

## （五）基准

### 5.1 方法

基准程序在 https://github.com/topling/art-vs-cspp-bench。

输入用仓库附带的 Wikipedia 标题：去重排序后 29,381,583 个唯一标题，550 MB，平均 18.6 字节，最长 255 字节；`./prepare_data.sh` 负责解压并生成 1M/10M/29M 三档输入。每档一个单文件：mmap 一次、原地切成 key 切片；打乱在文件里预先完成，计时循环顺序读 mmap，不做随机下标跳转，多线程时每线程一个连续区间；mmap、切分与 tag 计算都在计时开始前完成。

相位覆盖顺序/随机插入、点查、正/反向扫描、更新与并发读写。点查按同一份打乱文件读同一批 key，全部命中；扫描单线程读取每个 entry 的 key 与 value；更新为每个 key 写 15 个新版本；读写是每 10 个操作写 1 个新版本的 9:1 混合负载。主矩阵逐条插入，另有每线程 100 条一个 WriteBatch 的档位。线程数取 1/2/4/8/16/32；点查至少运行 30 秒，扫描重复 5 次，进程级重复 3 次取中位数。

两个后端是两个独立程序（`cspp_bench`、`art_bench`），各自 main 与统计代码，不共享后端代码。CSPP 走生产的 memtable 插入/点查接口；ART 走生产的 ARTRep 路径：值节点来自 ConcurrentArena（经 MemTableAllocator），内节点走 AllocMgr，点查用 uk + 快照 seq 构造 ik；每次 fill/update 后执行一次 EBR 回收。

机器：Intel Xeon E5-2682 v4，32 核 64 线程，125 GB 内存，Ubuntu 24.04（WSL2），g++ 13.3，`-std=gnu++17 -O2 -DNDEBUG`，两侧都链接 jemalloc。两个程序用同一个编译器构建：`cspp_bench` 不包含 X-Engine 头，`art_bench` 不包含 ToplingDB 头。数据生成、构建与全部矩阵都在本机完成；CSPP 侧链接本机构建的 ToplingDB `librocksdb.a`，公开复现可改用 trial 对象，不依赖私有 topling-rocks。

ART 源码不复制进基准仓库：构建时从 GitHub `polardb/polardbx-engine` 的 `polardbx-8.0.18` 分支、固定提交 `2c1b76d` 克隆，只编译 `memtable/artrep.cc` 依赖的 .o（`art.cc`、`art_node.cc`、`artrep.cc`、`db/memtable.cc`、`db/dbformat.cc`、`util/*`、`logger`、`memory`、`port`），其余文件一行不改。

`polardbx-8.0.18` 是 GitHub 上最后一个包含 `storage/xengine` 的分支；`polardbx-8.0.32` 起 X-Engine 已从仓库移除。ART 文件本身更早：`art.cc`/`art.h`/`artrep.cc` 最后修改于 2021-09-14，`art_node.*` 于 2021-10-21；原 GalaxyEngine 仓库的首个公开版本（2021-10-18）已包含同一套 ART 代码，这些文件与 8.0.18 分支逐字节一致（git blob 相同）。

唯一的补丁是 [xengine-compile.patch](https://github.com/topling/art-vs-cspp-bench/blob/main/patches/xengine-compile.patch)，改动只有一行：

```diff
 typedef std::basic_string<char, std::char_traits<char>,
-    const stl_adapt_allocator<char>> xstring;
+    stl_adapt_allocator<char>> xstring;
```

`memory::xstring` 的 allocator 多写了一个 `const`；libstdc++ 12 起会直接拒绝这种写法（`allocator_traits<A>::rebind_alloc<A::value_type> must be A`），只有 GCC 11 及更早的旧头文件放行。去掉 `const` 不改变任何分配行为，是让这段 2021 年的代码在新工具链上编译通过的最小改动；除此之外没有动 ART 的算法、数据结构或并发逻辑。

边界：32 核本机、无压缩、无 WAL、值内联；扫描是单线程的，线程数作用于插入、点查、更新与读写的混合负载；读写使用同一份打乱文件的同一顺序，读会带上写之后的缓存状态，点查数字可能略偏乐观；ART 取 GitHub polardbx-engine `polardbx-8.0.18` 分支（固定提交 2c1b76d），ART 文件自 2021-10-21 后未变。第七节的磁盘与崩溃安全分析是机制分析，不是本文基准测出的数字。

### 5.2 结果一：10M 标题，value 8B

![图 2：10M 标题四个指标随线程数变化](fig-latency-threads.svg)


`readseq` 与 `readreverse` 都是单线程全量扫描，不随线程数变化（见 图 3 与 图 7），逐个读取 entry 的 key 与 value；`update` 在 fill 之后为每个 key 写入 15 个新版本；`readwrite` 是 9:1 的并发读/写，`Bytes/KV` 含 update 与 readwrite 写入的新版本。这组数据是逐条插入（batch=1）；每线程 100 条一个 WriteBatch 的写档见 6.8。

### 5.3 结果二：顺序插入

![图 3：顺序插入的扫描（1M、10M 与 29M）](fig-seq-size.svg)

## （六）数字背后的结构

### 6.1 写：CSPP 更快

CSPP 的插入是一次 Patricia 下行与节点创建；同一 uk 的新版本追加到版本向量，通常是一次原子 store，容量不足时做一次 COW 切换。ART 的每一次插入都要进/出 EBR 临界区，对树节点做 OLC 读锁与 CAS，走一次前缀比较与可能的节点分裂，最后锁住链表前驱做四指针改写。CSPP 没有全局链表，没有前驱锁，没有 EBR。

![图 4：写路径耗时随线程数变化](fig-write-lines.svg)

标题平均 18.6 字节、公共前缀多，前缀比较与键复制占写成本的相当一部分，ART 的固定结构开销（EBR、OLC、链表锁）因此被摊薄。写路径的差距取决于键的形状，不是一个常数。

### 6.2 更新：CSPP 更快

更新是「同一 uk 的新 seq」。CSPP 只向该 uk 的版本向量追加一条「版本标记 + value 位置」，key 由 Patricia 路径承担，不复制；ART 要为每个新版本分配一个完整值节点，标题与 tag 一起抄进 entry，再插进全局链表的正确位置。键越长，ART 的复制成本越高。

![图 5：更新耗时随数据量变化](fig-update-size.svg)

版本的组织方式在这里再次显形：全局链表让扫描便宜、让插入与更新变贵；版本向量让插入便宜、让扫描变贵。

### 6.3 点查：CSPP 领先

![图 6：点查耗时随线程数变化](fig-point-threads.svg)

点查是 CSPP 的强项：各规模、各线程下 CSPP 基本都更快，工作集越大差距越明显，只有在 1M 的高线程档位上两者基本打平。工作集超过最后一级 cache 后，树高只有常数级，决定成本的是每次查找触碰多少 cache line、能带走多少有用字节；ART 的内节点与版本链节点都要额外触碰内存，这是它落后的来源。

### 6.4 扫描：DFS 对阵双链表

CSPP 的扫描是 DFS 遍历：沿 Patricia Trie 下行，并在过程中重建 key。树里存的是路径与分支字节，不是完整 key。重建的字节数随 key 长度走，value 还要经过版本向量与 entry 的间接。

ART 的全量扫描就是沿双向链表走一遍：每个值节点自带完整的 ik 与 value，沿链表走一次指针跳转，没有树的下行，也没有 key 的重建。

随机插入的树上，正序与反向几乎对称：

![图 7：扫描耗时随数据量变化](fig-scan-size.svg)

在随机树上，ART 的链表扫描明显快于 CSPP 的 DFS；两个方向没有明显差别。

顺序插入的树上，扫描见 图 3：ART 的两个方向都明显快于 CSPP，来源是节点的顺序分配。此时没了内存墙，ART 直接链表无需 DFS 计算的优势就彻底展露出来了。

### 6.5 内存：CSPP 更少更准

内存有两个口径：索引自己报告的 live 内存（index Bytes/KV），和进程 RSS 增量。跨 backend 比较用 RSS——它把 allocator 元数据、EBR 滞留节点、每线程 arena 都算进去，才是实际内存占用量。

fill-only（还没有写 update/readwrite 的新版本）的 RSS：

![图 8：fill-only 的 RSS（8 线程）](fig-mem-size.svg)

CSPP 的 RSS 与自报几乎相等；ART 的 RSS 明显高于自报，差额是 EBR 尚未回收的退休内节点、allocator 元数据与每线程 1MB arena block。RSS 口径下，CSPP 在每个规模都明显低于 ART，规模越大差距越大。

为什么 ART 每 key 的内存更高：

- CSPP 的版本向量只存 tag 与 value 位置，key 由 Patricia 路径在扫描时重建；ART 每个版本的值节点保存完整 ik：平均 18.6 字节标题加 8 字节 tag，再加 16 字节的链表指针；
- CSPP 的路径压缩把无分支段折进 4 字节节点，zpath 在 mempool 里只存一份；ART 的内节点按层保存前缀，前缀超过 16 字节单独分配，标题的长公共前缀会在每个分支节点各存一份；
- 标题的字母表与分支形态让 ART 的高扇出节点更多，`ARTNode256` 本体就是 2112 字节。

把载荷扣掉，剩下的才是结构本身：

![图 9：去掉载荷后的结构开销](fig-struct-size.svg)

载荷按 entry 编码算：uk 18.6 B + tag 8 B + valuelen 的 varint + value，value 字段向上对齐到 4 字节；value 8 时 1 + 8 = 9 对齐到 12，合计 38.6 Bytes/KV。

fill-only 时，扣掉载荷后的 index 结构与 RSS 结构，ART 都是 CSPP 的数倍，规模越大倍数越高；总内存的差距主要来自结构，而不是 key/value 本身。具体数值见图 9。

含 update 与 readwrite 新版本的主矩阵也一样：CSPP 的 RSS 总量明显更低，结构开销的倍数更大。具体数值见图 8、图 9。

Bytes/KV 用来看结构，RSS 用来看实际占用。两者方向一致，但 ART 的 EBR 滞留让 RSS 比自报高出一截，真实差距比 index 口径更大。

### 6.6 并发扩展

![图 10：t8/t1 与 t32/t1 的加速比](fig-scale-size.svg)

32 核本机上，两个实现都随线程数扩展：ART 在 16 线程后增长放缓，CSPP 到 32 线程仍在明显下降；线程越多，两者的差距越大（见图 10）。

### 6.7 并发读写：CSPP 领先

真实负载不是纯写或纯读。`readwrite` 让 `--threads` 个线程同时跑 9:1 的读/写混合：每 10 个操作写一个新版本，其余 9 个点查原始版本。

![图 11：并发读写耗时随线程数变化](fig-rw-threads.svg)

混合读写的胜负与点查同向：CSPP 在各规模都快于 ART，线程越多领先越多；9:1 里的写是便宜的版本追加，混合成本与纯读接近（见图 11）。

差距没有被并发抹平：CSPP 的写者用一次 release store 发布，读侧不写共享状态；ART 的写者与读者通过 OLC 版本与 EBR 临界区交互。真实 DB 的写入与读写在时间上是重叠的，这一档比单独的 `fillrandom` 与 `readrandom` 更接近线上。

### 6.8 WriteBatch：收益因档位而异

真实写入不是一条一条进 memtable，而是一个 WriteBatch 携带多条。ToplingDB 的写入路径按 batch 维护 hint：同一个 batch 对每个 memtable 复用同一个写提示，batch 结束释放。CSPP 用一次带提示的插入获取并钉住写 token，batch 内后续条目复用它；没有提示时，每条插入都要经过一次 token 的获取与释放。

把每线程的写改成 100 条一个 batch（seq 在 batch 内连续，等价于 WriteBatch 的 seq 分配）。b1 与 b100 用同一份二进制、同一个 `mem_cap`、同一组 key 文件，各跑三遍取中位数。两者与 5.2 的逐条数字来自同一台机器、同一份二进制，可以直接横向看。

![图 12：update 的 b1 与 b100](fig-batch-size.svg)

b100 相对 b1 的收益并不稳定：update 在部分档位变快、部分档位反而变慢；fill 也没有一致方向。token 的 acquire/release 相对一次插入本身不贵，收益主要来自 update 路径上的多次版本追加；fill 的条目各不相同，batch 更多是流程对齐。

内存与 batch 无关：

![图 13：b1 与 b100 的 RSS](fig-batch-mem.svg)

b1 与 b100 的 RSS 差异很小：batch 只改变 writer token 的生命周期，不改变索引里的条目。fill-only 与主矩阵的内存口径不同，不能直接跨表比较；CSPP 与 ART 的内存差距远大于 batch 的影响。

## （七）硬盘文件：内存之外

本次基准只测索引层，不测磁盘。但两种设计在硬盘上的差别是结构性的，值得单独写清楚。

### 7.1 ToplingDB：MemTable 直接变成 SST

CSPP 的 `convert_to_sst=kFileMmap` 把 memtable 本身放在文件 mmap 上。冻结后：

- 文件 truncate 到真实大小；
- ConvertToSST 只在文件尾追加 SST Footer；
- 引用的 WAL 文件硬链接成 blob，SST 的元数据记录值引用与 WAL 编号；
- Flush 被 ConvertToSST 取代，数据不再从 memtable 抄一遍到 SST；配合 `memtable_as_log_index`，L0 也可以省略。

结果有四条：

1. **少一次计算**：无需物理 flush，不扫描 memtable，也不构建 SST；
2. **少一次拷贝**：memtable 的页就是 SST 的页；
3. **少一份内存**：旧 SuperVersion 引用 memtable 时，SST 与 memtable 共享同一份 page cache，而不是各占一份；
4. **少一次 IO**：如果 SST 在脏页回写前就被 Compaction 删除，内核不必把这些页写回磁盘（ext4 语义；xfs 在 close 时会顺带 fsync）。

再叠加 `memtable_as_log_index`：value 不再复制进 memtable，大 value 只在 WAL 中存一份，索引里存 LogRef。硬盘上的逻辑数据从「WAL + SST 两份」变成「WAL 一份 + SST 元数据」，写放大随之下降。

这不是「CSPP 这个数据结构省磁盘」，而是「CSPP 的 mmap 布局让 Flush 可以退化成追加 Footer」。索引结构与写路径在这里是耦合的，不能拆开看。

ConvertToSST 的发布走 manifest 的原子切换：转换中途崩溃时，未发布的 SST 不会被看到，恢复仍走 WAL。

### 7.2 X-Engine：WAL 加 Flush 加 Compaction

ART 是纯内存索引。一次写入在磁盘上的路径仍是：

1. WAL 顺序写；
2. memtable 冻结后 Flush 成 SST；
3. SST 之间再做层间 Compaction，按层重写。

ART 改变的是第 2 步之前的内存结构，不改变第 2、3 步的数据流。写入时同一份逻辑数据至少要写两遍：WAL 一份，Flush 生成的 SST 一份，再叠加 Compaction 的重写。写放大由 LSM 的层数与合并策略决定，与 memtable 用 ART 还是 SkipList 无关。

### 7.3 崩溃安全

CSPP 的崩溃安全来自并发不变量：COW 写新副本、release store 换指针、读侧只沿指针走。任意时刻 mmap 上都是一棵一致的 Patricia Trie；进程崩溃后，文件里留下的是某个一致的历史版本。

ART 是纯内存索引，本身没有崩溃一致的结构：进程崩溃后树、值节点、链表全部消失，恢复靠 X-Engine 的 WAL 重放。表格里的「不支持」指索引本身不提供，而不是数据会丢。

需要区分索引结构的崩溃一致与数据的持久化：CSPP 保证前者，后者仍由 WAL 的 fsync 决定；`memtable_as_log_index` 把值留在 WAL、索引存 LogRef，把索引持久化变成「WAL + 可重建索引」。

## （八）结论

**CSPP 的取舍**：用版本向量与 4 字节节点换写入与内存，用 Patricia 的路径压缩把点查维持在同等水平，用 crash-safe 的 mmap 布局换 ConvertToSST 与 L0 省略。代价是扫描要重建 key，且只支持 Bytewise/ReverseBytewise 两种 ucmp。它适合写密集、点查为主、同时希望降低 flush 与磁盘写放大的负载。

**ART 的取舍**：用一条全局双向链表换反向遍历与顺序扫描，用 OLC+EBR 换并发读不阻塞，用完整键值内联换扫描时不做 key 重建。代价是写路径更长、内存更高，点查也落后（1M 高线程基本打平）。它适合读多写少、范围扫描占比高的负载，或者已经把 ART 集成进引擎、能接受其写放大的系统。

**结构不能脱离引擎评价**。CSPP 的 mmap、COW、ConvertToSST，与 ToplingDB 的 L0 省略是一套；ART 的链表、EBR、两阶段提交，与 X-Engine 的 Flush/Compaction 是一套。把它们从各自的引擎里抽出来只比「插入平均耗时（ns/op）」，会漏掉一半的设计意图；本文把索引层单独量化，再在第七节把写路径补回去。

## （九）复现

仓库：https://github.com/topling/art-vs-cspp-bench

仓库里的 `prepare_data.sh` 生成各规模 key 文件，`make xe-setup` 克隆并 pin polardbx-engine、应用唯一补丁，`make` 构建 `cspp_bench` 与 `art_bench`，`run_bench.sh` / `run_batch.sh` / `run_rss.sh` 跑矩阵，`summarize.py` 汇总；完整构建命令见 `README.md`。

本文数字全部来自本机的 3 次重复中位数，不使用 CI 数据；`ci.yml` 在 GitHub Actions 上做完整构建与双后端 smoke，`matrix.yml` 只用于在同等硬件上可选地复现完整矩阵（GitHub 托管 runner 的核数不同，不能与本文数字直接比较）。

ART 源码直接取自 polardbx-engine 的固定提交，只应用 [xengine-compile.patch](https://github.com/topling/art-vs-cspp-bench/blob/main/patches/xengine-compile.patch) 这一行编译修复；仓库不保存 ART 源码副本，也没有替身实现。基准两侧的 entry 编码、key 序列、线程划分与内存统计口径一致。

## （十）相关文档

- ToplingDB CSPP：[cspp_memtable.cc](https://github.com/topling/toplingdb)（GPL 框架内的私有实现，允许试用）；[CSPP-MemTable（wiki）](https://github.com/topling/rockside/wiki/CSPP-MemTable)
- X-Engine ART：[art.cc](https://github.com/polardb/polardbx-engine/blob/polardbx-8.0.18/storage/xengine/core/memtable/art.cc)、[art_node.cc](https://github.com/polardb/polardbx-engine/blob/polardbx-8.0.18/storage/xengine/core/memtable/art_node.cc)、[artrep.cc](https://github.com/polardb/polardbx-engine/blob/polardbx-8.0.18/storage/xengine/core/memtable/artrep.cc)；X-Engine 论文（SIGMOD 2019）
- 基准：https://github.com/topling/art-vs-cspp-bench（`README.md`、`run_bench.sh`、`summarize.py`）
