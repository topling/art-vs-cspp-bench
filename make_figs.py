#!/usr/bin/env python3
"""Regenerate the article figures from results/ (run summarize.py first).

Usage:  python3 summarize.py results
        python3 make_figs.py results article

Every figure is a standalone SVG.  Style rules:
  * text is pure black; gray is only used for lines, grids and axes
  * axes start at 0; left and right axes share the same gridlines
  * series use the PowerPoint theme dark accents

Missing data is skipped, so a partial results/ directory only refreshes the
figures it can build.
"""
import math
import os
import re
import sys

FONT = 'Noto Sans CJK SC, Source Han Sans SC, sans-serif'
ART = '#C55A11'
CSPP = '#2F5597'
THIRD = '#548235'
PAYLOAD = '#548235'
TEXT = '#000000'
GRID = '#E5E7EB'
AXIS = '#6B7280'
RATIO = '#374151'

# summarize.py 输出的列顺序；get() 用它把列名映射成下标
COLS = ['fill', 'read', 'scan', 'rev', 'update', 'rw', 'index', 'payload',
        'struct_index', 'rss_mib', 'rss_bk', 'struct_rss']
SIZES = [(1_000_000, '1M'), (10_000_000, '10M'), (29_000_000, '29M')]


def parse_summary(path):
    """解析 summarize.py 的表格：键为 (kind, backend, num, threads)。"""
    rows = {}
    for line in open(path):
        m = re.match(r'\| (\w+) \| (art|cspp) \| (\d+) \| (\d+) \| (\d+) \| (.*) \|', line)
        if not m:
            continue
        kind, backend, num, v, threads, rest = m.groups()
        vals = [x.strip() for x in rest.split('|')]
        rows[(kind, backend, int(num), int(threads))] = vals
    return rows


def get(rows, kind, backend, num, threads, col):
    """取一个中位数；缺失返回 None（缺数据的图会被跳过）。"""
    r = rows.get((kind, backend, int(num), int(threads)))
    if r is None:
        return None
    try:
        v = float(r[COLS.index(col)])
    except (ValueError, KeyError):
        return None
    return v


def ratios(a, b):
    return [x / y if x and y else None for x, y in zip(a, b)]


# ---------------------------------------------------------------------------
# SVG primitives
# ---------------------------------------------------------------------------

# ---- SVG 基本元素 -------------------------------------------------------
# 规范：文字一律纯黑；灰色只用于线条/网格/坐标轴。

def text(x, y, s, size=28, anchor='start', bold=False):
    w = ' font-weight="bold"' if bold else ' font-weight="normal"'
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" '
            f'font-size="{size}" fill="{TEXT}" text-anchor="{anchor}"{w}>{s}</text>')


