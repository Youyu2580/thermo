# -*- coding: utf-8 -*-
"""极简静态 SVG 折线图：服务端拼字符串，页面不依赖 JS。

只给两类图用：ERP（带阈值横线）与 IF 年化基差（带 0 轴 + 换月标记）。
所有数字由调用方算好，这里不做任何业务口径判断。
"""
from html import escape
from math import ceil, floor, log10


def _nice_ticks(lo, hi, want=5):
    span = hi - lo
    if span <= 0:
        return [lo]
    raw = span / want
    mag = 10 ** floor(log10(raw))
    step = None
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if span / step <= want:
            break
    start = ceil(lo / step - 1e-9)
    out = []
    v = start * step
    while v <= hi + 1e-9:
        out.append(round(v, 10))
        v += step
    return out


def line_chart(points, thresholds=None, zero=False, unit="", markers=None,
               width=360, height=172, aria=""):
    """points: [(YYYY-MM-DD, value), ...]（按交易日顺序）。
    thresholds: [(value, "p90 4.66"), ...]；zero: 是否强调 0 轴；
    markers: 下标列表 → 在该交易日前画竖虚线（用于换月）。
    """
    points = [(str(d), float(v)) for d, v in (points or [])]
    n = len(points)
    if n < 2:
        return ""
    thresholds = thresholds or []
    markers = markers or []

    vals = [v for _, v in points]
    cand = list(vals) + [float(v) for v, _ in thresholds]
    if zero:
        cand.append(0.0)
    lo, hi = min(cand), max(cand)
    span = hi - lo
    if span <= 0:
        span = abs(hi) * 0.1 or 1.0
    lo -= span * 0.06
    hi += span * 0.06

    L, R, T, B = 32, 10, 22, 22
    x0, x1 = L, width - R
    y0, y1 = T, height - B

    def X(i):
        return x0 + (x1 - x0) * i / (n - 1)

    def Y(v):
        return y1 - (v - lo) / (hi - lo) * (y1 - y0)

    out = []
    out.append(
        f'<svg viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(aria or "折线图")}" '
        'style="height:auto;display:block;width:100%;margin-top:8px">'
    )

    # 网格与 Y 轴刻度
    for t in _nice_ticks(lo, hi, want=5):
        y = Y(t)
        if y < y0 - 0.5 or y > y1 + 0.5:
            continue
        if not (zero and abs(t) < 1e-9):
            out.append(f'<line x1="{x0}" y1="{y:.1f}" x2="{x1}" y2="{y:.1f}" '
                       'stroke="#21262d" stroke-width="0.7"/>')
        out.append(f'<text x="{x0 - 4}" y="{y + 3.5:.1f}" text-anchor="end" '
                   f'font-size="10" fill="#6e7681">{t:g}</text>')

    if zero:
        yz = Y(0.0)
        out.append(f'<line x1="{x0}" y1="{yz:.1f}" x2="{x1}" y2="{yz:.1f}" '
                   'stroke="#8b949e" stroke-width="1"/>')

    # 换月：在换月后的第一个交易日画竖虚线
    for i in markers:
        if 0 < i < n:
            xi = X(i)
            out.append(f'<line x1="{xi:.1f}" y1="{y0}" x2="{xi:.1f}" y2="{y1}" '
                       'stroke="#30363d" stroke-width="1" stroke-dasharray="2 3"/>')

    # 阈值横线 + 线尾文字
    for v, label in thresholds:
        y = Y(float(v))
        out.append(f'<line x1="{x0}" y1="{y:.1f}" x2="{x1}" y2="{y:.1f}" '
                   'stroke="#f0b429" stroke-width="1" stroke-dasharray="4 3" opacity="0.9"/>')
        ty = y - 4 if y - y0 > 14 else y + 12
        out.append(
            f'<text x="{x1 - 2}" y="{ty:.1f}" text-anchor="end" font-size="10" '
            f'fill="#f0b429" stroke="#161b22" stroke-width="2.6" '
            f'paint-order="stroke">{escape(str(label))}</text>'
        )

    # 数据线 + 淡面积
    pts = [(round(X(i), 1), round(Y(v), 1)) for i, (_, v) in enumerate(points)]
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    out.append(f'<path d="{d} L{pts[-1][0]},{y1} L{pts[0][0]},{y1} Z" '
               'fill="#58a6ff" fill-opacity="0.07"/>')
    out.append(f'<path d="{d}" fill="none" stroke="#58a6ff" stroke-width="1.8" '
               'stroke-linejoin="round" stroke-linecap="round"/>')

    # 当日点
    cx, cy = pts[-1]
    out.append(f'<circle cx="{cx}" cy="{cy}" r="5" fill="#58a6ff" opacity="0.18"/>')
    out.append(f'<circle cx="{cx}" cy="{cy}" r="2.5" fill="#58a6ff" '
               'stroke="#0d1117" stroke-width="1"/>')

    # 顶部图例：当前值（带当日点含义）
    out.append(
        f'<text x="{x0}" y="14" font-size="10.5" fill="#c9d1d9">'
        f'● 当前 {vals[-1]:.2f}{escape(unit)} · {escape(points[-1][0][5:])}</text>'
    )

    # X 轴：首 / 中 / 末
    for i, anchor, x in ((0, "start", x0), (n // 2, "middle", X(n // 2)),
                         (n - 1, "end", x1)):
        out.append(
            f'<text x="{x:.1f}" y="{height - 6}" text-anchor="{anchor}" '
            f'font-size="10" fill="#6e7681">{escape(points[i][0][5:])}</text>'
        )

    out.append("</svg>")
    return "".join(out)


def multi_line_chart(series, zero_axis=False, unit="", width=360, height=174,
                     ylim=None, fmt=".1f", aria=""):
    """多条线共用一根 X / Y 轴。series = [(name, color, [(date, value), ...]), ...]。

    ylim=(lo, hi) 可固定纵轴；默认自动含全部值和 0（zero_axis=True）。
    顶部图例同时给出每条线的最新值（即当日点）。
    """
    ser = []
    for name, color, points in series or []:
        pts = [(str(d), float(v)) for d, v in (points or [])]
        if len(pts) >= 2:
            ser.append((str(name), str(color), pts))
    if not ser:
        return ""
    n = min(len(p) for _, _, p in ser)
    if n < 2:
        return ""
    ser = [(nm, c, p[-n:]) for nm, c, p in ser]
    dates = [p[0] for p in ser[0][2]]

    vals = [v for _, _, p in ser for _, v in p]
    if ylim is not None:
        lo, hi = float(ylim[0]), float(ylim[1])
    else:
        cand = list(vals)
        if zero_axis:
            cand.append(0.0)
        lo, hi = min(cand), max(cand)
        span = hi - lo
        if span <= 0:
            span = abs(hi) * 0.1 or 1.0
        lo -= span * 0.06
        hi += span * 0.06

    L, R, T, B = 32, 10, 24, 22
    x0, x1 = L, width - R
    y0, y1 = T, height - B

    def X(i):
        return x0 + (x1 - x0) * i / (n - 1)

    def Y(v):
        return y1 - (v - lo) / (hi - lo) * (y1 - y0)

    out = []
    out.append(
        f'<svg viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(aria or "折线图")}" '
        'style="height:auto;display:block;width:100%;margin-top:8px">'
    )

    for t in _nice_ticks(lo, hi, want=5):
        y = Y(t)
        if y < y0 - 0.5 or y > y1 + 0.5:
            continue
        out.append(f'<line x1="{x0}" y1="{y:.1f}" x2="{x1}" y2="{y:.1f}" '
                   'stroke="#21262d" stroke-width="0.7"/>')
        out.append(f'<text x="{x0 - 4}" y="{y + 3.5:.1f}" text-anchor="end" '
                   f'font-size="10" fill="#6e7681">{t:g}</text>')

    for idx, (name, color, p) in enumerate(ser):
        pts = [(round(X(i), 1), round(Y(v), 1)) for i, (_, v) in enumerate(p)]
        d = "M" + " L".join(f"{x},{y}" for x, y in pts)
        out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.8" '
                   'stroke-linejoin="round" stroke-linecap="round"/>')
        cx, cy = pts[-1]
        out.append(f'<circle cx="{cx}" cy="{cy}" r="4.5" fill="{color}" opacity="0.18"/>')
        out.append(f'<circle cx="{cx}" cy="{cy}" r="2.3" fill="{color}" '
                   'stroke="#0d1117" stroke-width="1"/>')

    legend = []
    for idx, (name, color, p) in enumerate(ser):
        dx = ' dx="12"' if idx else ''
        legend.append(f'<tspan fill="{color}"{dx}>● {escape(name)} '
                      f'{p[-1][1]:{fmt}}{escape(unit)}</tspan>')
    out.append(f'<text x="{x0}" y="14" font-size="10.5" fill="#c9d1d9">'
               + "".join(legend) + '</text>')

    for i, anchor, x in ((0, "start", x0), (n // 2, "middle", X(n // 2)),
                         (n - 1, "end", x1)):
        out.append(
            f'<text x="{x:.1f}" y="{height - 6}" text-anchor="{anchor}" '
            f'font-size="10" fill="#6e7681">{escape(dates[i][5:])}</text>'
        )

    out.append("</svg>")
    return "".join(out)
