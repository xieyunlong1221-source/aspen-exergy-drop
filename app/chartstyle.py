r"""论文级统一绘图样式与防重叠标注算法（中文宋体 + 英文/数字 Times New Roman + STIX 数学上下角标）。

供 thermocharts.py / energyanal.py / docxgen.py / pipeline.py 复用，确保全部导出的 PNG 图表：
1. 字体一致：中文宋体（SimSun / NSimSun / Songti SC / Noto Serif CJK SC），英文与数字 Times New Roman，
   数学公式上下角标使用 STIX（与 Times New Roman 风格一致）；
2. 视觉一致：学术期刊低饱和深蓝/砖红/深青配色、内向刻度线、克制虚线网格、高分辨率（220 DPI）；
3. 标注不重叠：多圈螺旋候选位置 + 真实像素边界检测 + 画布边界/曲线/点/图例避障 + 坐标轴自动留白。
"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path

# 学术期刊配色（深海蓝 / 砖红 / 翠绿 / 琥珀 / 紫罗兰 / 灰阶）
PALETTE = {
    "navy": "#1B4F8A",
    "navy_dark": "#1B365D",
    "navy_light": "#A9C4E4",
    "navy_fill": "#EBF3FA",
    "red": "#C0392B",
    "red_light": "#F1B0A8",
    "red_fill": "#FDECEB",
    "teal": "#148F77",
    "green": "#1E8449",
    "amber": "#D97706",
    "amber_fill": "#FEF5E7",
    "amber_ink": "#8A4B08",
    "purple": "#6C3483",
    "purple_light": "#D2B4DE",
    "orange": "#D35400",
    "ink": "#1A202C",
    "label": "#2D3748",
    "muted": "#64748B",
    "grid": "#CBD5E1",
    "spine": "#475569",
    "leader": "#94A3B8",
}

DONUT_COLORS = [
    "#1B365D", "#2B5B84", "#3E7CB1", "#5B9BD5",
    "#7EB2DD", "#A3C8E8", "#C4DCF2", "#D9E8F6", "#CBD5E1",
]

DEFAULT_DPI = 220

_CJK_FONT_CANDIDATES = (
    "SimSun",
    "NSimSun",
    "Songti SC",
    "Noto Serif CJK SC",
    "Source Han Serif SC",
    "STSong",
    "FangSong",
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Noto Sans CJK SC",
    "Source Han Sans SC",
)

_WIN_FONT_FILES = (
    "simsun.ttc",
    "simsunb.ttf",
    "STSONG.TTF",
    "msyh.ttc",
    "simhei.ttf",
    "times.ttf",
)

_RESOLVED_CJK_FONTS: list[str] | None = None


def _resolve_cjk_fonts() -> list[str]:
    """检测本机真正可用且包含中文字形（优先同时含 U+3DB2「㶲」）的字体顺序。"""
    global _RESOLVED_CJK_FONTS
    if _RESOLVED_CJK_FONTS is not None:
        return list(_RESOLVED_CJK_FONTS)
    try:
        from matplotlib import font_manager as fm
        from matplotlib import ft2font as ft2
    except Exception:
        return []

    # 若缓存过旧未收录 Windows 宋体/雅黑，按路径主动注册一次
    existing = {getattr(f, "name", "") for f in getattr(fm.fontManager, "ttflist", [])}
    if "SimSun" not in existing:
        win_dirs = []
        windir = os.environ.get("WINDIR") or r"C:\Windows"
        win_dirs.append(Path(windir) / "Fonts")
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            win_dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
        for d in win_dirs:
            if not d.is_dir():
                continue
            for fn in _WIN_FONT_FILES:
                fp = d / fn
                if fp.is_file():
                    try:
                        fm.fontManager.addfont(str(fp))
                    except Exception:
                        pass

    by_name: dict[str, list] = {}
    for entry in getattr(fm.fontManager, "ttflist", []):
        nm = getattr(entry, "name", "")
        if nm:
            by_name.setdefault(nm, []).append(entry)

    tier_full: list[str] = []   # 同时支持常用汉字与 CJK 扩展 A「㶲」(U+3DB2)
    tier_basic: list[str] = []  # 支持常用汉字
    for name in _CJK_FONT_CANDIDATES:
        entries = by_name.get(name)
        if not entries:
            continue
        # 优先常规字重（400/normal）文件检查字形表
        entries_sorted = sorted(
            entries,
            key=lambda e: 0 if str(getattr(e, "weight", "")).lower() in ("400", "normal", "regular") else 1,
        )
        has_zh = False
        has_exergy = False
        for e in entries_sorted:
            fname = getattr(e, "fname", None)
            if not fname:
                continue
            try:
                cmap = ft2.FT2Font(fname).get_charmap()
                if ord("温") in cmap and ord("度") in cmap:
                    has_zh = True
                    if ord("㶲") in cmap:
                        has_exergy = True
                        break
            except Exception:
                continue
        if has_zh and has_exergy:
            tier_full.append(name)
        elif has_zh:
            tier_basic.append(name)

    _RESOLVED_CJK_FONTS = tier_full + tier_basic
    return list(_RESOLVED_CJK_FONTS)


def apply_style(rcParams=None):
    """配置 matplotlib 全局论文级样式：中文宋体 + STIX 数学上下角标（与 Times New Roman 风格一致）。

    关键说明（规避 Matplotlib Issue #29173）：
    Matplotlib 渲染含 $...$ 公式的混排文本时，MathTextParser 仅通过 findfont() 读取
    font.serif 首位单一字体渲染非公式字符，不走多字体回退链。因此必须把已验证含中文
    （及 U+3DB2「㶲」）的宋体（SimSun）放在 font.serif 首位，并将标题字重保持 normal
    （Windows simsun.ttc 无物理粗体，设 bold 会触发回退至西文字体导致中文变方框）。
    """
    if rcParams is None:
        from matplotlib import rcParams as _rc
        rcParams = _rc
    cjk = _resolve_cjk_fonts()
    serif_fallback = [
        "SimSun", "NSimSun", "Songti SC", "Noto Serif CJK SC",
        "Source Han Serif SC", "STSong", "FangSong",
        "Microsoft YaHei", "SimHei", "Times New Roman", "DejaVu Serif",
    ]
    sans_fallback = [
        "SimSun", "Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans",
    ]
    rcParams["font.family"] = "serif"
    rcParams["font.serif"] = cjk + [f for f in serif_fallback if f not in cjk]
    rcParams["font.sans-serif"] = cjk + [f for f in sans_fallback if f not in cjk]
    rcParams["font.weight"] = "normal"
    rcParams["axes.titleweight"] = "normal"
    rcParams["mathtext.fontset"] = "stix"
    rcParams["axes.unicode_minus"] = False
    rcParams["axes.edgecolor"] = PALETTE["spine"]
    rcParams["axes.linewidth"] = 0.85
    rcParams["axes.labelcolor"] = PALETTE["label"]
    rcParams["axes.titlecolor"] = PALETTE["ink"]
    rcParams["xtick.color"] = PALETTE["label"]
    rcParams["ytick.color"] = PALETTE["label"]
    rcParams["xtick.direction"] = "in"
    rcParams["ytick.direction"] = "in"
    rcParams["xtick.major.width"] = 0.8
    rcParams["ytick.major.width"] = 0.8
    rcParams["xtick.minor.width"] = 0.55
    rcParams["ytick.minor.width"] = 0.55
    rcParams["xtick.major.size"] = 4.0
    rcParams["ytick.major.size"] = 4.0
    rcParams["xtick.minor.size"] = 2.2
    rcParams["ytick.minor.size"] = 2.2
    rcParams["grid.color"] = PALETTE["grid"]
    rcParams["grid.linestyle"] = "--"
    rcParams["grid.linewidth"] = 0.6
    rcParams["grid.alpha"] = 0.65
    rcParams["legend.frameon"] = False
    rcParams["savefig.facecolor"] = "white"
    rcParams["figure.facecolor"] = "white"


def style_axes(ax, grid_axis="both", minor_ticks=False, top_right_off=True):
    """统一修饰单坐标轴（刻度线、网格、边框）。"""
    if top_right_off:
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
    for sp in ("left", "bottom"):
        ax.spines[sp].set_color(PALETTE["spine"])
        ax.spines[sp].set_linewidth(0.85)
    if grid_axis:
        ax.grid(axis=grid_axis, which="major", ls="--", lw=0.6, color=PALETTE["grid"], alpha=0.65, zorder=0)
    if minor_ticks:
        try:
            ax.minorticks_on()
            ax.grid(axis=grid_axis or "both", which="minor", ls=":", lw=0.45, color="#E2E8F0", alpha=0.55, zorder=0)
        except Exception:
            pass
    ax.tick_params(axis="both", which="major", labelsize=9.2, colors=PALETTE["label"], direction="in", length=4.0, width=0.8)
    ax.tick_params(axis="both", which="minor", colors=PALETTE["muted"], direction="in", length=2.2, width=0.55)


def sample_curve_boxes(ax, xs, ys, pad_px=5.0, max_samples=48):
    """将曲线采样点转为显示像素障碍框，供 place_labels 避开曲线本体。"""
    boxes = []
    n = min(len(xs), len(ys))
    if n <= 0:
        return boxes
    try:
        trans = ax.transData.transform
    except Exception:
        return boxes
    step = max(1, n // max_samples)
    for i in range(0, n, step):
        try:
            px, py = trans((xs[i], ys[i]))
            if math.isfinite(px) and math.isfinite(py):
                boxes.append((px - pad_px, py - pad_px, px + pad_px, py + pad_px))
        except Exception:
            continue
    return boxes


def place_labels(ax, fig, items, fontsize=7.8, avoid_boxes=None, pad_px=4.0, prefer_inside=True):
    """增强型防重叠标签排布：
    - 多圈 16 方位候选偏移（近 → 中 → 远共 64 个候选位）；
    - 同时惩罚：已排布标签重叠、数据点重叠、障碍框（曲线/箭头/图例）重叠、超出坐标轴边界；
    - 距离点较远时自动加细灰色引线与白底圆角标签框；
    - 返回已放置的像素框列表，供后续元素继续避让。
    items = [(x, y, text, color), ...]
    """
    if not items:
        return []
    try:
        fig.canvas.draw()
        trans = ax.transData.transform
        ax_box = ax.get_window_extent()
        ax_x0, ax_y0, ax_x1, ax_y1 = ax_box.x0, ax_box.y0, ax_box.x1, ax_box.y1
    except Exception:
        trans = None
        ax_x0 = ax_y0 = -1e9
        ax_x1 = ax_y1 = 1e9

    sc = fig.dpi / 72.0
    fs = fontsize * sc

    def text_wh(t):
        # 剔除 mathtext 控制符后再估算宽度，准确处理 \varphi / ^\circ / \mathrm{...} 等
        s = str(t)
        s = re.sub(r"\\(?:mathrm|text|mathbf|mathit)\{([^}]*)\}", r"\1", s)
        s = re.sub(r"\\[A-Za-z]+", "X", s)
        plain = s.replace("$", "").replace("{", "").replace("}", "").replace("\\", "").replace("^", "").replace("_", "")
        w = sum((fs * 1.04 if ord(ch) > 127 else fs * 0.56) for ch in plain) + 8.0 * sc / 2.2
        h = fs * 1.38 + 4.0 * sc / 2.2
        return w, h

    pboxes = list(avoid_boxes or [])
    if trans is not None:
        for x, y, _t, _c in items:
            try:
                px, py = trans((x, y))
                if math.isfinite(px) and math.isfinite(py):
                    pboxes.append((px - 6.0, py - 6.0, px + 6.0, py + 6.0))
            except Exception:
                pass

    # 多圈候选偏移（pt）：先近距、再中距、再远距，覆盖全部 16 方位
    cands = [
        # Ring 1: 近距（不需要引线）
        (8, 6), (8, -9), (-8, 6), (-8, -9),
        (0, 10), (0, -12), (11, 0), (-11, 0),
        # Ring 2: 中近距
        (14, 11), (14, -14), (-14, 11), (-14, -14),
        (18, 4), (-18, 4), (18, -6), (-18, -6),
        (0, 18), (0, -20),
        # Ring 3: 中距（带细引线）
        (24, 16), (24, -18), (-24, 16), (-24, -18),
        (28, 0), (-28, 0), (12, 24), (-12, 24), (12, -26), (-12, -26),
        (0, 28), (0, -30),
        # Ring 4: 中远距
        (36, 12), (-36, 12), (36, -14), (-36, -14),
        (34, 26), (-34, 26), (34, -28), (-34, -28),
        (42, 0), (-42, 0), (0, 38), (0, -40),
        # Ring 5: 远距兜底（密集簇自动散开）
        (52, 18), (-52, 18), (52, -20), (-52, -20),
        (22, 42), (-22, 42), (22, -44), (-22, -44),
        (64, 8), (-64, 8), (64, -10), (-64, -10),
        (0, 52), (0, -54), (48, 36), (-48, 36), (48, -38), (-48, -38),
        (76, 22), (-76, 22), (76, -24), (-76, -24),
        # Ring 6: 极密集簇兜底
        (0, 66), (0, -68), (88, 0), (-88, 0),
    ]

    placed = []
    # 优先排布标签较长或靠近边界/高位的点，再依次排其余点
    order = sorted(range(len(items)), key=lambda i: (-len(str(items[i][2])), -items[i][1]))
    results = [None] * len(items)

    def _overlap_area(a, b, pad=0.0):
        ox = min(a[2] + pad, b[2] + pad) - max(a[0] - pad, b[0] - pad)
        oy = min(a[3] + pad, b[3] + pad) - max(a[1] - pad, b[1] - pad)
        return (ox * oy) if (ox > 0 and oy > 0) else 0.0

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
        for idx_c, (dx, dy) in enumerate(cands):
            dxp, dyp = dx * sc, dy * sc
            if dx > 0:
                x0 = px + dxp
            elif dx < 0:
                x0 = px + dxp - w
            else:
                x0 = px - w * 0.5
            x1 = x0 + w
            if dy > 0:
                y0 = py + dyp
            elif dy < 0:
                y0 = py + dyp - h
            else:
                y0 = py - h * 0.5
            y1 = y0 + h
            box = (x0, y0, x1, y1)

            cost = 0.0
            if trans is not None:
                # 1) 与已排布标签的重叠（强惩罚）
                for b in placed:
                    ov = _overlap_area(box, b, pad=pad_px)
                    if ov > 0:
                        cost += ov * 10.0
                # 2) 与数据点/曲线/障碍框的重叠
                for b in pboxes:
                    ov = _overlap_area(box, b, pad=2.0)
                    if ov > 0:
                        cost += ov * 3.0
                # 3) 超出坐标轴框惩罚（优先留在图内）
                if prefer_inside:
                    out_l = max(0.0, ax_x0 + 4.0 - x0)
                    out_r = max(0.0, x1 - (ax_x1 - 4.0))
                    out_b = max(0.0, ax_y0 + 4.0 - y0)
                    out_t = max(0.0, y1 - (ax_y1 - 4.0))
                    if out_l or out_r or out_b or out_t:
                        cost += (out_l + out_r + out_b + out_t) * h * 6.0
            # 4) 轻微距离代价：零冲突时优先选离点最近的位置
            cost += idx_c * 0.15
            if best is None or cost < best[3]:
                best = (dx, dy, box, cost)
            if cost <= idx_c * 0.15 + 0.01:
                break
        dx, dy, box, _ = best
        placed.append(box)
        results[i] = (dx, dy, box)

    for i, (x, y, t, c) in enumerate(items):
        dx, dy, _ = results[i]
        ha = "left" if dx > 0 else ("right" if dx < 0 else "center")
        va = "bottom" if dy > 0 else ("top" if dy < 0 else "center")
        far = (math.hypot(dx, dy) >= 15.0)
        kw = dict(
            xy=(x, y), xytext=(dx, dy), textcoords="offset points",
            ha=ha, va=va, fontsize=fontsize, color=c, zorder=7,
            bbox=dict(boxstyle="round,pad=0.18", fc="white", ec="#E2E8F0" if far else "none",
                      lw=0.45, alpha=0.92),
        )
        if far:
            kw["arrowprops"] = dict(arrowstyle="-", color=PALETTE["leader"], lw=0.72, shrinkA=0, shrinkB=3)
        try:
            ax.annotate(t, **kw)
        except Exception:
            pass
    return placed


def stagger_vertical(ys, min_gap, ymin=None, ymax=None):
    """对纵向密集分布的标注坐标进行防重叠微调，保持原序并尽量贴近原始位置。"""
    n = len(ys)
    if n <= 1:
        return list(ys)
    idx = sorted(range(n), key=lambda i: ys[i])
    pos = [float(ys[i]) for i in idx]
    # 前向推开
    for k in range(1, n):
        if pos[k] - pos[k - 1] < min_gap:
            pos[k] = pos[k - 1] + min_gap
    # 若提供上界，回推居中
    if ymax is not None and pos[-1] > ymax:
        shift = pos[-1] - ymax
        pos = [v - shift for v in pos]
    if ymin is not None and pos[0] < ymin:
        pos[0] = ymin
        for k in range(1, n):
            if pos[k] - pos[k - 1] < min_gap:
                pos[k] = pos[k - 1] + min_gap
    out = [0.0] * n
    for k, i in enumerate(idx):
        out[i] = pos[k]
    return out
