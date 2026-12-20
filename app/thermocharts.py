r"""热力学图生成（能量分析 / 论文配图）：
- 温焓图 T–h、温熵图 T–s、压焓图 p–h、焓熵图 h–s（Mollier）、温压图 T–p、压容图 p–v；
  坐标跨度过大时自动改用对数轴（如压力跨度 >4 倍、比容跨度 >5 倍）；
- 公用工程温位–热负荷图 T–Q；
- 能质系数–温度图 φ–T（φ = 1 − T0/T，标出各公用工程/热负荷项的温位、能质与 Q·φ）。
状态图叠加物流状态点（红=汽相 x≥0.95，紫=两相，蓝=液相 x≤0.05；点大小 ∝ log 流量）与
单进单出单元的「过程线」（进口状态 → 出口状态，橙=吸热/升温，青=放热/降温）；状态相近的物流合并标注，
标签位置按碰撞最小化自动排布（带引线）。
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

plt = None


def _f(v, d=None):
    try:
        if v is None:
            return d
        x = float(v)
        return x if (x == x and abs(x) != float("inf")) else d
    except Exception:
        return d


def _collect(ean):
    """从 ExerPy 解析对象采集物流状态点与单进单出单元过程线。"""
    conns = getattr(ean, "connections", {}) or {}
    comps = getattr(ean, "components", {}) or {}
    pts = []
    by_name = {}
    for nm, c in conns.items():
        if not isinstance(c, dict) or (c.get("kind") or "material") != "material":
            continue
        m = _f(c.get("m"), 0.0) or 0.0
        if m <= 1e-12:
            continue
        T = _f(c.get("T"))
        P = _f(c.get("p"))
        h = _f(c.get("h"))
        s = _f(c.get("s"))
        if None in (T, P, h, s):
            continue
        v = _f(c.get("v"))
        vs = (v / m) if (v is not None and v > 0 and m > 0) else None
        x = _f(c.get("x"), 0.0) or 0.0
        p = {"name": nm, "T": T - 273.15, "P": P / 1e5, "h": h / 1000.0, "s": s / 1000.0,
             "v": vs, "m": m, "x": x}
        pts.append(p)
        by_name[nm] = p

    links = []
    for cn, comp in comps.items():
        ins, outs = [], []
        for c in conns.values():
            if not isinstance(c, dict) or (c.get("kind") or "material") != "material":
                continue
            if (_f(c.get("m"), 0.0) or 0.0) <= 0:
                continue
            if c.get("target_component") == cn:
                ins.append(c.get("name"))
            if c.get("source_component") == cn:
                outs.append(c.get("name"))
        if len(ins) == 1 and len(outs) == 1 and ins[0] in by_name and outs[0] in by_name:
            a, b = by_name[ins[0]], by_name[outs[0]]
            dh = b["h"] - a["h"]
            links.append({"unit": str(cn), "a": ins[0], "b": outs[0],
                          "dir": "heat" if dh > 1e-6 else ("cool" if dh < -1e-6 else "flat")})
    return pts, links, by_name


def _state_groups(pts):
    """把状态几乎相同的物流合并为一组（避免标签叠印）。"""
    if not pts:
        return []
    hs = [p["h"] for p in pts]
    ss = [p["s"] for p in pts]
    htol = max(0.004 * (max(hs) - min(hs)), 15.0)
    stol = max(0.004 * (max(ss) - min(ss)), 0.02)
    groups = []
    for p in pts:
        hit = None
        for g in groups:
            q = g["rep"]
            if (abs(q["T"] - p["T"]) <= 0.35 and abs(q["P"] - p["P"]) <= max(0.01, 0.008 * abs(q["P"]))
                    and abs(q["h"] - p["h"]) <= htol and abs(q["s"] - p["s"]) <= stol):
                hit = g
                break
        if hit is None:
            groups.append({"rep": p, "names": [p["name"]], "m": p["m"], "x": p["x"],
                           "members": [p]})
        else:
            hit["names"].append(p["name"])
            hit["members"].append(p)
            hit["m"] = max(hit["m"], p["m"])
            hit["x"] = max(hit["x"], p["x"])
    return groups


def _color_for_x(x):
    import chartstyle as cs
    if x >= 0.95:
        return cs.PALETTE["red"]      # 汽相
    if x > 0.05:
        return cs.PALETTE["purple"]   # 两相
    return cs.PALETTE["navy"]         # 液相


def _place_labels(ax, fig, items, fontsize=7.8, avoid_boxes=None):
    """委托 chartstyle.place_labels：多圈防重叠 + 坐标轴与曲线避障。"""
    import chartstyle as cs
    return cs.place_labels(ax, fig, items, fontsize=fontsize, avoid_boxes=avoid_boxes)


def _chart(job: Path, pts, links, by_name, fname, xk, yk, xlabel, ylabel, title,
           xlog=False, ylog=False,
           legend="红=汽相，紫=两相，蓝=液相；点大小 ∝ log 流量；箭头=单进单出单元过程线"):
    groups = _state_groups(pts)

    def ok(p):
        xv, yv = p.get(xk), p.get(yk)
        if xv is None or yv is None:
            return False
        if xv <= 0 and xlog:
            return False
        if yv <= 0 and ylog:
            return False
        return True

    groups = [g for g in groups if ok(g["rep"])]
    if len(groups) < 1:
        return None
    xs = [g["rep"][xk] for g in groups]
    ys = [g["rep"][yk] for g in groups]

    # 自动对数轴：仅当跨度足够大（>5 倍）且全部为正
    def _use_log(vals, requested, factor):
        if not requested or not vals:
            return False
        if min(vals) <= 0:
            return False
        return (max(vals) / min(vals)) > factor

    import chartstyle as cs
    # 链接端点的坐标也纳入跨度判断
    allx = list(xs) + [p[xk] for p in by_name.values() if ok(p)]
    ally = list(ys) + [p[yk] for p in by_name.values() if ok(p)]
    xlog = _use_log(allx, xlog, 5.0)
    ylog = _use_log(ally, ylog, 4.0)

    # 状态点密集时适当放大画布与留白比例尺，给标签留足空间
    dense = len(groups) > 10
    fig_w = 9.4 if dense else 8.8
    fig_h = 5.9 if dense else 5.4
    fig, ax = plt.subplots(figsize=(fig_w, fig_h), dpi=cs.DEFAULT_DPI)
    sizes = [30 + 28 * max(0.0, min(4.0, math.log10(1.0 + g["m"] * 10.0))) for g in groups]
    cols = [_color_for_x(g["x"]) for g in groups]
    ax.scatter(xs, ys, s=sizes, c=cols, alpha=0.90, edgecolors="white", linewidths=1.0, zorder=4)

    # 先设定坐标范围、轴标题、图例并执行 tight_layout，冻结最终真实像素坐标系后再排布箭头与防重叠标签
    if xlog:
        ax.set_xscale("log")
    if ylog:
        ax.set_yscale("log")
    ax.margins(x=0.22 if dense else 0.18, y=0.20 if dense else 0.16)
    if ylog:
        ylabel = ylabel + "（对数坐标）"
    if xlog:
        xlabel = xlabel + "（对数坐标）"
    ax.set_xlabel(xlabel, fontsize=10.5, color=cs.PALETTE["label"], labelpad=6)
    ax.set_ylabel(ylabel, fontsize=10.5, color=cs.PALETTE["label"], labelpad=6)
    ax.set_title(title, fontsize=12.0, color=cs.PALETTE["ink"], pad=12, fontweight="bold")
    cs.style_axes(ax, grid_axis="both", minor_ticks=True)
    if legend:
        from matplotlib.lines import Line2D
        handles = [
            Line2D([0], [0], marker="o", color="none", markerfacecolor=cs.PALETTE["red"], markeredgecolor="white", markersize=7.8, label=r"汽相 ($x \geq 0.95$)"),
            Line2D([0], [0], marker="o", color="none", markerfacecolor=cs.PALETTE["purple"], markeredgecolor="white", markersize=7.8, label=r"两相 ($0.05 < x < 0.95$)"),
            Line2D([0], [0], marker="o", color="none", markerfacecolor=cs.PALETTE["navy"], markeredgecolor="white", markersize=7.8, label=r"液相 ($x \leq 0.05$)"),
            Line2D([0], [0], color=cs.PALETTE["orange"], lw=1.8, marker=">", markersize=5.5, label="过程线：吸热/升温"),
            Line2D([0], [0], color=cs.PALETTE["teal"], lw=1.8, marker=">", markersize=5.5, label="过程线：放热/降温"),
        ]
        fig.legend(handles=handles, loc="lower center", ncol=5, frameon=False, fontsize=8.4,
                   bbox_to_anchor=(0.5, 0.005), handletextpad=0.45, columnspacing=1.2)
        fig.tight_layout(rect=(0, 0.055, 1, 1))
    else:
        fig.tight_layout()
    try:
        fig.canvas.draw()
        trans = ax.transData.transform
    except Exception:
        trans = None

    # 过程线（单进单出单元）：平行且重叠的箭头交替弯曲/左右偏移标签
    segs = []
    link_labels = []
    for li, lk in enumerate(links):
        a = by_name.get(lk["a"]); b = by_name.get(lk["b"])
        if not a or not b or not ok(a) or not ok(b):
            continue
        x0, y0, x1, y1 = a[xk], a[yk], b[xk], b[yk]
        col = cs.PALETTE["orange"] if lk["dir"] == "heat" else (cs.PALETTE["teal"] if lk["dir"] == "cool" else cs.PALETTE["muted"])
        rad = 0.0
        side = 1.0
        if trans is not None:
            try:
                pa = trans((x0, y0)); pb = trans((x1, y1))
                vx, vy = pb[0] - pa[0], pb[1] - pa[1]
                ln = math.hypot(vx, vy) or 1.0
                ang = math.atan2(vy, vx)
                mx, my = (pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0
                for (sang, smx, smy, sln) in segs:
                    da = abs((ang - sang + math.pi) % (2 * math.pi) - math.pi)
                    if da < math.radians(12) and math.hypot(mx - smx, my - smy) < 0.35 * max(ln, sln):
                        rad = 0.18 * (1.0 if li % 2 == 0 else -1.0)
                        side = -1.0 if li % 2 == 0 else 1.0
                        break
                segs.append((ang, mx, my, ln))
                ux, uy = -vy / ln * side, vx / ln * side   # 标签朝箭头法向外侧
                link_labels.append((lk, x0, y0, x1, y1, col, rad, ux, uy))
                continue
            except Exception:
                pass
        segs.append((0.0, 0.0, 0.0, 1.0))
        link_labels.append((lk, x0, y0, x1, y1, col, 0.0, 0.0, 1.0))

    avoid = []
    for (lk, x0, y0, x1, y1, col, rad, ux, uy) in link_labels:
        try:
            ap = dict(arrowstyle="-|>", color=col, lw=1.45, alpha=0.88, shrinkA=5, shrinkB=6, mutation_scale=9.5)
            if abs(rad) > 1e-9:
                ap["connectionstyle"] = f"arc3,rad={rad}"
            ax.annotate("", xy=(x1, y1), xytext=(x0, y0), arrowprops=ap, zorder=3)
        except Exception:
            pass
    # 过程线标签：放到箭头中点沿法向偏移，并把标签框加入 avoid 供物流点标签避让
    sc_px = fig.dpi / 72.0
    for lidx, (lk, x0, y0, x1, y1, col, rad, ux, uy) in enumerate(link_labels):
        try:
            gx, gy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            ox_pt, oy_pt = 0.0, 0.0
            if trans is not None:
                pa = trans((x0, y0)); pb = trans((x1, y1))
                vx, vy = pb[0] - pa[0], pb[1] - pa[1]
                vln = math.hypot(vx, vy) or 1.0
                if abs(rad) > 1e-9:
                    cx, cy = (pa[0] + pb[0]) / 2.0 - vy * rad, (pa[1] + pb[1]) / 2.0 + vx * rad
                    qx = 0.25 * pa[0] + 0.5 * cx + 0.25 * pb[0]
                    qy = 0.25 * pa[1] + 0.5 * cy + 0.25 * pb[1]
                    gx, gy = ax.transData.inverted().transform((qx, qy))
                along = 10.0 if lidx % 2 == 0 else -10.0
                ox_pt = ux * 16.0 + (vx / vln) * along
                oy_pt = uy * 16.0 + (vy / vln) * along
                try:
                    gpx, gpy = trans((gx, gy))
                    lpx, lpy = gpx + ox_pt * sc_px, gpy + oy_pt * sc_px
                    lw_px = max(24.0, len(str(lk["unit"])) * 7.2 * 0.62 * sc_px)
                    lh_px = 7.2 * 1.4 * sc_px
                    avoid.append((lpx - lw_px / 2, lpy - lh_px / 2, lpx + lw_px / 2, lpy + lh_px / 2))
                except Exception:
                    pass
            ax.annotate(lk["unit"], xy=(gx, gy), xytext=(ox_pt, oy_pt), textcoords="offset points",
                        fontsize=7.2, color=col, ha="center", va="center", zorder=5,
                        bbox=dict(boxstyle="round,pad=0.16", fc="white", ec="none", alpha=0.86))
        except Exception:
            pass

    items = []
    for g in groups:
        names = g["names"]
        lbl = "/".join(names) if len(names) <= 3 else "/".join(names[:3]) + f" 等{len(names)}股"
        items.append((g["rep"][xk], g["rep"][yk], lbl, cs.PALETTE["ink"]))
    try:
        _place_labels(ax, fig, items, fontsize=7.6 if dense else 8.0, avoid_boxes=avoid)
    except Exception:
        for x, y, lbl, c in items:
            ax.annotate(lbl, (x, y), xytext=(6, 6), textcoords="offset points", fontsize=7.6)

    out = job / fname
    fig.savefig(str(out), dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
    plt.close(fig)
    return fname


def _tq_chart(job: Path, terms):
    if not terms:
        return None
    import chartstyle as cs
    from matplotlib.patches import Patch

    rows = []
    for t in terms:
        try:
            y = float(t.get("temperature_C") or 0.0)
            q = float(t.get("duty_kW") or 0.0)
        except Exception:
            continue
        if q <= 0:
            continue
        d_ = str(t.get("direction") or "")
        kind = "internal" if d_ == "internal" else ("in" if d_ == "in" else "out")
        rows.append({"y": y, "q": q, "kind": kind, "name": str(t.get("connection", ""))})
    if not rows:
        return None

    ys = [r["y"] for r in rows]
    tspan = max(max(ys) - min(ys), 30.0)
    bar_h = max(1.4, 0.032 * tspan)
    fig, ax = plt.subplots(figsize=(8.6, max(4.6, min(6.8, 3.6 + 0.28 * len(rows)))), dpi=cs.DEFAULT_DPI)

    right_rows, left_rows = [], []
    max_pos, max_neg = 0.0, 0.0
    for r in rows:
        is_right = r["kind"] in ("in", "internal")
        xv = r["q"] if is_right else -r["q"]
        col_ = cs.PALETTE["purple"] if r["kind"] == "internal" else (cs.PALETTE["red"] if r["kind"] == "in" else cs.PALETTE["navy"])
        ax.barh(r["y"], xv, height=bar_h, color=col_, alpha=0.86, edgecolor="white", linewidth=0.7, zorder=3)
        if is_right:
            max_pos = max(max_pos, r["q"])
            right_rows.append((r, xv, col_))
        else:
            max_neg = max(max_neg, r["q"])
            left_rows.append((r, xv, col_))

    ylo = min(ys) - max(12.0, 0.14 * tspan)
    yhi = max(ys) + max(12.0, 0.16 * tspan)
    min_gap = max(bar_h * 1.45, 0.068 * (yhi - ylo))

    # 左右两侧分别做纵向错位排布，彻底杜绝温位接近的标注叠字，并按最终标注范围动态扩展纵轴比例尺
    all_adj_ys = list(ys)
    for side_rows, is_right in ((right_rows, True), (left_rows, False)):
        if not side_rows:
            continue
        raw_ys = [item[0]["y"] for item in side_rows]
        adj_ys = cs.stagger_vertical(raw_ys, min_gap, ymin=ylo + 0.04 * (yhi - ylo), ymax=yhi - 0.04 * (yhi - ylo))
        all_adj_ys.extend(adj_ys)
        for (r, xv, col_), ay in zip(side_rows, adj_ys):
            _lbl = f"{r['name']}  {r['q']:,.0f} kW" + ("（内回收）" if r["kind"] == "internal" else "")
            moved = abs(ay - r["y"]) > 0.35 * bar_h
            kw = dict(
                xy=(xv, r["y"]),
                xytext=(xv + (0.045 * max(max_pos, max_neg, 1.0) * (1 if is_right else -1)), ay),
                textcoords="data",
                ha="left" if is_right else "right", va="center",
                fontsize=8.0, color=cs.PALETTE["ink"], zorder=6,
                bbox=dict(boxstyle="round,pad=0.14", fc="white", ec="none", alpha=0.88),
            )
            if moved:
                kw["arrowprops"] = dict(arrowstyle="-", color=cs.PALETTE["leader"], lw=0.72, shrinkA=0, shrinkB=2)
            ax.annotate(_lbl, **kw)

    span_q = max(max_pos, max_neg, 1.0)
    x_left = -(max_neg * 1.52 + 0.08 * span_q) if max_neg > 0 else -0.10 * span_q
    x_right = (max_pos * 1.52 + 0.08 * span_q) if max_pos > 0 else 0.10 * span_q
    y_pad = max(bar_h * 1.2, 0.06 * (yhi - ylo))
    ylo = min(ylo, min(all_adj_ys) - y_pad)
    yhi = max(yhi, max(all_adj_ys) + y_pad)
    ax.set_xlim(x_left, x_right)
    ax.set_ylim(ylo, yhi)
    ax.axvline(0, color=cs.PALETTE["spine"], lw=0.9, zorder=2)
    ax.set_xlabel(r"热负荷 $Q$ [kW]（右：热入 / 内部热回收；左：热出）", fontsize=10.0, color=cs.PALETTE["label"], labelpad=6)
    ax.set_ylabel(r"温位 $T$ [$^\circ\mathrm{C}$]", fontsize=10.0, color=cs.PALETTE["label"], labelpad=6)
    ax.set_title(r"公用工程温位–热负荷图（$T$–$Q$）", fontsize=11.8, color=cs.PALETTE["ink"], pad=24, fontweight="bold")
    cs.style_axes(ax, grid_axis="x")
    handles = []
    if any(r["kind"] == "in" for r in rows):
        handles.append(Patch(facecolor=cs.PALETTE["red"], label="热入（加热公用工程）"))
    if any(r["kind"] == "out" for r in rows):
        handles.append(Patch(facecolor=cs.PALETTE["navy"], label="热出（冷却公用工程）"))
    if any(r["kind"] == "internal" for r in rows):
        handles.append(Patch(facecolor=cs.PALETTE["purple"], label="内部热回收"))
    if handles:
        ax.legend(handles=handles, loc="lower center", bbox_to_anchor=(0.5, 1.01),
                  ncol=len(handles), fontsize=8.4, frameon=False)
    fig.tight_layout()
    fig.savefig(str(job / "tq.png"), dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
    plt.close(fig)
    return "tq.png"


def _utility_exergy_chart(job: Path, terms):
    """公用工程/热负荷项：热量 Q 与热㶲 E 对比（能量品质 φ = E/Q = 1 − T0/T）。"""
    import chartstyle as cs
    items = []
    for t in terms:
        try:
            q = float(t.get("duty_kW") or 0.0)
            e = float(t.get("exergy_kW") or 0.0)
        except Exception:
            continue
        if q <= 0:
            continue
        _d = str(t.get("direction") or "")
        items.append({"name": str(t.get("connection") or ""), "q": q, "e": e,   # 保留符号：低于环境温度为负（冷量㶲）
                      "dir": _d if _d in ("in", "out", "internal") else "out",
                      "T": _f(t.get("temperature_C"))})
    if not items:
        return None
    items.sort(key=lambda x: x["q"])
    n = len(items)
    fig, ax = plt.subplots(figsize=(9.0, max(3.6, 0.72 * n + 1.8)), dpi=cs.DEFAULT_DPI)
    from matplotlib.patches import Patch
    ymax = 0.0
    emin = 0.0
    _dirtxt = {"in": "热入", "out": "热出", "internal": "内回收"}
    for i, it in enumerate(items):
        _dd = it["dir"]
        col_q = {"in": cs.PALETTE["red_light"], "out": cs.PALETTE["navy_light"], "internal": cs.PALETTE["purple_light"]}[_dd]
        col_e = {"in": cs.PALETTE["red"], "out": cs.PALETTE["navy"], "internal": cs.PALETTE["purple"]}[_dd]
        ax.barh(i + 0.19, it["q"], height=0.35, color=col_q, edgecolor="white", linewidth=0.6, zorder=3)
        ax.barh(i - 0.19, it["e"], height=0.35, color=col_e, edgecolor="white", linewidth=0.6, zorder=3)
        phi = it["e"] / it["q"] if it["q"] > 0 else 0.0
        ymax = max(ymax, it["q"])
        emin = min(emin, it["e"])
        _ax = max(it["q"], it["e"]) if it["e"] >= 0 else it["q"]
        ax.annotate(rf"$Q$={it['q']:,.1f} kW   $E$={it['e']:,.2f} kW   $\varphi$={phi:.3f}",
                    xy=(_ax, i), xytext=(6, 0), textcoords="offset points",
                    va="center", ha="left", fontsize=7.9, color=cs.PALETTE["ink"])
    labels = []
    for it in items:
        tv = f" @{it['T']:.1f} °C" if it["T"] is not None else ""
        labels.append(f"{it['name']}{tv}（{_dirtxt[it['dir']]}）")
    ax.set_yticks(range(n))
    ax.set_yticklabels(labels, fontsize=8.5, color=cs.PALETTE["ink"])
    ax.set_xlim((emin * 1.18 if emin < 0 else 0.0), ymax * 1.72 if ymax > 0 else 1.0)
    ax.set_ylim(-0.65, n - 0.35)
    if emin < 0:
        ax.axvline(0, color=cs.PALETTE["spine"], lw=0.85)
    ax.set_xlabel(r"热量 $Q$ / 热㶲 $E$ [kW]", fontsize=10.0, color=cs.PALETTE["label"], labelpad=6)
    ax.set_title(r"公用工程/热负荷项：热量 $Q$ 与热㶲 $E$ 对比（$\varphi = E/Q = 1 - T_0/T$）",
                 fontsize=11.5, color=cs.PALETTE["ink"], pad=26, fontweight="bold")
    cs.style_axes(ax, grid_axis="x")
    handles = [
        Patch(facecolor=cs.PALETTE["red_light"], label=r"热入 $Q$"),
        Patch(facecolor=cs.PALETTE["red"], label=r"热入 $E$"),
        Patch(facecolor=cs.PALETTE["navy_light"], label=r"热出 $Q$"),
        Patch(facecolor=cs.PALETTE["navy"], label=r"热出 $E$"),
    ]
    if any(it["dir"] == "internal" for it in items):
        handles += [
            Patch(facecolor=cs.PALETTE["purple_light"], label=r"内回收 $Q$"),
            Patch(facecolor=cs.PALETTE["purple"], label=r"内回收 $E$"),
        ]
    ax.legend(handles=handles, fontsize=8.2, frameon=False, loc="lower center",
              bbox_to_anchor=(0.5, 1.01), ncol=min(6, len(handles)), columnspacing=1.1)
    fig.tight_layout()
    fig.savefig(str(job / "utility_exergy.png"), dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
    plt.close(fig)
    return "utility_exergy.png"


def _quality_chart(job: Path, T0: float, terms):
    """能质系数–温度图：φ(T) = 1 − T0/T；按热㶲折算温位标注各热负荷项的温位、φ 与热㶲 E（同温位项合并标注）。"""
    import chartstyle as cs
    t0c = T0 - 273.15
    # 温区按实际热负荷项动态确定：高温（>320 °C 的蒸汽/加热炉）不裁剪；低于环境的项也保留
    _tt = []
    for t in terms or []:
        try:
            _q = float(t.get("duty_kW") or 0.0)
            _tc = t.get("temperature_C")
            if _tc is None:
                _tc = t.get("process_temperature_C")
            _tc = float(_tc)
            if abs(_q) > 1e-12 and _tc + 273.15 > 1.0:
                _tt.append(_tc)
        except Exception:
            continue
    tmin = min([t0c + 5.0, 20.0] + ([min(_tt) - 15.0] if _tt else []))
    tmin = max(tmin, -220.0)
    tmax = max([320.0] + ([max(_tt) + 30.0] if _tt else []))
    xs, ys = [], []
    n = 240
    for i in range(n + 1):
        tc = tmin + (tmax - tmin) * i / n
        if tc + 273.15 <= 1.0:
            continue
        phi = 1.0 - T0 / (tc + 273.15)
        xs.append(tc); ys.append(phi)
    fig, ax = plt.subplots(figsize=(9.0, 5.2), dpi=cs.DEFAULT_DPI)
    ax.plot(xs, ys, color=cs.PALETTE["navy"], lw=2.1, zorder=3,
            label=rf"$\varphi(T) = 1 - T_0/T$（$T_0 = {T0:.2f}\ \mathrm{{K}}$）")
    ax.fill_between(xs, 0, ys, color=cs.PALETTE["navy_fill"], alpha=0.65, lw=0)
    ax.axvline(t0c, color=cs.PALETTE["muted"], ls="--", lw=0.9, zorder=2)

    # 同温位（±0.5 °C）的热负荷项合并成一个标注点；统一取 temperature_C 使 φ(T) 与表内热㶲 E=Q·φ 严格自洽
    bucket: dict = {}
    for t in terms or []:
        try:
            q = float(t.get("duty_kW") or 0.0)
            e_ = float(t.get("exergy_kW") or 0.0)
            tc = t.get("temperature_C")
            if tc is None:
                tc = t.get("process_temperature_C")
            tc = float(tc)
        except Exception:
            continue
        if abs(q) <= 1e-12 or tc + 273.15 <= 1.0:
            continue
        key = round(tc * 2.0) / 2.0
        b = bucket.setdefault(key, {"tc": tc, "names": [], "e": 0.0, "q": 0.0, "dirs": set()})
        b["names"].append(str(t.get("connection", "")))
        b["q"] += q
        b["e"] += e_
        _d = str(t.get("direction") or "")
        b["dirs"].add(_d if _d in ("in", "out", "internal") else "out")

    items = []
    used_kinds = set()
    for key in sorted(bucket):
        b = bucket[key]
        tc = b["tc"]
        phi = 1.0 - T0 / (tc + 273.15)
        e_sum = b["e"]
        ind = b["dirs"] == {"in"}
        outd = b["dirs"] == {"out"}
        intd = b["dirs"] == {"internal"}
        used_kinds.add("in" if ind else ("out" if outd else ("internal" if intd else "mixed")))
        col = (cs.PALETTE["red"] if ind else
               (cs.PALETTE["navy"] if outd else
                (cs.PALETTE["purple"] if intd else cs.PALETTE["amber"])))
        mk = "o" if ind else ("s" if outd else ("P" if intd else "D"))
        ax.scatter([tc], [phi], s=54, c=col, marker=mk, edgecolors="white", linewidths=0.95, zorder=5)
        nm = "/".join(b["names"]) if len(b["names"]) <= 2 else "/".join(b["names"][:2]) + f" 等{len(b['names'])}项"
        txt = rf"{nm} ({tc:.1f} °C, $\varphi$={phi:.3f}, $E$={e_sum:,.0f} kW)"
        items.append((tc, phi, txt, col))

    # 坐标范围留足四周呼吸空间，防止边缘点标签顶框
    xspan = max(tmax - tmin, 40.0)
    ax.set_xlim(tmin - 0.12 * xspan, tmax + 0.16 * xspan)
    _yv = list(ys) + [it[1] for it in items]
    _ylo = min([0.0] + _yv)
    _yhi = max([0.8] + _yv)
    _yspan = max(_yhi - _ylo, 0.3)
    if _ylo < 0.0:
        ax.axhline(0.0, color=cs.PALETTE["spine"], ls="-", lw=0.85, alpha=0.75)
    ax.set_ylim(_ylo - 0.12 * _yspan, min(1.08, _yhi + 0.14 * _yspan))
    ax.set_xlabel(r"温度 $T$ [$^\circ\mathrm{C}$]", fontsize=10.2, color=cs.PALETTE["label"], labelpad=6)
    ax.set_ylabel(r"能质系数 $\varphi$ [–]", fontsize=10.2, color=cs.PALETTE["label"], labelpad=6)
    ax.set_title(r"能质系数（能量品质）–温度图（$\varphi$–$T$）", fontsize=11.8, color=cs.PALETTE["ink"], pad=26, fontweight="bold")
    cs.style_axes(ax, grid_axis="both")
    from matplotlib.lines import Line2D
    handles, _ = ax.get_legend_handles_labels()
    for _k, _lbl, _col, _mk in (
        ("in", "热入", cs.PALETTE["red"], "o"),
        ("out", "热出", cs.PALETTE["navy"], "s"),
        ("internal", "内部热回收", cs.PALETTE["purple"], "P"),
        ("mixed", "同温位混合", cs.PALETTE["amber"], "D"),
    ):
        if _k in used_kinds:
            handles.append(Line2D([0], [0], marker=_mk, color="w", label=_lbl,
                                  markerfacecolor=_col, markersize=6.5))
    ax.legend(handles=handles, fontsize=8.2, frameon=False, loc="lower center",
              bbox_to_anchor=(0.5, 1.01), ncol=min(5, len(handles)), columnspacing=1.1)
    # 先完成布局冻结坐标轴真实像素范围，再采样曲线障碍框并执行防重叠标注
    fig.tight_layout()
    try:
        fig.canvas.draw()
        curve_boxes = cs.sample_curve_boxes(ax, xs, ys, pad_px=5.5, max_samples=50)
        _place_labels(ax, fig, items, fontsize=7.6, avoid_boxes=curve_boxes)
    except Exception:
        for x, y, txt, col in items:
            ax.annotate(txt, (x, y), xytext=(6, 8), textcoords="offset points", fontsize=7.6, color=col)
    fig.savefig(str(job / "quality.png"), dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
    plt.close(fig)
    return "quality.png"


def generate(job_dir, ean, Tamb=None) -> list:
    """生成全套热力学图，返回已生成的文件名列表。"""
    global plt
    job = Path(job_dir)
    made: list = []
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as _plt
        plt = _plt
        from matplotlib import rcParams
        import chartstyle as cs
        cs.apply_style(rcParams)
    except Exception:
        return made

    pts, links, by_name = _collect(ean)
    if pts:
        specs = [
            ("th.png", "h", "T", r"比焓 $h$ [kJ/kg]", r"温度 $T$ [$^\circ\mathrm{C}$]", r"温焓图（$T$–$h$）", False, False),
            ("ts.png", "s", "T", r"比熵 $s$ [$\mathrm{kJ/(kg\cdot K)}$]", r"温度 $T$ [$^\circ\mathrm{C}$]", r"温熵图（$T$–$s$）", False, False),
            ("ph.png", "h", "P", r"比焓 $h$ [kJ/kg]", r"压力 $p$ [bar]", r"压焓图（$p$–$h$）", False, True),
            ("hs.png", "s", "h", r"比熵 $s$ [$\mathrm{kJ/(kg\cdot K)}$]", r"比焓 $h$ [kJ/kg]", r"焓熵图（$h$–$s$，Mollier）", False, False),
            ("tp.png", "T", "P", r"温度 $T$ [$^\circ\mathrm{C}$]", r"压力 $p$ [bar]", r"温压图（$T$–$p$）", False, True),
        ]
        for fname, xk, yk, xl, yl, title, xlog, ylog in specs:
            try:
                r = _chart(job, pts, links, by_name, fname, xk, yk, xl, yl,
                           f"{title} · 物流状态点与过程线", xlog=xlog, ylog=ylog)
                if r:
                    made.append(r)
            except Exception:
                pass
        # 压容图（需比容）
        if sum(1 for p in pts if p.get("v")) >= 2:
            try:
                r = _chart(job, pts, links, by_name, "pv.png", "v", "P",
                           r"比容 $v$ [$\mathrm{m^3/kg}$]", r"压力 $p$ [bar]", r"压容图（$p$–$v$）· 物流状态点与过程线",
                           xlog=True, ylog=True)
                if r:
                    made.append(r)
            except Exception:
                pass

    # 能量分析相关的附加图：T–Q 公用工程温位图、能质系数–温度图
    terms = []
    try:
        ep = job / "energy_summary.json"
        if ep.is_file():
            terms = json.loads(ep.read_text(encoding="utf-8")).get("terms") or []
    except Exception:
        terms = []
    try:
        r = _tq_chart(job, terms)
        if r:
            made.append(r)
    except Exception:
        pass
    T0 = _f(Tamb)
    if T0 is None or T0 < 100:
        T0 = 298.15
    try:
        r = _utility_exergy_chart(job, terms)
        if r:
            made.append(r)
    except Exception:
        pass
    try:
        r = _quality_chart(job, T0, terms)
        if r:
            made.append(r)
    except Exception:
        pass
    return made
