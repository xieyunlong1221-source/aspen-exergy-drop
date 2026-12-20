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
from pathlib import Path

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
    if x >= 0.95:
        return "#F53F3F"   # 汽相
    if x > 0.05:
        return "#722ED1"   # 两相
    return "#165DFF"       # 液相


def _place_labels(ax, fig, items, fontsize=7.7, avoid_boxes=None):
    """在数据点旁自动选不与其它标签/数据点重叠的位置，必要时画细引线。items=[(x,y,text,color)]"""
    if not items:
        return
    try:
        fig.canvas.draw()
        trans = ax.transData.transform
    except Exception:
        trans = None
    sc = fig.dpi / 72.0
    fs = fontsize * sc  # px

    def text_wh(t):
        w = sum((fs * 1.02 if ord(ch) > 127 else fs * 0.58) for ch in t) + 4
        return w, fs * 1.28 + 2

    pboxes = list(avoid_boxes or [])
    if trans is not None:
        for x, y, t, c in items:
            try:
                px, py = trans((x, y))
                pboxes.append((px - 4, py - 4, px + 4, py + 4))
            except Exception:
                pass
    # 候选偏移（单位 pt）：右/左/上/下 + 斜向 + 远距离
    cands = [(7, 5), (7, -12), (-7, 5), (-7, -12), (0, 8), (0, -14),
             (12, 2), (-12, 2), (14, 11), (14, -17), (-14, 11), (-14, -17),
             (22, 0), (-22, 0), (22, 16), (-22, 16), (22, -20), (-22, -20),
             (34, 8), (-34, 8), (34, -16), (-34, -16), (0, 20), (0, -26),
             (46, 10), (-46, 10), (46, -18), (-46, -18), (0, 32), (0, -38)]
    placed = []
    order = sorted(range(len(items)), key=lambda i: -items[i][1])
    results = [None] * len(items)
    for i in order:
        x, y, t, c = items[i]
        w, h = text_wh(t)
        if trans is not None:
            try:
                px, py = trans((x, y))
            except Exception:
                px = py = 0.0
        else:
            px = py = 0.0
        best = None
        for dx, dy in cands:
            dxp, dyp = dx * sc, dy * sc
            x0 = px + dxp if dx >= 0 else px + dxp - w
            x1 = x0 + w
            y0 = py + dyp if dy >= 0 else py + dyp - h
            y1 = y0 + h
            ov = 0.0
            if trans is not None:
                for b in placed + pboxes:
                    ox = min(x1, b[2]) - max(x0, b[0])
                    oy = min(y1, b[3]) - max(y0, b[1])
                    if ox > 0 and oy > 0:
                        ov += ox * oy
            if ov <= 0.01:
                best = (dx, dy, (x0, y0, x1, y1), 0.0)
                break
            if best is None or ov < best[3]:
                best = (dx, dy, (x0, y0, x1, y1), ov)
        dx, dy, box, ov = best
        placed.append(box)
        results[i] = (dx, dy, ov)

    for i, (x, y, t, c) in enumerate(items):
        dx, dy, ov = results[i]
        far = (abs(dx) >= 14 or abs(dy) >= 14)
        kw = dict(xy=(x, y), xytext=(dx, dy), textcoords="offset points",
                  ha="left" if dx >= 0 else "right",
                  va="bottom" if dy >= 0 else "top",
                  fontsize=fontsize, color=c, zorder=6,
                  bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.72))
        if far:
            kw["arrowprops"] = dict(arrowstyle="-", color="#c9cdd4", lw=0.6, shrinkA=0, shrinkB=2)
        try:
            ax.annotate(t, **kw)
        except Exception:
            pass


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

    # 链接端点的坐标也纳入跨度判断
    allx = list(xs) + [p[xk] for p in by_name.values() if ok(p)]
    ally = list(ys) + [p[yk] for p in by_name.values() if ok(p)]
    xlog = _use_log(allx, xlog, 5.0)
    ylog = _use_log(ally, ylog, 4.0)

    fig, ax = plt.subplots(figsize=(9.0, 5.5), dpi=200)
    sizes = [26 + 28 * max(0.0, min(4.0, math.log10(1.0 + g["m"] * 10.0))) for g in groups]
    cols = [_color_for_x(g["x"]) for g in groups]
    ax.scatter(xs, ys, s=sizes, c=cols, alpha=0.88, edgecolors="white", linewidths=0.9, zorder=4)

    # 先设定坐标范围/刻度，便于过程线标签用显示坐标计算垂直偏移
    if xlog:
        ax.set_xscale("log")
    if ylog:
        ax.set_yscale("log")
    ax.margins(x=0.16, y=0.14)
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
        col = "#F77234" if lk["dir"] == "heat" else ("#0FC6C2" if lk["dir"] == "cool" else "#86909c")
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
                        rad = 0.16 * (1.0 if li % 2 == 0 else -1.0)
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

    for (lk, x0, y0, x1, y1, col, rad, ux, uy) in link_labels:
        try:
            ap = dict(arrowstyle="-|>", color=col, lw=1.5, alpha=0.9, shrinkA=4, shrinkB=5, mutation_scale=9)
            if abs(rad) > 1e-9:
                ap["connectionstyle"] = f"arc3,rad={rad}"
            ax.annotate("", xy=(x1, y1), xytext=(x0, y0), arrowprops=ap, zorder=3)
        except Exception:
            pass
    # 过程线标签：放在箭头中点沿法向偏移 ~11 pt 处，避开线条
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
                # 标签：法向外侧 17 pt + 沿箭头方向错开 ±9 pt（相近箭头间避免相互叠印）
                along = 9.0 if lidx % 2 == 0 else -9.0
                ox_pt = ux * 17.0 + (vx / vln) * along
                oy_pt = -uy * 17.0 - (vy / vln) * along
            ax.annotate(lk["unit"], xy=(gx, gy), xytext=(ox_pt, oy_pt), textcoords="offset points",
                        fontsize=7.0, color=col, ha="center", va="center", zorder=5,
                        bbox=dict(boxstyle="round,pad=0.16", fc="white", ec="none", alpha=0.78))
        except Exception:
            pass

    items = []
    for g in groups:
        names = g["names"]
        lbl = "/".join(names) if len(names) <= 3 else "/".join(names[:3]) + f" 等{len(names)}股"
        items.append((g["rep"][xk], g["rep"][yk], lbl, "#1d2129"))
    try:
        _place_labels(ax, fig, items)
    except Exception:
        for x, y, lbl, c in items:
            ax.annotate(lbl, (x, y), xytext=(5, 5), textcoords="offset points", fontsize=7.4)

    if ylog:
        ylabel = ylabel + "（对数轴）"
    if xlog:
        xlabel = xlabel + "（对数轴）"
    ax.set_xlabel(xlabel, fontsize=10.5, color="#1d1d1f", labelpad=6)
    ax.set_ylabel(ylabel, fontsize=10.5, color="#1d1d1f", labelpad=6)
    ax.set_title(title, fontsize=12.2, color="#1d1d1f", pad=10, fontweight="semibold")
    ax.grid(which="major", ls=":", alpha=0.45, color="#8e8e93", lw=0.7)
    ax.grid(which="minor", ls=":", alpha=0.22, color="#c7c7cc", lw=0.5)
    ax.minorticks_on()
    ax.tick_params(axis="both", which="major", labelsize=9.6, colors="#3a3a3c", width=0.8, length=4)
    ax.tick_params(axis="both", which="minor", colors="#8e8e93", width=0.5, length=2)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    for sp in ("left", "bottom"):
        ax.spines[sp].set_color("#8e8e93")
        ax.spines[sp].set_linewidth(0.8)
    if legend:
        from matplotlib.lines import Line2D
        handles = [
            Line2D([0], [0], marker="o", color="none", markerfacecolor="#F53F3F", markeredgecolor="white", markersize=8, label="汽相 (x≥0.95)"),
            Line2D([0], [0], marker="o", color="none", markerfacecolor="#722ED1", markeredgecolor="white", markersize=8, label="两相 (0.05<x<0.95)"),
            Line2D([0], [0], marker="o", color="none", markerfacecolor="#165DFF", markeredgecolor="white", markersize=8, label="液相 (x≤0.05)"),
            Line2D([0], [0], color="#F77234", lw=2.0, marker=">", markersize=6, label="过程线：吸热/升温"),
            Line2D([0], [0], color="#0FC6C2", lw=2.0, marker=">", markersize=6, label="过程线：放热/降温"),
        ]
        fig.legend(handles=handles, loc="lower center", ncol=5, frameon=False, fontsize=8.6,
                   bbox_to_anchor=(0.5, 0.005), handletextpad=0.4, columnspacing=1.4)
        fig.tight_layout(rect=(0, 0.055, 1, 1))
    else:
        fig.tight_layout()
    out = job / fname
    fig.savefig(str(out), dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return fname


def _tq_chart(job: Path, terms):
    if not terms:
        return None
    fig, ax = plt.subplots(figsize=(7.9, 4.5), dpi=170)
    ys = []
    for t in terms:
        try:
            y = float(t.get("temperature_C") or 0.0)
            q = float(t.get("duty_kW") or 0.0)
        except Exception:
            continue
        if q <= 0:
            continue
        d_ = str(t.get("direction") or "")
        is_in = d_ == "in"
        is_int = d_ == "internal"
        ys.append(y)
        xv = q if (is_in or is_int) else -q
        col_ = "#722ED1" if is_int else ("#F53F3F" if is_in else "#165DFF")
        ax.barh(y, xv, height=2.4, color=col_, alpha=0.80, edgecolor="white")
        _lbl = f"{t.get('connection', '')}  {q:,.0f} kW" + ("（内部热回收）" if is_int else "")
        ax.annotate(_lbl, xy=(xv, y),
                    xytext=(4 if (is_in or is_int) else -4, 3), textcoords="offset points",
                    ha="left" if (is_in or is_int) else "right", fontsize=7.6, color="#1d2129")
    if not ys:
        plt.close(fig)
        return None
    ax.axvline(0, color="#86909c", lw=0.8)
    ax.set_xlabel("热负荷 [kW]（右：热入 / 紫色：内部热回收 / 左：热出）", fontsize=9.5, color="#4e5969")
    ax.set_ylabel("温位 T [°C]", fontsize=9.5, color="#4e5969")
    ax.set_title("公用工程温位–热负荷图（T–Q）", fontsize=11.5, color="#1d2129")
    ax.grid(axis="x", ls=":", alpha=0.42)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    fig.tight_layout()
    fig.savefig(str(job / "tq.png"), dpi=170, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return "tq.png"


def _utility_exergy_chart(job: Path, terms):
    """公用工程/热负荷项：热量 Q 与热㶲 E 对比（能量品质 φ = E/Q = 1 − T0/T）。"""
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
    fig, ax = plt.subplots(figsize=(8.4, max(3.2, 0.62 * n + 1.5)), dpi=170)
    from matplotlib.patches import Patch
    ymax = 0.0
    emin = 0.0
    _dirtxt = {"in": "热入", "out": "热出", "internal": "内部热回收"}
    for i, it in enumerate(items):
        _dd = it["dir"]
        col_q = {"in": "#FFB08A", "out": "#9EC2FF", "internal": "#D3BDF5"}[_dd]
        col_e = {"in": "#F53F3F", "out": "#165DFF", "internal": "#722ED1"}[_dd]
        ax.barh(i + 0.19, it["q"], height=0.36, color=col_q, edgecolor="white", zorder=3)
        ax.barh(i - 0.19, it["e"], height=0.36, color=col_e, edgecolor="white", zorder=3)
        phi = it["e"] / it["q"] if it["q"] > 0 else 0.0
        ymax = max(ymax, it["q"])
        emin = min(emin, it["e"])
        _ax = max(it["q"], it["e"]) if it["e"] >= 0 else it["q"]
        ax.annotate(f"Q = {it['q']:,.1f} kW　E = {it['e']:,.2f} kW　φ = {phi:.3f}",
                    xy=(_ax, i + 0.19), xytext=(4, 0), textcoords="offset points",
                    va="center", ha="left", fontsize=7.5, color="#1d2129")
    labels = []
    for it in items:
        tv = f"  @{it['T']:.1f} °C" if it["T"] is not None else ""
        labels.append(f"{it['name']}{tv}（{_dirtxt[it['dir']]}）")
    ax.set_yticks(range(n))
    ax.set_yticklabels(labels, fontsize=8.2, color="#1d2129")
    ax.set_xlim((emin * 1.15 if emin < 0 else 0.0), ymax * 1.62 if ymax > 0 else 1.0)
    if emin < 0:
        ax.axvline(0, color="#86909c", lw=0.8)
    ax.set_xlabel("热负荷 [kW]", fontsize=9.5, color="#4e5969")
    ax.set_title("公用工程/热负荷项：热量 Q 与热㶲 E 对比（φ = E/Q = 1 − T0/T）", fontsize=11.2, color="#1d2129")
    ax.grid(axis="x", ls=":", alpha=0.42)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    handles = [Patch(facecolor="#FFB08A", label="热入 热量 Q"), Patch(facecolor="#F53F3F", label="热入 热㶲 E"),
               Patch(facecolor="#9EC2FF", label="热出 热量 Q"), Patch(facecolor="#165DFF", label="热出 热㶲 E")]
    if any(it["dir"] == "internal" for it in items):
        handles += [Patch(facecolor="#D3BDF5", label="内部热回收 Q"), Patch(facecolor="#722ED1", label="内部热回收 E")]
    ax.legend(handles=handles, fontsize=7.6, frameon=False, loc="lower right", ncol=2)
    fig.tight_layout()
    fig.savefig(str(job / "utility_exergy.png"), dpi=170, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return "utility_exergy.png"


def _quality_chart(job: Path, T0: float, terms):
    """能质系数–温度图：φ(T) = 1 − T0/T；标注各热负荷项的温位、φ 与热量·φ（同温位项合并标注）。"""
    t0c = T0 - 273.15
    # 温区按实际热负荷项动态确定：高温（>320 °C 的蒸汽/加热炉）不裁剪；低于环境的项也保留
    _tt = []
    for t in terms or []:
        try:
            _q = float(t.get("duty_kW") or 0.0)
            _tc = t.get("process_temperature_C")
            if _tc is None:
                _tc = t.get("temperature_C")
            _tc = float(_tc)
            if _q > 0:
                _tt.append(_tc)
        except Exception:
            continue
    tmin = min([t0c + 5.0, 20.0] + ([min(_tt) - 10.0] if _tt else []))
    tmin = max(tmin, -120.0)
    tmax = max([320.0] + ([max(_tt) + 20.0] if _tt else []))
    xs, ys = [], []
    n = 240
    for i in range(n + 1):
        tc = tmin + (tmax - tmin) * i / n
        if tc + 273.15 <= 1.0:
            continue
        phi = 1.0 - T0 / (tc + 273.15)
        xs.append(tc); ys.append(phi)
    fig, ax = plt.subplots(figsize=(8.4, 4.8), dpi=170)
    ax.plot(xs, ys, color="#165DFF", lw=2.2, zorder=3,
            label=f"能质系数 φ(T) = 1 − T0/T（T0 = {T0:.2f} K / {t0c:.2f} °C）")
    ax.fill_between(xs, 0, ys, color="#e8f0ff", alpha=0.55, lw=0)
    ax.axvline(t0c, color="#86909c", ls="--", lw=0.9)

    # 同温位（±0.5 °C）的热负荷项合并成一个标注点；低温（< T0，φ<0）项同样保留
    bucket: dict = {}
    for t in terms:
        try:
            q = float(t.get("duty_kW") or 0.0)
            e_ = float(t.get("exergy_kW") or 0.0)
            tc = t.get("process_temperature_C")
            if tc is None:
                tc = t.get("temperature_C")
            tc = float(tc)
        except Exception:
            continue
        if abs(q) <= 1e-12 or tc + 273.15 <= 1.0:
            continue
        key = round(tc * 2.0) / 2.0
        b = bucket.setdefault(key, {"tc": tc, "names": [], "e": 0.0, "q": 0.0, "dirs": set()})
        b["names"].append(str(t.get("connection", "")))
        b["q"] += q
        b["e"] += e_          # 表内热㶲（按公用工程温位算；低温项为负的冷量㶲）
        _d = str(t.get("direction") or "")
        b["dirs"].add(_d if _d in ("in", "out", "internal") else "out")

    items = []
    for key in sorted(bucket):
        b = bucket[key]
        tc = b["tc"]
        phi = 1.0 - T0 / (tc + 273.15)
        e_sum = b["e"]
        ind = b["dirs"] == {"in"}
        outd = b["dirs"] == {"out"}
        intd = b["dirs"] == {"internal"}
        col = "#F53F3F" if ind else ("#165DFF" if outd else ("#722ED1" if intd else "#FA8C16"))
        mk = "o" if ind else ("s" if outd else ("P" if intd else "D"))
        ax.scatter([tc], [phi], s=50, c=col, marker=mk, edgecolors="white", linewidths=0.9, zorder=5)
        nm = "/".join(b["names"]) if len(b["names"]) <= 3 else "/".join(b["names"][:2]) + f" 等{len(b['names'])}项"
        txt = f"{nm}  {tc:.1f} °C · φ={phi:.3f} · E={e_sum:,.0f} kW"
        items.append((tc, phi, txt, col))

    ax.set_xlim(tmin - max(6.0, 0.08 * (tmax - tmin)), tmax + 4)
    # 纵轴按曲线 + 标注点动态取值：低温 φ<0、高温 φ>0.8 都不再被截出画布
    _yv = list(ys) + [it[1] for it in items]
    _ylo = min([0.0] + _yv)
    _yhi = max([0.8] + _yv)
    _ypad = max(0.03, 0.06 * (_yhi - _ylo))
    ax.set_ylim(_ylo - _ypad, _yhi + _ypad)
    try:
        _place_labels(ax, fig, items, fontsize=7.5)
    except Exception:
        for x, y, txt, col in items:
            ax.annotate(txt, (x, y), xytext=(6, 8), textcoords="offset points", fontsize=7.5, color=col)
    ax.set_xlabel("温度 T [°C]", fontsize=9.5, color="#4e5969")
    ax.set_ylabel("能质系数 φ [–]", fontsize=9.5, color="#4e5969")
    ax.set_title("能质系数（能量品质）–温度图 · 热量中可用㶲的比例", fontsize=11.3, color="#1d2129")
    ax.grid(ls=":", alpha=0.42)
    ax.legend(fontsize=8.2, frameon=False, loc="upper left")
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    fig.tight_layout()
    fig.savefig(str(job / "quality.png"), dpi=170, bbox_inches="tight", facecolor="white")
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
        rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
        rcParams["axes.unicode_minus"] = False
    except Exception:
        return made

    pts, links, by_name = _collect(ean)
    if pts:
        specs = [
            ("th.png", "h", "T", "h [kJ/kg]", "T [°C]", "温焓图（T–h）", False, False),
            ("ts.png", "s", "T", "s [kJ/(kg·K)]", "T [°C]", "温熵图（T–s）", False, False),
            ("ph.png", "h", "P", "h [kJ/kg]", "p [bar]", "压焓图（p–h）", False, True),
            ("hs.png", "s", "h", "s [kJ/(kg·K)]", "h [kJ/kg]", "焓熵图（h–s，Mollier）", False, False),
            ("tp.png", "T", "P", "T [°C]", "p [bar]", "温压图（T–p）", False, True),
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
                           "v [m³/kg]", "p [bar]", "压容图（p–v）· 物流状态点与过程线",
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