def line(x1, y1, x2, y2, color=AXIS, width=1.5, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ''
    return (f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{color}" stroke-width="{width}"{d}/>')


def poly(pts, color, width=4, dash=None, marker=None):
    """折线 + 数据点；marker：circle（默认）/ square（反向扫描）/ ring（倍数线）。"""
    d = f' stroke-dasharray="{dash}"' if dash else ''
    out = ['<polyline points="' + ' '.join(f'{x:.1f},{y:.1f}' for x, y in pts) +
           f'" fill="none" stroke="{color}" stroke-width="{width}"{d} '
           'stroke-linejoin="round"/>']
    for x, y in pts:
        if marker == 'square':
            out.append(f'<rect x="{x-4:.1f}" y="{y-4:.1f}" width="8" height="8" fill="{color}"/>')
        elif marker == 'ring':
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="white" stroke="{color}" stroke-width="2"/>')
        else:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{color}"/>')
    return out


def nice_axis(vmax, ticks=5):
    """给左轴选 1/2/2.5/5 系列的整值步长，返回 (step, 画到的上限)。"""
    if not vmax or vmax <= 0:
        return 1.0, 5.0
    mag = 10 ** math.floor(math.log10(vmax / ticks))
    best = None
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        n = max(2, math.ceil(vmax / step - 1e-9))
        score = (abs(n - ticks), -n)
        if best is None or score < best[0]:
            best = (score, step, step * n)
    _, step, ymax = best
    return step, ymax


def ratio_axis(maxr, nticks):
    """右轴倍数的上限：与左轴同样多的刻度，步长取整值。"""
    for st in (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6,
               0.8, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 8.0, 10.0):
        if st * (nticks - 1) >= maxr - 1e-9:
            return st * (nticks - 1), st
    st = math.ceil(maxr * 10) / 10 / max(1, nticks - 1)
    return st * (nticks - 1), st


def fmt_num(v, step):
    """按步长决定小数位：整步长不小数，0.5 一步一位，0.25 一步两位。"""
    if abs(step - round(step)) < 1e-9:
        return f'{v:.0f}'
    if abs(step * 10 - round(step * 10)) < 1e-9:
        return f'{v:.1f}'
    return f'{v:.2f}'


def legend(items, x=820, y=44, cols=2, row=34, colw=190):
    """图例：每条先画一小段同线型的样线，再写标签。items: [(label,color,dash,width)]"""
    out = []
    for i, (label, color, dash, width) in enumerate(items):
        cx = x + (i % cols) * colw
        cy = y + (i // cols) * row
        out.append(line(cx, cy - 10, cx + 40, cy - 10, color, width, dash))
        out.append(text(cx + 50, cy, label, 28))
    return out


def header(o, title, subtitle, w, h):
    """画布 + 标题；subtitle 只在还需要文字说明线型时传。"""
    o.append('<?xml version="1.0" encoding="UTF-8"?>')
    o.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
             f'viewBox="0 0 {w} {h}">')
    o.append(f'<rect width="{w}" height="{h}" fill="white"/>')
    o.append(text(40, 52, title, 34, bold=True))
    if subtitle:
        o.append(text(40, 92, subtitle, 28))


def axis_panel(o, x0, y0, w, h, ymax, ystep, rmax):
    """画网格和左右轴。

    关键约束：左右轴刻度共用同一批水平网格线。左轴按数值等分，
    右轴在同样的 y 位置按 0..rmax 等分，所以两边刻度数永远一致。
    返回网格线的 y 坐标列表。
    """
    n = max(1, round(ymax / ystep))
    out = []
    ys = []
    for i in range(n + 1):
        y = y0 + h - h * i / n
        ys.append(y)
        out.append(line(x0, y, x0 + w, y, GRID, 1.5))
        out.append(text(x0 - 15, y + 10, fmt_num(ymax * i / n, ystep), 28, 'end'))
        rv = rmax * i / n
        out.append(line(x0 + w, y, x0 + w + 6, y, AXIS, 1.5))
        out.append(f'<text x="{x0 + w + 12:.1f}" y="{y + 10:.1f}" font-family="{FONT}" '
                   f'font-size="28" fill="{TEXT}" text-anchor="start" font-weight="normal">'
                   f'{fmt_num(rv, rmax / n)}<tspan font-size="20">×</tspan></text>')
    out.append(line(x0, y0, x0, y0 + h, AXIS, 1.5))
    out.append(line(x0 + w, y0, x0 + w, y0 + h, AXIS, 1.5))
    o.extend(out)
    return ys


def cat_x(x0, w, n, i):
    return x0 + w * i / (n - 1) if n > 1 else x0 + w / 2


def draw_cat_x(o, x0, w, labels, y):
    for i, lab in enumerate(labels):
        x = cat_x(x0, w, len(labels), i)
        o.append(line(x, y, x, y + 6, AXIS, 1.5))
        o.append(text(x, y + 38, lab, 28, 'middle'))


# ---------------------------------------------------------------------------
# Generic line figure
# ---------------------------------------------------------------------------

def line_figure(rows, name, title, subtitle, xvals, xlabels, series, ratio_series,
                xlabel, legend_items, outdir):
    """通用的单面板折线图。

    series:       [(values, color, dash, marker)]，左轴（平均耗时 / 内存等）
    ratio_series: [(values, color, dash)]，右轴倍数，值为 ART/CSPP
    """
    usable = [s for s in series if any(v is not None for v in s[0])]
    if not usable:
        print(f'skip {name}: no data')
        return
    W, H = 1200, 620
    o = []
    header(o, title, subtitle, W, H)
    o.extend(legend_items)
    x0, y0, w, h = 200, 150, 880, 370
    vmax = max(v for s in usable for v in s[0] if v is not None)
    ystep, ymax = nice_axis(vmax)
    maxr = max((r for s in ratio_series for r in s[0] if r is not None), default=1.0)
    rmax, _ = ratio_axis(maxr, round(ymax / ystep) + 1)
    axis_panel(o, x0, y0, w, h, ymax, ystep, rmax)
    xs = [cat_x(x0, w, len(xvals), i) for i in range(len(xvals))]
    draw_cat_x(o, x0, w, xlabels, y0 + h)
    o.append(text(x0 + w / 2, y0 + h + 80, xlabel, 28, 'middle'))
    for values, color, dash, marker in usable:
        pts = [(x, y0 + h - v / ymax * h) for x, v in zip(xs, values) if v is not None]
        o.extend(poly(pts, color, 3.5, dash, marker))
    for values, color, dash in ratio_series:
        pts = [(x, y0 + h - r / rmax * h) for x, r in zip(xs, values) if r is not None]
        if pts:
            o.extend(poly(pts, color, 2.5, dash, 'ring'))
    o.append('</svg>')
    with open(os.path.join(outdir, name), 'w') as f:
        f.write('\n'.join(o) + '\n')
    print('wrote', name)


def series_from(rows, kind, backend, num, threads, col):
    return [get(rows, kind, backend, n, threads, col) for n, _ in SIZES]


def threads_of(rows, kind, num):
    ts = sorted({t for (k, b, n, t) in rows if k == kind and n == num})
    return ts


# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------

def fig_overview(rows, outdir):
    """图 1：29M/8 线程的延迟条形图 + 内存堆叠条（载荷 + 结构）。"""
    be_vals = {}
    for be in ('art', 'cspp'):
        vals = [get(rows, 'wiki', be, 29_000_000, 8, c)
                for c in ('fill', 'read', 'scan', 'rev', 'update', 'rw')]
        rss = get(rows, 'wiki', be, 29_000_000, 8, 'rss_bk')
        pay = get(rows, 'wiki', be, 29_000_000, 8, 'payload')
        if any(v is None for v in vals) or rss is None or pay is None:
            print('skip fig-art-vs-cspp: no data')
            return
        be_vals[be] = (vals, rss, pay)
    W, H = 1200, 700
    o = []
    header(o, '29M 个 Wikipedia 标题，8 线程', '延迟 ns/op、内存 Bytes/KV，均为越低越好', W, H)
    o.extend(legend([('CSPP（ToplingDB）', CSPP, None, 4),
                     ('ART（X-Engine）', ART, None, 4)], 790, 54, 1))
    names = ['插入', '点查', '正序扫描', '反向扫描', '更新', '并发读写']
    x0, x1 = 230, 790
    vmax = max(max(be_vals['art'][0]), max(be_vals['cspp'][0]))
    step, axmax = nice_axis(vmax)
    for i, name in enumerate(names):
        y = 140 + i * 56
        o.append(text(215, y + 22, name, 28, 'end'))
        for j, be in enumerate(('cspp', 'art')):
            v = be_vals[be][0][i]
            w = (x1 - x0) * v / axmax
            color = ART if be == 'art' else CSPP
            o.append(f'<rect x="{x0}" y="{y + j * 28}" width="{w:.1f}" height="26" rx="3" fill="{color}"/>')
            o.append(text(x0 + w + 6, y + j * 28 + 20, f'{v:.1f}', 24))
    o.append(line(x0, 140 + 6 * 56 + 4, x1, 140 + 6 * 56 + 4, AXIS, 1.5))
    o.append(line(x0, 140, x0, 140 + 6 * 56 + 4, AXIS, 1.5))
    n = round(axmax / step)
    for i in range(n + 1):
        x = x0 + (x1 - x0) * i / n
        o.append(line(x, 140 + 6 * 56 + 4, x, 140 + 6 * 56 + 10, AXIS, 1.5))
        o.append(text(x, 140 + 6 * 56 + 38, fmt_num(axmax * i / n, step), 28, 'middle'))
    # memory: payload + struct, RSS bytes/key
    mx0, mw = 850, 230
    o.append(text(mx0, 160, '内存占用（Bytes/KV）', 28, bold=True))
    for j, be in enumerate(('art', 'cspp')):
        _, rss, pay = be_vals[be]
        y = 210 + j * 70
        pw = mw * pay / max(be_vals['art'][1], be_vals['cspp'][1])
        sw = mw * (rss - pay) / max(be_vals['art'][1], be_vals['cspp'][1])
        o.append(text(mx0 - 10, y + 20, 'ART' if be == 'art' else 'CSPP', 28, 'end'))
        o.append(f'<rect x="{mx0}" y="{y}" width="{pw:.1f}" height="26" fill="{PAYLOAD}"/>')
        o.append(f'<rect x="{mx0 + pw:.1f}" y="{y}" width="{sw:.1f}" height="26" fill="{ART if be == "art" else CSPP}"/>')
        o.append(text(mx0 + pw + sw + 6, y + 20, f'{rss:.2f}', 24))
    o.append(f'<rect x="{mx0}" y="380" width="18" height="18" rx="3" fill="{PAYLOAD}"/>')
    o.append(text(mx0 + 28, 398, '载荷', 26))
    o.append('</svg>')
    with open(os.path.join(outdir, 'fig-art-vs-cspp.svg'), 'w') as f:
        f.write('\n'.join(o) + '\n')
    print('wrote fig-art-vs-cspp.svg')


def fig_latency(rows, outdir):
    """图 2：10M 下插入/点查/更新/并发读写四个面板，随线程数变化。"""
    num = 10_000_000
    ts = threads_of(rows, 'wiki', num)
    if not ts:
        print('skip fig-latency-threads: no data')
        return
    metrics = [('fill', '插入'), ('read', '点查'), ('update', '更新'), ('rw', '并发读写')]
    W, H = 1200, 760
    o = []
    header(o, '10M 标题：四个随线程变化的指标', None, W, H)
    o.append(text(40, 97, '左轴：平均耗时（ns/op）', 26))
    o.extend(legend([('CSPP', CSPP, '7,5', 3), ('ART', ART, None, 3),
                     ('倍数（右轴）', RATIO, '2,5', 2.5)], 380, 97, 3, 34, 180))
    for idx, (col, name) in enumerate(metrics):
        px = 80 + (idx % 2) * 596
        py = 150 + (idx // 2) * 320
        w, h = 440, 220
        art = [get(rows, 'wiki', 'art', num, t, col) for t in ts]
        cspp = [get(rows, 'wiki', 'cspp', num, t, col) for t in ts]
        if any(v is None for v in art + cspp):
            continue
        vmax = max(max(art), max(cspp))
        ystep, ymax = nice_axis(vmax, 4)
        rr = ratios(art, cspp)
        rmax, _ = ratio_axis(max(rr), round(ymax / ystep) + 1)
        o.append(text(px - 6, py - 22, name, 28, bold=True))
        axis_panel(o, px, py, w, h, ymax, ystep, rmax)
        xs = [cat_x(px, w, len(ts), i) for i in range(len(ts))]
        for i, t in enumerate(ts):
            o.append(line(xs[i], py + h, xs[i], py + h + 6, AXIS, 1.5))
            o.append(text(xs[i], py + h + 38, str(t), 24, 'middle'))
        o.extend(poly([(x, py + h - v / ymax * h) for x, v in zip(xs, art)], ART, 3))
        o.extend(poly([(x, py + h - v / ymax * h) for x, v in zip(xs, cspp)], CSPP, 3, '7,5'))
        o.extend(poly([(x, py + h - r / rmax * h) for x, r in zip(xs, rr) if r], RATIO, 2.5, '2,5', 'ring'))
    o.append('</svg>')
    with open(os.path.join(outdir, 'fig-latency-threads.svg'), 'w') as f:
        f.write('\n'.join(o) + '\n')
    print('wrote fig-latency-threads.svg')


def fig_seq(rows, outdir):
    """图 3：顺序插入后的扫描，x 轴 1M/10M/29M，左轴对数。"""
    ts = 8
    series = []
    for i, (n, lab) in enumerate(SIZES):
        pass
    vals = {}
    for be in ('art', 'cspp'):
        vals[be] = [[get(rows, 'wiki_seq', be, n, ts, c) for n, _ in SIZES]
                    for c in ('fill', 'scan', 'rev')]
    if any(v is None for be in vals for s in vals[be] for v in s):
        print('skip fig-seq-size: no data')
        return
    W, H = 1200, 600
    o = []
    header(o, '顺序插入的扫描：1M、10M 与 29M', None, W, H)
    o.extend(legend([('fillseq', ART, None, 4), ('正序扫描', CSPP, None, 4),
                     ('反向扫描', THIRD, None, 4), ('ART 实线', AXIS, None, 3),
                     ('CSPP 虚线', AXIS, '9,7', 3), ('倍数', RATIO, '2,6', 2.5)],
                    700, 44, 2, 34, 250))
    x0, y0, w, h = 200, 150, 880, 350
    top = 10 ** math.ceil(math.log10(max(v for be in vals for s in vals[be] for v in s)))
    ymin = 1.0
    def ypos(v):
        return y0 + h - (math.log10(v) - math.log10(ymin)) / (math.log10(top) - math.log10(ymin)) * h
    ticks = []
    t = ymin
    while t <= top + 1e-9:
        ticks.append(t)
        t *= 10
    o.append(line(x0, y0 + h, x0 + w, y0 + h, GRID, 1.5))
    for t in ticks:
        y = ypos(t)
        o.append(line(x0, y, x0 + w, y, GRID, 1.5))
        o.append(text(x0 - 15, y + 10, fmt_num(t, 1), 28, 'end'))
    o.append(line(x0, y0, x0, y0 + h, AXIS, 1.5))
    o.append(line(x0 + w, y0, x0 + w, y0 + h, AXIS, 1.5))
    xs = [cat_x(x0, w, len(SIZES), i) for i in range(len(SIZES))]
    draw_cat_x(o, x0, w, [l for _, l in SIZES], y0 + h)
    o.append(text(x0 + w / 2, y0 + h + 80, '数据量', 28, 'middle'))
    # ratio axis 0..0.3 with ticks aligned to log ticks
    rmax = 0.3
    n = len(ticks) - 1
    for i, t in enumerate(ticks):
        y = ypos(t)
        rv = rmax * i / n
        o.append(line(x0 + w, y, x0 + w + 6, y, AXIS, 1.5))
        o.append(f'<text x="{x0 + w + 12:.1f}" y="{y + 10:.1f}" font-family="{FONT}" '
                 f'font-size="28" fill="{TEXT}" text-anchor="start" font-weight="normal">'
                 f'{rv:.2f}<tspan font-size="20">×</tspan></text>')
    cols = {'fill': ART, 'read': CSPP, 'rev': THIRD}
    for be, dash in (('art', None), ('cspp', '9,7')):
        for key, si in (('fill', 0), ('read', 1), ('rev', 2)):
            ys = [ypos(v) for v in vals[be][si]]
            o.extend(poly([(x, y) for x, y in zip(xs, ys)], cols[key], 4, dash))
    for key, si in (('read', 1), ('rev', 2)):
        rr = ratios(vals['art'][si], vals['cspp'][si])
        o.extend(poly([(x, ypos_by(r, rmax, x0, y0, w, h, ypos, ticks)) for x, r in zip(xs, rr)],
                      RATIO, 2.5, '2,5', 'ring'))
    o.append('</svg>')
    with open(os.path.join(outdir, 'fig-seq-size.svg'), 'w') as f:
        f.write('\n'.join(o) + '\n')
    print('wrote fig-seq-size.svg')


def ypos_by(r, rmax, x0, y0, w, h, ypos, ticks):
    # ratio tick index space follows the log ticks
    n = len(ticks) - 1
    return y0 + h - (r / rmax) * h


def main():
    res = sys.argv[1] if len(sys.argv) > 1 else 'results'
    outdir = sys.argv[2] if len(sys.argv) > 2 else 'article'
    rows = parse_summary(os.path.join(res, 'summary.md'))
    os.makedirs(outdir, exist_ok=True)
    fig_overview(rows, outdir)
    fig_latency(rows, outdir)
    fig_seq(rows, outdir)
    t8 = 8
    size_labels = [l for _, l in SIZES]
    # 4. 图 4：写路径。x 轴线程数，颜色区分 1M/10M/29M，实线 ART、虚线 CSPP。
    ts = threads_of(rows, 'wiki', 10_000_000)
    if ts:
        series, ratios_ = [], []
        colors = {1_000_000: ART, 10_000_000: CSPP, 29_000_000: THIRD}
        for n, lab in SIZES:
            if n not in (1_000_000, 10_000_000, 29_000_000):
                continue
            art = [get(rows, 'wiki', 'art', n, t, 'fill') for t in ts]
            cspp = [get(rows, 'wiki', 'cspp', n, t, 'fill') for t in ts]
            if any(v is None for v in art + cspp):
                continue
            series.append((cspp, colors[n], '9,7', None))
            series.append((art, colors[n], None, None))
            ratios_.append((ratios(art, cspp), colors[n], '2,6'))
        line_figure(rows, 'fig-write-lines.svg',
                    '写路径：fillrandom 耗时随线程数变化', None,
                    ts, [str(t) for t in ts], series, ratios_, '线程数',
                    legend([(l, colors[n], None, 4) for n, l in SIZES if n in colors] +
                           [('ART 实线', AXIS, None, 3), ('CSPP 虚线', AXIS, '9,7', 3),
                            ('倍数', RATIO, '2,6', 2.5)], 700, 44, 3, 34, 170),
                    outdir)
    # 5. 图 5：更新耗时随数据量变化。
    art = series_from(rows, 'wiki', 'art', 0, t8, 'update')
    cspp = series_from(rows, 'wiki', 'cspp', 0, t8, 'update')
    line_figure(rows, 'fig-update-size.svg', '更新：1M/10M/29M 的耗时', None,
                [n for n, _ in SIZES], size_labels,
                [(cspp, CSPP, '9,7', None), (art, ART, None, None)],
                [(ratios(art, cspp), RATIO, '2,5')], '数据量',
                legend([('CSPP 虚线', CSPP, '9,7', 4), ('ART 实线', ART, None, 4),
                        ('倍数', RATIO, '2,6', 2.5)]), outdir)
    # 6. 图 8：fill-only 的 RSS（Bytes/KV）随数据量变化。
    art = series_from(rows, 'wiki_fill', 'art', 0, t8, 'rss_bk')
    cspp = series_from(rows, 'wiki_fill', 'cspp', 0, t8, 'rss_bk')
    line_figure(rows, 'fig-mem-size.svg', '内存：fill-only 的 RSS（8 线程）', None,
                [n for n, _ in SIZES], size_labels,
                [(art, ART, None, None), (cspp, CSPP, '9,7', None)],
                [(ratios(art, cspp), RATIO, '2,5')], '数据量',
                legend([('CSPP 虚线', CSPP, '9,7', 4), ('ART 实线', ART, None, 4),
                        ('倍数', RATIO, '2,6', 2.5)]), outdir)
    # 7. 图 9：扣掉载荷后的结构开销，实线 index、虚线 RSS。
    art_i = [get(rows, 'wiki', 'art', n, t8, 'struct_index') for n, _ in SIZES[1:]]
    cspp_i = [get(rows, 'wiki', 'cspp', n, t8, 'struct_index') for n, _ in SIZES[1:]]
    art_r = [get(rows, 'wiki', 'art', n, t8, 'struct_rss') for n, _ in SIZES[1:]]
    cspp_r = [get(rows, 'wiki', 'cspp', n, t8, 'struct_rss') for n, _ in SIZES[1:]]
    line_figure(rows, 'fig-struct-size.svg', '去掉载荷后的结构开销', None,
                [n for n, _ in SIZES[1:]], size_labels[1:],
                [(cspp_i, CSPP, None, None), (art_i, ART, None, None),
                 (cspp_r, CSPP, '9,7', None), (art_r, ART, '9,7', None)],
                [(ratios(art_i, cspp_i), RATIO, '2,5'),
                 (ratios(art_r, cspp_r), '#111827', '2,5')], '数据量',
                legend([('CSPP', CSPP, None, 4), ('ART', ART, None, 4),
                        ('index 实线', AXIS, None, 3), ('RSS 虚线', AXIS, '9,7', 3),
                        ('倍数', RATIO, '2,6', 2.5)]), outdir)
    # 8. 图 10：线程扩展加速比，实线 t8/t1、虚线 t32/t1。
    art8 = []; art32 = []; cspp8 = []; cspp32 = []
    for n, _ in SIZES:
        a1 = get(rows, 'wiki', 'art', n, 1, 'fill')
        c1 = get(rows, 'wiki', 'cspp', n, 1, 'fill')
        a8 = get(rows, 'wiki', 'art', n, 8, 'fill')
        c8 = get(rows, 'wiki', 'cspp', n, 8, 'fill')
        a32 = get(rows, 'wiki', 'art', n, 32, 'fill')
        c32 = get(rows, 'wiki', 'cspp', n, 32, 'fill')
        art8.append(a1 / a8 if a1 and a8 else None)
        cspp8.append(c1 / c8 if c1 and c8 else None)
        art32.append(a1 / a32 if a1 and a32 else None)
        cspp32.append(c1 / c32 if c1 and c32 else None)
    line_figure(rows, 'fig-scale-size.svg', '线程扩展：t8/t1 与 t32/t1 的加速比', None,
                [n for n, _ in SIZES], size_labels,
                [(cspp8, CSPP, None, None), (cspp32, CSPP, '9,7', None),
                 (art8, ART, None, None), (art32, ART, '9,7', None)],
                [(ratios(art8, cspp8), RATIO, '2,5'),
                 (ratios(art32, cspp32), '#111827', '2,5')], '数据量',
                legend([('CSPP', CSPP, None, 4), ('ART', ART, None, 4),
                        ('t8 实线', AXIS, None, 3), ('t32 虚线', AXIS, '9,7', 3),
                        ('倍数', RATIO, '2,6', 2.5)]), outdir)
    # 9. 图 7：扫描耗时，实线正序、虚线反序。
    af = series_from(rows, 'wiki', 'art', 0, t8, 'scan')
    ar = series_from(rows, 'wiki', 'art', 0, t8, 'rev')
    cf = series_from(rows, 'wiki', 'cspp', 0, t8, 'scan')
    cr = series_from(rows, 'wiki', 'cspp', 0, t8, 'rev')
    line_figure(rows, 'fig-scan-size.svg', '扫描：正序与反向（8 线程）', None,
                [n for n, _ in SIZES], size_labels,
                [(cf, CSPP, None, None), (cr, CSPP, '9,7', None),
                 (af, ART, None, None), (ar, ART, '9,7', None)],
                [(ratios(af, cf), RATIO, '2,5'), (ratios(ar, cr), '#111827', '2,5')],
                '数据量', legend([('CSPP', CSPP, None, 4), ('ART', ART, None, 4),
                                  ('正序 实线', AXIS, None, 3), ('反序 虚线', AXIS, '9,7', 3),
                                  ('倍数', RATIO, '2,6', 2.5)]),
                outdir)
    # 10/11. 图 6、图 11：点查 / 并发读写随线程数变化，颜色区分数据量。
    for name, col, title in (('fig-point-threads.svg', 'read', '点查：耗时随线程数变化'),
                             ('fig-rw-threads.svg', 'rw', '并发读写：耗时随线程数变化')):
        ts = threads_of(rows, 'wiki', 10_000_000)
        series, ratio_s = [], []
        for i, (n, lab) in enumerate(SIZES):
            art = [get(rows, 'wiki', 'art', n, t, col) for t in ts]
            cspp = [get(rows, 'wiki', 'cspp', n, t, col) for t in ts]
            if any(v is None for v in art + cspp):
                continue
            color = (ART, CSPP, THIRD)[i]
            series.append((cspp, color, '9,7', None))
            series.append((art, color, None, None))
            ratio_s.append((ratios(art, cspp), color, '2,6'))
        if ts:
            line_figure(rows, name, title, None,
                        ts, [str(t) for t in ts], series, ratio_s, '线程数',
                        legend([(l, (ART, CSPP, THIRD)[i], None, 4)
                                for i, (_, l) in enumerate(SIZES)] +
                               [('ART 实线', AXIS, None, 3), ('CSPP 虚线', AXIS, '9,7', 3),
                                ('倍数', RATIO, '2,6', 2.5)]), outdir)
    # 12/13. 图 12、图 13：WriteBatch b1 vs b100，update 耗时与 RSS。
    for name, col, title in (('fig-batch-size.svg', 'update', 'WriteBatch：update 耗时（b1 vs b100）'),
                             ('fig-batch-mem.svg', 'rss_bk', 'WriteBatch：RSS（b1 vs b100）')):
        series, ratio_s = [], []
        for be, color, be_lab in (('cspp', CSPP, 'CSPP'), ('art', ART, 'ART')):
            for kind, dash, bat_lab in (('wiki_b1', None, 'b1'), ('wiki_b100', '9,7', 'b100')):
                vs = [get(rows, kind, be, n, t8, col) for n, _ in SIZES]
                series.append((vs, color, dash, None))
        for be, color, be_lab in (('cspp', CSPP, 'CSPP'), ('art', ART, 'ART')):
            a = [get(rows, 'wiki_b1', be, n, t8, col) for n, _ in SIZES]
            b = [get(rows, 'wiki_b100', be, n, t8, col) for n, _ in SIZES]
            ratio_s.append((ratios(b, a), color, '2,5'))
        legend_items = [('CSPP b1', CSPP, None, 4), ('CSPP b100', CSPP, '9,7', 4),
                        ('ART b1', ART, None, 4), ('ART b100', ART, '9,7', 4),
                        ('倍数 CSPP', CSPP, '2,5', 2.5), ('倍数 ART', ART, '2,5', 2.5)]
        line_figure(rows, name, title, None,
                    [n for n, _ in SIZES], size_labels, series, ratio_s, '数据量',
                    legend(legend_items, 690, 44, 2, 34, 190), outdir)
    # 注意：任何一张图数据缺失时只打印 skip，不会覆盖已有 SVG。
    print('done')


if __name__ == '__main__':
    main()
