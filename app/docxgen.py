r"""导出 Word 报告（.docx）——两种模式：
- with_ai=False：只导出结果与图表（KPI、瀑布图、Sankey 图、部件㶲损排序图、部件/物流/能流表、诊断）；
- with_ai=True ：在上一基础上增加「二、AI 智能分析」一章（调用 OpenAI 兼容 chat/completions 接口，
  基于本报告数值生成：总体评价 → 关键发现 → 部件解读 → 局限 → 后续改进建议（最后给出））。

图表来源：
- waterfall.png（已有，ExerPy/plotly 生成）；
- sankey.png：用本机 Edge/Chrome 无头模式对 sankey.html 截图（PIL 自动裁白边）；找不到浏览器则跳过并注明；
- 部件 E_D 排序图：matplotlib 现场生成（Agg，不弹窗）。
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

# 学术论文统一配色（深海蓝 / 墨黑 / 淡冷灰，与 chartstyle.py 保持一致）
ACCENT = "1B365D"
ACCENT_MID = "2B5B84"
ACCENT_WEAK = "EDF2F7"
ZEBRA = "F8FAFC"
BORDER_LIGHT = "CBD5E1"
BORDER_ROW = "E2E8F0"
INK = "1A202C"
MUTED = "4A5568"
FAINT = "718096"
AMBER_WEAK = "FFFBEB"
AMBER_INK = "8A4B08"
AMBER_BAR = "D97706"
BLUE_WEAK = "EFF6FF"
BLUE_INK = "1E3A5F"
RED_INK = "B91C1C"

FONT_EAST = "宋体"
FONT_LATIN = "Times New Roman"


# --------------------------------------------------------------------------- #
# 数据读取
# --------------------------------------------------------------------------- #
def _read_csv(path: Path):
    if not path.is_file():
        return []
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            return [dict(r) for r in csv.DictReader(f)]
    except Exception:
        return []


def _fnum(v, default=None):
    try:
        if v is None or str(v).strip() == "":
            return default
        x = float(v)
        if x != x or x in (float("inf"), float("-inf")):
            return default
        return x
    except Exception:
        return default


def _json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def load_job_data(job: Path) -> dict:
    meta = _json(job / "meta.json", {}) or {}
    comps = _read_csv(job / "components.csv")
    mats = _read_csv(job / "material_connections.csv")
    nons = _read_csv(job / "non_material_connections.csv")
    notes = _json(job / "notes.json", []) or []
    boundary = _json(job / "boundary.json", {}) or {}
    auto_b = _json(job / "auto_boundary.json", boundary) or {}
    parsed = _json(job / "parsed.json", {}) or {}
    amb_raw = parsed.get("ambient_conditions") or {}
    ambient = {}
    try:
        t_k = amb_raw.get("T_K", amb_raw.get("Tamb"))
        p_pa = amb_raw.get("P_Pa", amb_raw.get("pamb"))
        tu = str(amb_raw.get("Tamb_unit") or amb_raw.get("T_unit") or "K").strip().lower()
        pu = str(amb_raw.get("pamb_unit") or amb_raw.get("P_unit") or "Pa").strip().lower()
        if t_k is not None:
            t_k = float(t_k)
            if tu in ("c", "degc"):
                t_k += 273.15
            ambient["T_K"] = t_k
        if p_pa is not None:
            p_pa = float(p_pa)
            if pu == "kpa":
                p_pa *= 1e3
            elif pu == "bar":
                p_pa *= 1e5
            elif pu in ("mpa",):
                p_pa *= 1e6
            ambient["P_Pa"] = p_pa
    except Exception:
        ambient = {}
    tot = None
    body = []
    for r in comps:
        name = str(r.get("Component", "")).strip()
        if name.upper() == "TOT":
            tot = r
        elif name:
            body.append(r)

    def _g(r, k):
        return _fnum(r.get(k))

    tot_ef = _g(tot, "E_F [kW]") if tot else None
    tot_ep = _g(tot, "E_P [kW]") if tot else None
    tot_ed = _g(tot, "E_D [kW]") if tot else None
    tot_el = _g(tot, "E_L [kW]") if tot else None
    tot_eps = _g(tot, "epsilon [%]") if tot else None
    if tot_ef is None:
        tot_ef = sum((_g(r, "E_F [kW]") or 0) for r in body)
        tot_ep = sum((_g(r, "E_P [kW]") or 0) for r in body)
        tot_ed = sum((_g(r, "E_D [kW]") or 0) for r in body)
        tot_el = sum((_g(r, "E_L [kW]") or 0) for r in body)
        tot_eps = (tot_ep / tot_ef * 100.0) if tot_ef else None

    pos_sum = sum(_g(r, "E_D [kW]") or 0 for r in body if (_g(r, "E_D [kW]") or 0) > 0)
    return {
        "job": job,
        "job_id": meta.get("job") or job.name,
        "filename": meta.get("filename") or "?",
        "ext": meta.get("ext") or "",
        "size": meta.get("size_bytes"),
        "uploaded": meta.get("uploaded") or "—",
        "ambient": ambient,
        "kpi": {"E_F": tot_ef, "E_P": tot_ep, "E_D": tot_ed, "E_L": tot_el, "eps": tot_eps},
        "components": body,
        "tot": tot or {},
        "materials": mats,
        "non_material": nons,
        "notes": [str(n) for n in notes],
        "boundary": boundary,
        "auto_boundary": auto_b,
        "relaxed": any("已放宽支持" in str(n) for n in notes),
        "extended": any("已扩展 ExerPy 未内置单元" in str(n) for n in notes),
        "energy": _json(job / "energy_summary.json"),
        "energy_analysis": _json(job / "energy_analysis.json"),
        "pos_ed_sum": pos_sum,
    }


# --------------------------------------------------------------------------- #
# 图表
# --------------------------------------------------------------------------- #
def _mpl_png_ed_chart(data: dict):
    """部件 E_D 横向条形图（BytesIO PNG，中文宋体 + 英文新罗马 + 防截断留白）；失败返回 None。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import rcParams
        import chartstyle as cs

        cs.apply_style(rcParams)

        rows = []
        for r in data["components"]:
            v = _fnum(r.get("E_D [kW]"))
            if v is None:
                continue
            rows.append((str(r.get("Component", "")).strip(), v))
        if not rows:
            return None
        rows.sort(key=lambda x: x[1], reverse=True)
        if len(rows) > 14:
            top = rows[:14]
            rest = sum(v for _, v in rows[14:])
            if abs(rest) > 1e-9:
                top.append(("其他（合计）", rest))
            rows = top
        names = [n for n, _ in rows]
        vals = [v for _, v in rows]
        pos_sum = sum(v for v in vals if v > 0)
        n = len(rows)
        fig_h = max(2.8, 0.48 * n + 1.35)
        fig, ax = plt.subplots(figsize=(8.2, fig_h), dpi=cs.DEFAULT_DPI)
        y = list(range(n))
        colors = [cs.PALETTE["navy"] if v >= 0 else cs.PALETTE["amber"] for v in vals]
        ax.barh(y, vals, color=colors, height=0.60, edgecolor="white", linewidth=0.6, zorder=3)
        ax.axvline(0.0, color=cs.PALETTE["spine"], lw=0.85, zorder=2)
        ax.set_yticks(y)
        ax.set_yticklabels(names, fontsize=9.0, color=cs.PALETTE["ink"])
        ax.invert_yaxis()

        xmin = min(0.0, min(vals))
        xmax = max(0.0, max(vals))
        vmax = max(abs(xmin), abs(xmax), 1.0)
        off = 0.018 * vmax
        for i, v in enumerate(vals):
            if v > 0 and pos_sum > 1e-9:
                lbl = f"{v:,.1f} kW（{v / pos_sum * 100.0:.1f}%）"
            else:
                lbl = f"{v:,.1f} kW"
            ax.text(v + (off if v >= 0 else -off), i, lbl, va="center",
                    ha="left" if v >= 0 else "right", fontsize=8.3, color=cs.PALETTE["ink"], zorder=5)

        left_pad = 0.28 * vmax if xmin < 0 else 0.03 * vmax
        right_pad = 0.36 * vmax
        ax.set_xlim(xmin - left_pad, xmax + right_pad)
        ax.set_ylim(n - 0.35, -0.65)
        ax.set_xlabel(r"部件㶲损 $E_{\mathrm{D}}$ [kW]", fontsize=9.8, color=cs.PALETTE["label"], labelpad=6)
        ax.set_title(r"各部件㶲损 $E_{\mathrm{D}}$ 排序", fontsize=11.4, fontweight="bold", color=cs.PALETTE["ink"], pad=10)
        cs.style_axes(ax, grid_axis="x")
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
        plt.close(fig)
        buf.seek(0)
        return buf
    except Exception:
        return None


def _mpl_png_share(data: dict):
    """部件 E_D 占比环形图（BytesIO PNG）：仅正 E_D，前 8 名 + 其他。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import rcParams
        import chartstyle as cs

        cs.apply_style(rcParams)
        rows = []
        for r in data["components"]:
            v = _fnum(r.get("E_D [kW]"))
            if v is not None and v > 0:
                rows.append((str(r.get("Component", "")).strip(), v))
        if not rows:
            return None
        rows.sort(key=lambda x: x[1], reverse=True)
        if len(rows) > 8:
            top = rows[:8]
            top.append(("其他", sum(v for _, v in rows[8:])))
            rows = top
        total = sum(v for _, v in rows)
        names = [f"{n}：{v:,.1f} kW（{v / total * 100:.1f}%）" for n, v in rows]
        vals = [v for _, v in rows]
        colors = cs.DONUT_COLORS
        fig, ax = plt.subplots(figsize=(8.4, 4.6), dpi=cs.DEFAULT_DPI)
        wedges, _ = ax.pie(
            vals, colors=colors[:len(vals)], startangle=90, counterclock=False,
            wedgeprops=dict(width=0.40, edgecolor="white", linewidth=1.4),
        )
        ax.text(0, 0.02, f"$\\Sigma E_{{\\mathrm{{D}}}}$\n{total:,.1f} kW",
                ha="center", va="center", fontsize=11.0, fontweight="bold",
                color=cs.PALETTE["ink"], linespacing=1.35)
        ax.legend(wedges, names, loc="center left", bbox_to_anchor=(1.02, 0.5),
                  frameon=False, fontsize=8.8, labelspacing=0.65)
        ax.set_title(r"各部件㶲损 $E_{\mathrm{D}}$ 占比（仅统计正㶲损）",
                     fontsize=11.4, fontweight="bold", color=cs.PALETTE["ink"], pad=10)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
        plt.close(fig)
        buf.seek(0)
        return buf
    except Exception:
        return None


def _find_browser():
    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in cands:
        if Path(c).is_file():
            return c
    for name in ("msedge", "chrome", "chromium"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _crop_white(png_path: Path):
    try:
        from PIL import Image, ImageChops
        im = Image.open(png_path).convert("RGB")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        diff = ImageChops.difference(im, bg)
        bbox = diff.getbbox()
        if bbox:
            pad = 18
            box = (max(0, bbox[0] - pad), max(0, bbox[1] - pad),
                   min(im.width, bbox[2] + pad), min(im.height, bbox[3] + pad))
            im.crop(box).save(png_path, format="PNG", optimize=True)
    except Exception:
        pass


def snap_sankey(job: Path):
    """把 sankey.html 用无头浏览器截成 sankey.png；返回路径或 None。"""
    html = job / "sankey.html"
    if not html.is_file():
        return None
    exe = _find_browser()
    if not exe:
        return None
    png = job / "sankey.png"
    prof = tempfile.mkdtemp(prefix="exergy_docx_edge_")
    try:
        cmd = [exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-sandbox",
               "--disable-extensions", "--no-first-run", f"--user-data-dir={prof}",
               "--window-size=1400,900", "--virtual-time-budget=12000",
               f"--screenshot={png}", html.resolve().as_uri()]
        kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "timeout": 60}
        if sys.platform == "win32":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(cmd, **kw)
        if png.is_file() and png.stat().st_size > 3000:
            _crop_white(png)
            return png
    except Exception:
        pass
    finally:
        try:
            shutil.rmtree(prof, ignore_errors=True)
        except Exception:
            pass
    return None


# --------------------------------------------------------------------------- #
# AI 分析
# --------------------------------------------------------------------------- #
def _chat(url: str, key: str, body: dict, timeout: int = 240):
    base = url.rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else base + "/chat/completions"
    req = urllib.request.Request(
        endpoint, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        return False, f"模型接口返回 HTTP {e.code}。{detail}"
    except Exception as e:
        return False, f"请求模型接口失败：{e}"
    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"]
    except Exception:
        return False, "模型响应不是 chat.completions 兼容格式：" + raw[:200]
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    return True, content


def _extract_json(txt: str):
    t = str(txt or "").strip()
    if "```" in t:
        import re as _re
        m = _re.search(r"```(?:json)?\s*(.*?)```", t, _re.S)
        if m:
            t = m.group(1).strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i:j + 1])
        except Exception:
            return None
    return None


def _ai_payload(data: dict) -> dict:
    comps = []
    for r in data["components"]:
        ed = _fnum(r.get("E_D [kW]"))
        comps.append({
            "component": r.get("Component"),
            "E_F_kW": _fnum(r.get("E_F [kW]")),
            "E_P_kW": _fnum(r.get("E_P [kW]")),
            "E_D_kW": ed,
            "E_D_share_of_positive_pct": (round(ed / data["pos_ed_sum"] * 100.0, 1)
                                          if ed is not None and data["pos_ed_sum"] else None),
            "epsilon_pct": _fnum(r.get("epsilon [%]")),
        })
    notes = [s[:220] for s in data["notes"][:14]]
    amb = data["ambient"] or {}
    return {
        "file": data["filename"],
        "ambient": {"T_K": amb.get("T_K"), "P_Pa": amb.get("P_Pa")},
        "kpi": {k: (round(v, 2) if isinstance(v, (int, float)) else v) for k, v in data["kpi"].items()},
        "boundary": data["boundary"],
        "relaxed_support": data["relaxed"],
        "extended_unit_models": data.get("extended", False),
        "components": comps,
        "notes": notes,
        "econ_env_computed": (data["job"] / "env_components.csv").is_file(),
        "energy_and_pinch": _energy_payload(data),
    }


def _energy_payload(data: dict) -> dict:
    """给 AI 的精简能量/夹点摘要（无数据时返回 {}）。"""
    try:
        en = data.get("energy") or {}
        ea = data.get("energy_analysis") or {}
        pin = ea.get("pinch") or {}
        met = ea.get("metrics") or {}
        out = {}
        if isinstance(en, dict) and en:
            out["first_law"] = {k: en.get(k) for k in (
                "hot_utility_total_kW", "cold_utility_total_kW", "internal_recovery_total_kW",
                "net_heat_in_kW", "work_in_total_kW", "work_out_total_kW", "net_work_in_kW",
                "mechanical_loss_total_kW", "stream_enthalpy_change_kW", "closure_residual_kW",
                "closure_residual_rel", "entropy_generation_total_kW_K")}
            out["utility_terms"] = [{"connection": t.get("connection"), "block": t.get("block"),
                                     "direction": t.get("direction"), "duty_kW": t.get("duty_kW"),
                                     "temperature_C": t.get("temperature_C"), "utility": t.get("utility")}
                                    for t in (en.get("terms") or [])]
        if isinstance(ea, dict) and ea:
            out["intensity"] = {k: met.get(k) for k in (
                "product_mass_t_per_h", "hot_utility_kWh_per_t", "cold_utility_kWh_per_t",
                "net_heat_kWh_per_t", "specific_entropy_generation_kJ_per_t_K", "exergy_eff_pct")}
            out["pinch"] = {k: pin.get(k) for k in (
                "dtmin", "QH_min", "QC_min", "heat_recovery", "heat_recovery_ratio",
                "pinch_shifted", "pinch_hot", "pinch_cold", "hot_total", "cold_total")}
            out["pinch_streams"] = [{"name": x.get("name"), "kind": x.get("kind"), "Ts": x.get("Ts"),
                                     "Tt": x.get("Tt"), "Q_kW": x.get("Q_kW"), "iso": x.get("iso"),
                                     "source": x.get("source")} for x in (ea.get("pinch_streams") or [])]
            out["utility_saving_upper_bound_kW"] = {"hot": met.get("hot_utility_saving_kW"),
                                                    "cold": met.get("cold_utility_saving_kW")}
            dg = ea.get("diagnosis") or {}
            out["diagnosis"] = [{"level": x.get("level"), "title": x.get("title"), "detail": x.get("detail")}
                                for x in (dg.get("items") or [])]
            out["pinch_matches"] = dg.get("matches") or []
            out["reconcile"] = dg.get("reconcile") or {}
        return out
    except Exception:
        return {}


def ai_analyze(data: dict, url: str, key: str, model: str, effort: str = "") -> dict:
    system = (
        "你是化工过程能量系统与有效能（㶲）分析专家。根据给定的 Aspen Plus 流程㶲分析结果（JSON），"
        "写一份专业、克制、可溯源的中文分析，严格只输出一个 JSON 对象（不要任何解释文字或 Markdown），字段如下：\n"
        "{\n"
        "  \"summary\": \"总体评价，150~260 字：㶲效率水平、主要㶲损去向、总体判断\",\n"
        "  \"key_findings\": [\"关键发现 4~7 条，每条带具体部件名与数值（kW 或 %）\"],\n"
        "  \"component_analysis\": [{\"component\": \"部件名（必须取自输入列表）\", \"comment\": \"一句话解读（1~2 句）：该部件㶲损/㶲效率为何这样、有何含义\"}],\n"
        "  \"limitations\": [\"本次模型与计算口径的局限/注意事项（如放宽口径黑箱、闭合偏差、参考态、化学㶲简化、未填经济参数等，按输入如实写）\"],\n"
        "  \"improvements\": [{\"priority\": \"高|中|低\", \"title\": \"改进方向标题\", \"detail\": \"具体可操作做法（改哪个参数/部件/需要补算什么数据）\", \"expected_effect\": \"预期效果或收益判断（定性或基于给定数值的估算，别编造）\"}]\n"
        "}\n"
        "硬性要求：\n"
        "1) 所有结论必须基于给定数值，不得编造输入里没有的数据；不确定就明说需核实；输出前逐条自查：文中出现的每个数字必须与输入 JSON 一致。\n"
        "2) improvements 必须放在分析的最后给出（JSON 字段顺序也放最后），至少 4 条、按优先级排序，"
        "要结合具体部件与本次数值（例如某换热器/塔/阀的㶲损占比、热集成的可能位置、需补充的物性或经济数据）。\n"
        "3) 若 relaxed_support=true（仍有未识别单元按黑箱处理），必须把系统闭合偏差（TOT 行 E_D 为负或 ε>100%）写进 limitations，不要把它当真实物理收益；"
        "若 extended_unit_models=true，说明 RadFrac/Decanter 等已按单元类型建模（非黑箱），可正常解读其 E_D，但 TOT 行闭合异常仍须如实写入 limitations。\n"
        "4) component_analysis 只点评 E_D 较大或异常的部件（最多 8 个）；key_findings 与 improvements 用中文。"
    )
    user = json.dumps(_ai_payload(data), ensure_ascii=False)
    last_err = "未知错误"
    content = ""
    for attempt in range(3):
        body = {"model": model, "temperature": 0.3,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]}
        if effort:
            body["reasoning_effort"] = effort
        ok, res = _chat(url, key, body, timeout=240)
        if ok:
            content = res
            break
        last_err = res
        time.sleep(2.0 if attempt == 0 else 4.0)
    else:
        return {"ok": False, "error": last_err}
    parsed = _extract_json(content)
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "模型未返回合法 JSON 分析", "raw": content[:500]}
    return {"ok": True, "analysis": parsed, "model": model, "effort": effort,
            "generated": time.strftime("%Y-%m-%d %H:%M:%S")}


# --------------------------------------------------------------------------- #
# Word 文档工具（中文宋体 + 英文/数字 Times New Roman + 原生上下角标 + 学术三线表）
# --------------------------------------------------------------------------- #
_PPR_ORDER = [
    "pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl",
    "numPr", "suppressLineNumbers", "pBdr", "shd", "tabs", "suppressAutoHyphens",
    "kinsoku", "wordWrap", "overflowPunct", "topLinePunct", "autoSpaceDE", "autoSpaceDN",
    "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind", "contextualSpacing",
    "mirrorIndents", "suppressOverlap", "jc", "textDirection", "textAlignment",
    "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr", "sectPr", "pPrChange",
]
_TBLPR_ORDER = [
    "tblStyle", "tblpPr", "tblOverlap", "bidiVisual", "tblStyleRowBandSize",
    "tblStyleColBandSize", "tblW", "jc", "tblCellSpacing", "tblInd", "tblBorders",
    "shd", "tblLayout", "tblCellMar", "tblLook", "tblCaption", "tblDescription",
]
_TCPR_ORDER = [
    "cnfStyle", "tcW", "gridSpan", "hMerge", "vMerge", "tcBorders", "shd",
    "noWrap", "tcMar", "textDirection", "tcFitText", "vAlign", "hideMark",
]
_TRPR_ORDER = [
    "cnfStyle", "divId", "gridBefore", "gridAfter", "wBefore", "wAfter",
    "cantSplit", "trHeight", "tblHeader", "tblCellSpacing", "jc", "hidden",
]


def _insert_ooxml(parent, child, order_list):
    """按 OOXML 规范顺序插入子元素（如已存在同名标签则先替换），避免 Word 打开告警。"""
    from docx.oxml.ns import qn

    tag = child.tag
    for old in list(parent.findall(tag)):
        parent.remove(old)
    local = tag.split("}")[-1]
    target_idx = order_list.index(local) if local in order_list else len(order_list)
    for i, el in enumerate(list(parent)):
        el_local = el.tag.split("}")[-1]
        el_idx = order_list.index(el_local) if el_local in order_list else len(order_list)
        if el_idx > target_idx:
            parent.insert(i, child)
            return child
    parent.append(child)
    return child


def _set_rfonts(rPr, east=FONT_EAST, latin=FONT_LATIN):
    """强制设置中文字体（宋体）与西文字体（Times New Roman），并清除主题覆盖属性。"""
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    rf = rPr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        # rFonts 在 rPr 中位于 rStyle 之后、其余格式之前
        idx = 1 if (len(rPr) > 0 and rPr[0].tag == qn("w:rStyle")) else 0
        rPr.insert(idx, rf)
    rf.set(qn("w:eastAsia"), east)
    rf.set(qn("w:ascii"), latin)
    rf.set(qn("w:hAnsi"), latin)
    rf.set(qn("w:cs"), latin)
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        if qn(attr) in rf.attrib:
            del rf.attrib[qn(attr)]


def _docx():
    from docx import Document
    from docx.shared import Pt, Cm
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    doc = Document()
    sec = doc.sections[0]
    # 标准 A4 纸张（21.0 cm × 29.7 cm），版心宽 16.6 cm
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(2.35)
    sec.bottom_margin = Cm(2.15)
    sec.left_margin = Cm(2.2)
    sec.right_margin = Cm(2.2)
    sec.header_distance = Cm(1.25)
    sec.footer_distance = Cm(1.25)
    sec.different_first_page_header_footer = True

    # 文档全局默认字体（docDefaults）
    try:
        styles_el = doc.styles.element
        dd = styles_el.find(qn("w:docDefaults"))
        if dd is None:
            dd = OxmlElement("w:docDefaults")
            styles_el.insert(0, dd)
        rPrDef = dd.find(qn("w:rPrDefault"))
        if rPrDef is None:
            rPrDef = OxmlElement("w:rPrDefault")
            dd.insert(0, rPrDef)
        rPr0 = rPrDef.find(qn("w:rPr"))
        if rPr0 is None:
            rPr0 = OxmlElement("w:rPr")
            rPrDef.append(rPr0)
        _set_rfonts(rPr0, FONT_EAST, FONT_LATIN)
    except Exception:
        pass

    # 统一设置主要样式为中文宋体 + 英文 Times New Roman
    for sname in ("Normal", "Heading 1", "Heading 2", "Heading 3", "List Bullet", "List Number"):
        try:
            st = doc.styles[sname]
            st.font.name = FONT_LATIN
            if sname == "Normal":
                st.font.size = Pt(10.5)
            _set_rfonts(st.element.get_or_add_rPr(), FONT_EAST, FONT_LATIN)
        except Exception:
            pass
    return doc


def _font(run, size=None, bold=None, color=None, east=FONT_EAST, latin=FONT_LATIN,
          italic=None, script=None):
    from docx.shared import Pt, RGBColor

    run.font.name = latin
    _set_rfonts(run._element.get_or_add_rPr(), east=east, latin=latin)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    if script == "sub":
        run.font.subscript = True
    elif script == "sup":
        run.font.superscript = True
    return run


# ---- 科学符号与上下角标解析引擎 ----
_UNI_SUB_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉ₓ", "0123456789x")
_UNI_SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")

_CHEM_SPLIT = {
    "CO2e": [("CO", None), ("2", "sub"), ("e", None)],
    "kgCO2e": [("kgCO", None), ("2", "sub"), ("e", None)],
    "tCO2e": [("tCO", None), ("2", "sub"), ("e", None)],
    "CO2": [("CO", None), ("2", "sub")],
    "H2O": [("H", None), ("2", "sub"), ("O", None)],
    "CH4": [("CH", None), ("4", "sub")],
    "NH3": [("NH", None), ("3", "sub")],
    "SO2": [("SO", None), ("2", "sub")],
    "SO3": [("SO", None), ("3", "sub")],
    "NO2": [("NO", None), ("2", "sub")],
    "N2O": [("N", None), ("2", "sub"), ("O", None)],
    "H2S": [("H", None), ("2", "sub"), ("S", None)],
    "H2SO4": [("H", None), ("2", "sub"), ("SO", None), ("4", "sub")],
    "HNO3": [("HNO", None), ("3", "sub")],
    "Ca(OH)2": [("Ca(OH)", None), ("2", "sub")],
    "NOx": [("NO", None), ("x", "sub")],
    "SOx": [("SO", None), ("x", "sub")],
}

_RICH_RE = re.compile(
    r"(?P<adv>(?<![A-Za-z0-9_])E_D\^(?:MEX|EN,AV|EN,UN|EX,AV|EX,UN|UN|AV|EN|EX)(?![A-Za-z0-9_]))"
    r"|(?P<ed_sub>(?<![A-Za-z0-9_])E_[FPDL],(?:stage|tot|sys|chain|i|k)(?![A-Za-z0-9_]))"
    r"|(?P<sgen_sub>(?<![A-Za-z0-9_])S_gen,(?:tot|sys|i|k)(?![A-Za-z0-9_]))"
    r"|(?P<qmin>(?<![A-Za-z0-9_])Q_?[HC][,_]min(?![A-Za-z0-9_]))"
    r"|(?P<dtmin>ΔT_?min(?![A-Za-z0-9_]))"
    r"|(?P<esup>(?<![A-Za-z0-9_])[eE]\^(?:PH|CH|KN|PT|T|M)(?![A-Za-z0-9_]))"
    r"|(?P<star>(?<![A-Za-z0-9_])[Ty]\*(?![A-Za-z0-9_]))"
    r"|(?P<pow10>(?<![A-Za-z0-9_])10\^[+-]?\d+(?![A-Za-z0-9_]))"
    r"|(?P<upow>(?<![A-Za-z0-9_])(?:m|cm|mm|km|s|h|hr|K|mol|kg)\^[+-]?\d+(?![A-Za-z0-9_]))"
    r"|(?P<t0>(?<![A-Za-z0-9_])[TpP]_?0(?![A-Za-z0-9_]))"
    r"|(?P<tst>(?<![A-Za-z0-9_])T[st](?![A-Za-z0-9_]))"
    r"|(?P<subvar>(?<![A-Za-z0-9_])(?:ΔE|ΔG|ΔH|ΔS|ΔT|[ECcBQWTSZNPpbehsηεφ])_"
    r"(?:F|P|D|L|Q|in|out|net|tot|sys|th|PH|CH|T|M|gen|reb|cond|proc|fuel|boiler|need|ret|em|stage|mol|chain|lm|is|ex|max|min|k|i|e|f|s|t|p|v|m|物流)(?![A-Za-z0-9_]))"
    r"|(?P<chem>(?<![A-Za-z0-9_])(?:kgCO2e|tCO2e|CO2e|H2SO4|Ca\(OH\)2|HNO3|CO2|H2O|CH4|NH3|SO2|SO3|NO2|N2O|H2S|NOx|SOx)(?![A-Za-z0-9_]))"
    r"|(?P<usub>[₀₁₂₃₄₅₆₇₈₉ₓ]+)"
    r"|(?P<usup>[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+)"
)


def _parse_rich_tokens(text: str):
    """将热力学符号、化学式、单位指数与 Unicode 上下标解析为 [(片段, None|'sub'|'sup'), ...]。"""
    s = "" if text is None else str(text)
    if not s:
        return []
    tokens = []
    pos = 0
    for m in _RICH_RE.finditer(s):
        if m.start() > pos:
            tokens.append((s[pos:m.start()], None))
        kind = m.lastgroup
        val = m.group(0)
        if kind == "adv":
            sup = val.split("^", 1)[1]
            tokens.extend([("E", None), ("D", "sub"), (sup, "sup")])
        elif kind == "ed_sub":
            tokens.extend([("E", None), (val[2:], "sub")])
        elif kind == "sgen_sub":
            tokens.extend([("S", None), (val[2:], "sub")])
        elif kind == "qmin":
            hc = "H" if "H" in val else "C"
            tokens.extend([("Q", None), (f"{hc},min", "sub")])
        elif kind == "dtmin":
            tokens.extend([("ΔT", None), ("min", "sub")])
        elif kind == "esup":
            base, sup = val.split("^", 1)
            tokens.extend([(base, None), (sup, "sup")])
        elif kind == "star":
            tokens.extend([(val[0], None), ("*", "sup")])
        elif kind == "pow10":
            base, exp = val.split("^", 1)
            tokens.extend([(base, None), (exp, "sup")])
        elif kind == "upow":
            unit, exp = val.split("^", 1)
            tokens.extend([(unit, None), (exp, "sup")])
        elif kind == "t0":
            tokens.extend([(val[0], None), ("0", "sub")])
        elif kind == "tst":
            tokens.extend([("T", None), (val[1], "sub")])
        elif kind == "subvar":
            base, sub = val.split("_", 1)
            tokens.extend([(base, None), (sub, "sub")])
        elif kind == "chem":
            tokens.extend(_CHEM_SPLIT.get(val, [(val, None)]))
        elif kind == "usub":
            tokens.append((val.translate(_UNI_SUB_MAP), "sub"))
        elif kind == "usup":
            tokens.append((val.translate(_UNI_SUP_MAP), "sup"))
        else:
            tokens.append((val, None))
        pos = m.end()
    if pos < len(s):
        tokens.append((s[pos:], None))
    # 合并相邻同类普通片段，减少多余 XML run 数量
    merged = []
    for seg, sc in tokens:
        if not seg:
            continue
        if merged and merged[-1][1] == sc:
            merged[-1] = (merged[-1][0] + seg, sc)
        else:
            merged.append((seg, sc))
    return merged


def _add_rich_runs(p, text, size=None, bold=None, color=None, east=FONT_EAST,
                   latin=FONT_LATIN, italic=None, rich=True):
    """向段落写入带原生上下角标与中英文字体分离的 runs。"""
    s = "" if text is None else str(text)
    if not s:
        return []
    tokens = _parse_rich_tokens(s) if rich else [(s, None)]
    runs = []
    for seg, sc in tokens:
        r = p.add_run(seg)
        _font(r, size=size, bold=bold, color=color, east=east, latin=latin,
              italic=italic, script=sc)
        runs.append(r)
    return runs


def _shade_cell(cell, fill):
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    _insert_ooxml(tcPr, shd, _TCPR_ORDER)


def _shade_par(par, fill):
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    pPr = par._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    _insert_ooxml(pPr, shd, _PPR_ORDER)


def _set_par_borders(par, top=None, bottom=None, left=None, right=None):
    """设置段落边框：每项为 (val, sz_eighths_pt, color, space_pt)。"""
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    pPr = par._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    for side, spec in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        if not spec:
            continue
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), str(spec[0]))
        el.set(qn("w:sz"), str(spec[1]))
        el.set(qn("w:space"), str(spec[3] if len(spec) > 3 else 4))
        el.set(qn("w:color"), str(spec[2]))
        pBdr.append(el)
    _insert_ooxml(pPr, pBdr, _PPR_ORDER)


def _set_cell_borders(cell, top=None, bottom=None, left=None, right=None):
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    tcPr = cell._tc.get_or_add_tcPr()
    tcBdr = OxmlElement("w:tcBorders")
    for side, spec in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        if not spec:
            continue
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), str(spec[0]))
        if spec[0] != "none":
            el.set(qn("w:sz"), str(spec[1]))
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), str(spec[2]))
        tcBdr.append(el)
    _insert_ooxml(tcPr, tcBdr, _TCPR_ORDER)


def _set_table_threeline(tbl, top_sz=12, bottom_sz=12, inside_h_color=BORDER_ROW):
    """设置学术三线表样式：顶/底粗深蓝线，表内无竖线、仅淡灰横向引导线，适当单元格留白。"""
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    tblPr = tbl._tbl.tblPr
    bdr = OxmlElement("w:tblBorders")
    specs = [
        ("top", "single", top_sz, ACCENT),
        ("bottom", "single", bottom_sz, ACCENT),
        ("left", "none", 0, "auto"),
        ("right", "none", 0, "auto"),
        ("insideV", "none", 0, "auto"),
        ("insideH", "single" if inside_h_color else "none", 4, inside_h_color or "auto"),
    ]
    for side, val, sz, col in specs:
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), val)
        if val != "none":
            el.set(qn("w:sz"), str(sz))
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), col)
        bdr.append(el)
    _insert_ooxml(tblPr, bdr, _TBLPR_ORDER)

    # 单元格统一内边距（上下 65 dxa ≈ 3.25 pt，左右 95 dxa ≈ 4.75 pt）
    mar = OxmlElement("w:tblCellMar")
    for side, w in (("top", 65), ("left", 95), ("bottom", 65), ("right", 95)):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), str(w))
        el.set(qn("w:type"), "dxa")
        mar.append(el)
    _insert_ooxml(tblPr, mar, _TBLPR_ORDER)


def _set_row_props(row, is_header=False, cant_split=True):
    from docx.oxml import OxmlElement

    trPr = row._tr.get_or_add_trPr()
    if cant_split:
        _insert_ooxml(trPr, OxmlElement("w:cantSplit"), _TRPR_ORDER)
    if is_header:
        _insert_ooxml(trPr, OxmlElement("w:tblHeader"), _TRPR_ORDER)


def _heading(doc, text, level=1):
    from docx.shared import Pt

    p = doc.add_heading(level=level)
    p.paragraph_format.keep_with_next = True
    if level == 1:
        _add_rich_runs(p, text, size=14, bold=True, color=ACCENT)
        p.paragraph_format.space_before = Pt(14)
        p.paragraph_format.space_after = Pt(6)
        _set_par_borders(p, bottom=("single", 6, BORDER_LIGHT, 4))
    else:
        _add_rich_runs(p, text, size=11.5, bold=True, color=ACCENT_MID)
        p.paragraph_format.space_before = Pt(9)
        p.paragraph_format.space_after = Pt(4)
    return p


def _para(doc, text="", size=10.5, bold=False, color=INK, align=None,
          east=FONT_EAST, latin=FONT_LATIN, space_before=0, space_after=4,
          italic=False, line_spacing=1.3, keep_with_next=False, rich=True):
    from docx.shared import Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    p = doc.add_paragraph()
    if align == "center":
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    elif align == "right":
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    elif align == "justify":
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    if space_before:
        p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = line_spacing
    if keep_with_next:
        p.paragraph_format.keep_with_next = True
    if text:
        _add_rich_runs(p, text, size=size, bold=bold, color=color,
                       east=east, latin=latin, italic=italic, rich=rich)
    return p


def _bullet(doc, text, size=10, color=INK, style="List Bullet", bold_prefix=None,
            prefix_color=None, rich=True):
    from docx.shared import Pt

    p = doc.add_paragraph(style=style)
    p.paragraph_format.space_after = Pt(2.5)
    p.paragraph_format.line_spacing = 1.25
    if bold_prefix:
        _add_rich_runs(p, bold_prefix, size=size, bold=True, color=prefix_color or color, rich=rich)
    _add_rich_runs(p, text, size=size, bold=False, color=color, rich=rich)
    return p


def _callout(doc, title, text, fill=AMBER_WEAK, ink=AMBER_INK, bar=AMBER_BAR):
    from docx.shared import Pt, Cm

    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Cm(0.15)
    p.paragraph_format.right_indent = Cm(0.15)
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.line_spacing = 1.28
    _shade_par(p, fill)
    _set_par_borders(p, left=("single", 24, bar, 8),
                     top=("single", 4, fill, 4), bottom=("single", 4, fill, 4), right=("single", 4, fill, 6))
    _add_rich_runs(p, title + "　", size=9.8, bold=True, color=ink, rich=True)
    _add_rich_runs(p, text, size=9.3, bold=False, color=ink, rich=True)
    return p


def _kpi_cards(doc, items):
    """5 列学术卡片式 KPI 概览条：顶部深蓝粗线、浅冷灰卡片底纹、白色间距分隔。"""
    from docx.shared import Pt, Cm
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ALIGN_VERTICAL
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    n = len(items)
    t = doc.add_table(rows=2, cols=n)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False

    tblPr = t._tbl.tblPr
    bdr = OxmlElement("w:tblBorders")
    for side, val, sz, col in (
        ("top", "single", 14, ACCENT),
        ("bottom", "single", 6, BORDER_LIGHT),
        ("left", "none", 0, "auto"),
        ("right", "none", 0, "auto"),
        ("insideH", "none", 0, "auto"),
        ("insideV", "single", 24, "FFFFFF"),
    ):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), val)
        if val != "none":
            el.set(qn("w:sz"), str(sz))
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), col)
        bdr.append(el)
    _insert_ooxml(tblPr, bdr, _TBLPR_ORDER)

    mar = OxmlElement("w:tblCellMar")
    for side, w in (("top", 75), ("left", 70), ("bottom", 75), ("right", 70)):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), str(w))
        el.set(qn("w:type"), "dxa")
        mar.append(el)
    _insert_ooxml(tblPr, mar, _TBLPR_ORDER)

    col_w = 16.6 / max(1, n)
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), str(int(round(16.6 / 2.54 * 1440))))
    tblW.set(qn("w:type"), "dxa")
    _insert_ooxml(tblPr, tblW, _TBLPR_ORDER)
    tblLayout = OxmlElement("w:tblLayout")
    tblLayout.set(qn("w:type"), "fixed")
    _insert_ooxml(tblPr, tblLayout, _TBLPR_ORDER)
    for r in t.rows:
        _set_row_props(r, is_header=False, cant_split=True)
    for j, (lbl, val) in enumerate(items):
        t.columns[j].width = Cm(col_w)
        c0 = t.rows[0].cells[j]
        c1 = t.rows[1].cells[j]
        c0.width = Cm(col_w)
        c1.width = Cm(col_w)
        c0.vertical_alignment = WD_ALIGN_VERTICAL.BOTTOM
        c1.vertical_alignment = WD_ALIGN_VERTICAL.TOP
        _shade_cell(c0, ACCENT_WEAK)
        _shade_cell(c1, ACCENT_WEAK)
        p0 = c0.paragraphs[0]
        p0.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p0.paragraph_format.space_before = Pt(2)
        p0.paragraph_format.space_after = Pt(1)
        _add_rich_runs(p0, lbl, size=8.8, bold=False, color=MUTED, rich=True)
        p1 = c1.paragraphs[0]
        p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p1.paragraph_format.space_before = Pt(0)
        p1.paragraph_format.space_after = Pt(3)
        _add_rich_runs(p1, val, size=13.5, bold=True, color=ACCENT, rich=False)

    p_gap = doc.add_paragraph()
    p_gap.paragraph_format.space_after = Pt(3)
    return t


def _table(doc, headers, rows, widths=None, font_size=8.8, align_right_from=1,
           bold_last=False, header_fill=ACCENT_WEAK, header_color=ACCENT, zebra=True,
           caption=None, plain_cols=None, center_cols=None):
    from docx.shared import Pt, Cm
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ALIGN_VERTICAL

    if caption:
        _para(doc, caption, size=9.5, bold=True, color=INK, align="center",
              space_before=6, space_after=3, keep_with_next=True, rich=True)

    ncol = len(headers)
    plain_set = set(plain_cols or ())
    center_set = set(center_cols or ())
    t = doc.add_table(rows=1 + len(rows), cols=ncol)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    _set_table_threeline(t)

    def put(cell, text, bold=False, color=INK, align="left", size=font_size, rich=True):
        cell.text = ""
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.line_spacing = 1.15
        if align == "right":
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        elif align == "center":
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _add_rich_runs(p, "" if text is None else str(text), size=size, bold=bold, color=color, rich=rich)

    _set_row_props(t.rows[0], is_header=True, cant_split=True)
    for j, h in enumerate(headers):
        c = t.rows[0].cells[j]
        _shade_cell(c, header_fill)
        _set_cell_borders(c, bottom=("single", 8, ACCENT))
        al = "center" if j in center_set else ("right" if j >= align_right_from else "left")
        put(c, h, bold=True, color=header_color, align=al, rich=True)

    for i, row in enumerate(rows):
        is_last = bold_last and i == len(rows) - 1
        _set_row_props(t.rows[i + 1], is_header=False, cant_split=True)
        for j in range(ncol):
            c = t.rows[i + 1].cells[j]
            val = row[j] if j < len(row) else ""
            al = "center" if j in center_set else ("right" if j >= align_right_from else "left")
            put(c, val, bold=is_last, color=ACCENT if is_last else INK, align=al,
                rich=(j not in plain_set))
            if is_last:
                _shade_cell(c, ACCENT_WEAK)
                _set_cell_borders(c, top=("single", 6, ACCENT_MID))
            elif zebra and i % 2 == 1:
                _shade_cell(c, ZEBRA)

    if widths:
        from docx.oxml.ns import qn
        from docx.oxml import OxmlElement

        tblPr = t._tbl.tblPr
        tblW = OxmlElement("w:tblW")
        tblW.set(qn("w:w"), str(int(round(sum(widths) / 2.54 * 1440))))
        tblW.set(qn("w:type"), "dxa")
        _insert_ooxml(tblPr, tblW, _TBLPR_ORDER)
        tblLayout = OxmlElement("w:tblLayout")
        tblLayout.set(qn("w:type"), "fixed")
        _insert_ooxml(tblPr, tblLayout, _TBLPR_ORDER)
        for j, w in enumerate(widths):
            t.columns[j].width = Cm(w)
            for row in t.rows:
                row.cells[j].width = Cm(w)
    # 表后适度间距
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(3)
    return t


def _figure(doc, png_or_buf, caption, width_cm=15.6):
    from docx.shared import Cm, Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    try:
        doc.add_picture(png_or_buf, width=Cm(width_cm))
    except Exception as e:
        _para(doc, f"（插图失败：{e}）", size=9, color=FAINT)
        return
    p = doc.paragraphs[-1]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.keep_with_next = True
    _para(doc, caption, size=9.2, color=MUTED, align="center", space_after=8, italic=False, rich=True)


def _fmt(v, dec=1, dash="—"):
    if v is None:
        return dash
    try:
        return f"{float(v):,.{dec}f}"
    except Exception:
        return str(v)


def _append_field(p, field_name, size=8.5, color=FAINT):
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    r = p.add_run()
    _font(r, size, False, color)
    f1 = OxmlElement("w:fldChar"); f1.set(qn("w:fldCharType"), "begin")
    it = OxmlElement("w:instrText"); it.set(qn("xml:space"), "preserve"); it.text = f" {field_name} "
    f2 = OxmlElement("w:fldChar"); f2.set(qn("w:fldCharType"), "separate")
    f3 = OxmlElement("w:fldChar"); f3.set(qn("w:fldCharType"), "end")
    r._r.append(f1); r._r.append(it); r._r.append(f2); r._r.append(f3)


def _add_header_footer(doc, filename):
    """首页不显示页眉；正文页显示细线页眉，全部页面底部显示「第 X 页 / 共 Y 页」。"""
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    sec = doc.sections[0]
    # 正文页页眉（第 2 页起）
    hp = sec.header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _set_par_borders(hp, bottom=("single", 4, BORDER_LIGHT, 3))
    _add_rich_runs(hp, "Aspen Plus 有效能（㶲）与能量分析报告　·　", size=8.5, color=FAINT, rich=False)
    _add_rich_runs(hp, str(filename), size=8.5, color=FAINT, rich=False)

    # 页脚（首页 + 正文页统一居中：第 X 页 / 共 Y 页）
    for ftr in (sec.first_page_footer, sec.footer):
        fp = ftr.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_par_borders(fp, top=("single", 4, BORDER_ROW, 3))
        _add_rich_runs(fp, "第 ", size=8.5, color=FAINT, rich=False)
        _append_field(fp, "PAGE", size=8.5, color=FAINT)
        _add_rich_runs(fp, " 页 / 共 ", size=8.5, color=FAINT, rich=False)
        _append_field(fp, "NUMPAGES", size=8.5, color=FAINT)
        _add_rich_runs(fp, " 页", size=8.5, color=FAINT, rich=False)


# --------------------------------------------------------------------------- #
# 主构建
# --------------------------------------------------------------------------- #
def build_docx(job: Path, with_ai: bool = False, url: str = "", key: str = "",
               model: str = "", effort: str = "") -> dict:
    from docx.shared import Cm, Pt
    t0 = time.time()
    data = load_job_data(job)

    ai = None
    if with_ai:
        if not (url and key and model):
            return {"ok": False, "error": "含 AI 分析需要 API URL、API Key 与模型（在报告页 AI 卡片里填/选）"}
        ai = ai_analyze(data, url, key, model, effort)
        if not ai.get("ok"):
            return {"ok": False, "error": "AI 分析失败：" + str(ai.get("error") or "未知")}

    # 先准备图表文件（Sankey 截图 + E_D 图）
    sankey_png = snap_sankey(job)
    ed_chart = _mpl_png_ed_chart(data)
    share_chart = _mpl_png_share(data)

    doc = _docx()
    _add_header_footer(doc, data["filename"])

    # ---------- 报告抬头横幅 ----------
    p_kick = _para(doc, "ASPEN PLUS  ·  EXERGY & ENERGY ANALYSIS REPORT",
                   size=9.0, color=ACCENT_MID, bold=True, align="center",
                   space_before=0, space_after=4, rich=False)
    _set_par_borders(p_kick, top=("single", 18, ACCENT, 6))

    _para(doc, "有效能（㶲）与能量分析报告", size=21, bold=True, color=ACCENT,
          align="center", space_before=2, space_after=4, rich=False)

    p_meta = _para(doc, "", align="center", space_after=2)
    _add_rich_runs(p_meta, "源文件：", size=9.2, color=MUTED, rich=False)
    _add_rich_runs(p_meta, str(data["filename"]), size=9.2, bold=True, color=INK, rich=False)
    _add_rich_runs(p_meta, "　|　任务号：", size=9.2, color=MUTED, rich=False)
    _add_rich_runs(p_meta, str(data["job_id"]), size=9.2, color=INK, rich=False)
    _add_rich_runs(p_meta, f"　|　生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}", size=9.2, color=MUTED, rich=False)

    if with_ai and ai:
        sub_txt = f"报告模式：计算结果、论文级图表与 AI 智能分析（模型：{ai.get('model', '')}" + (
            f"，思考强度：{ai.get('effort')}" if ai.get("effort") else "") + "）"
    else:
        sub_txt = "报告模式：计算结果与论文级图表版（不含 AI 分析）"
    p_sub = _para(doc, sub_txt, size=9.0, color=FAINT, align="center", space_after=10, rich=False)
    _set_par_borders(p_sub, bottom=("single", 6, BORDER_LIGHT, 6))

    # ---------- KPI 卡片条 ----------
    k = data["kpi"]
    _keps = _fnum(k.get("eps"))
    _kpi_cards(doc, [
        ("系统㶲效率 ε", "—" if _keps is None else f"{_keps:.1f}%"),
        ("输入㶲 E_F [kW]", _fmt(_fnum(k.get("E_F")), 1)),
        ("产品㶲 E_P [kW]", _fmt(_fnum(k.get("E_P")), 1)),
        ("总㶲损 E_D [kW]", _fmt(_fnum(k.get("E_D")), 1)),
        ("总㶲损失 E_L [kW]", _fmt(_fnum(k.get("E_L")), 1)),
    ])

    _para(doc, "阅读导引：① 结果摘要 → ② 能量收支（第一定律）→ ③ 夹点与余热回收 → ④ 部件㶲平衡与目的㶲效率 → ⑤ 物流与能流明细 → ⑥ 㶲经济与㶲环境 → ⑦ 论文级热力学与㶲流图表"
               + (" → ⑧ AI 智能分析与改进建议" if (with_ai and ai) else "")
               + "；文末附模型信息与诊断记录。",
          size=8.8, color=MUTED, space_after=5)

    if data["relaxed"]:
        _callout(doc, "放宽口径提示：",
                 "本流程含仍未识别的单元类型（ExerPy 与扩展单元库都未覆盖），按「黑箱部件」纳入㶲平衡："
                 "E_F = 入口物流㶲 + 热入，E_P = 出口物流㶲 + 热出，E_D = E_F − E_P；化学㶲按元素化学㶲严格式 e_tot = (h − T0·s) + ΣN_e·b_e 自算（e_CH = e_tot − e_PH）；"
                 "零流量流股按 0 补齐；逐股热/机械㶲拆分不可用时按物理㶲整体计算。以上近似可能使系统闭合校验出现偏差，"
                 "结果适合流程级筛查与部件排序，正式引用前请复核（详见文末「模型信息与诊断」）。",
                 fill=AMBER_WEAK, ink=AMBER_INK, bar=AMBER_BAR)
    if data.get("extended"):
        ext_note = next((str(n) for n in data["notes"] if "已扩展 ExerPy 未内置单元" in str(n)), "")
        ext_body = ext_note.replace("已扩展 ExerPy 未内置单元（按单元类型建模）：", "")
        _callout(doc, "扩展单元模型：",
                 "ExerPy 未内置的 Aspen 单元已按单元类型建模（非黑箱）：" + ext_body
                 + "逐级塔内㶲损可在报告页「㶲损失与㶲流」章的「塔逐级剖面」中单独计算。",
                 fill=BLUE_WEAK, ink=BLUE_INK, bar=ACCENT_MID)

    sec_no = [0]
    tbl_no = [0]

    _CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
               "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八"]

    def sec(t):
        sec_no[0] += 1
        cn = _CN_NUM[sec_no[0] - 1] if sec_no[0] <= len(_CN_NUM) else str(sec_no[0])
        return _heading(doc, f"{cn}、{t}", 1)

    def sub(t):
        return _heading(doc, t, 2)

    def tcap(t):
        tbl_no[0] += 1
        return f"表 {tbl_no[0]}　{t}"

    # ---------- 结果摘要 ----------
    sec("结果摘要")
    amb = data["ambient"] or {}
    amb_txt = "—"
    if amb.get("T_K"):
        amb_txt = f"{float(amb['T_K']):.2f} K（{float(amb['T_K']) - 273.15:.2f} °C）"
        if amb.get("P_Pa"):
            amb_txt += f" / {float(amb['P_Pa']) / 1e5:.4f} bar"
    b = data["boundary"] or {}
    same = (boundary_equal(b, data["auto_boundary"]))
    b_desc = "按流程拓扑自动识别（无上游设备的物流记 E_F，无下游设备的物流记 E_P）" if same else "已手动调整（与自动识别不同）"
    rows = [
        ["㶲效率 ε = E_P / E_F", ("—" if k["eps"] is None else f"{float(k['eps']):.1f}%")],
        ["输入㶲 E_F", f"{_fmt(k['E_F'], 1)} kW"],
        ["产品㶲 E_P", f"{_fmt(k['E_P'], 1)} kW"],
        ["㶲损 E_D", f"{_fmt(k['E_D'], 1)} kW"],
        ["㶲损失 E_L", f"{_fmt(k['E_L'], 1)} kW"],
        ["参考环境（T0 / p0）", amb_txt],
        ["边界口径", b_desc],
        ["E_F 入口", "、".join((b.get("E_F") or {}).get("inputs") or []) or "—"],
        ["E_P 入口（产品/输出）", "、".join((b.get("E_P") or {}).get("inputs") or []) or "—"],
        ["部件数", str(len(data["components"]))],
    ]
    _met0 = (data.get("energy_analysis") or {}).get("metrics") or {}
    if _met0.get("improvement_potential_kW") is not None:
        rows.insert(5, ["㶲改进潜力 IP = E_D×(1−ε)", f"{_fmt(_fnum(_met0.get('improvement_potential_kW')), 1)} kW"])
    if _met0.get("exergy_destruction_MJ_per_t") is not None:
        rows.insert(6, ["单位产品㶲损", f"{_fmt(_fnum(_met0.get('exergy_destruction_MJ_per_t')), 0)} MJ/t"])
    _table(doc, ["项目", "数值 / 说明"], rows, widths=[4.8, 11.8], font_size=9.5, align_right_from=1,
           caption=tcap("系统有效能（㶲）分析关键指标汇总"))
    _para(doc, "说明：以上 KPI 与部件/物流㶲数据来自本地 ExerPy 解析与 Aspen Plus 输出；需要自填的经济/环境参数按「留空不编默认值」原则处理。",
          size=8.6, color=FAINT, space_after=4)
    _xb = (data.get("energy_analysis") or {}).get("exergy_breakdown") or {}
    if _xb:
        _xf, _xp, _xl = _xb.get("E_F") or {}, _xb.get("E_P") or {}, _xb.get("E_L") or {}
        _para(doc,
              "系统㶲流分类（按㶲的真实流向）：E_F = 物料进料 " + _fmt(_fnum(_xf.get("material_feeds_kW")), 1) +
              " + 热输入 " + _fmt(_fnum(_xf.get("heat_input_kW")), 1) +
              " + 冷量㶲输入 " + _fmt(_fnum(_xf.get("cold_exergy_input_kW")), 1) +
              " + 功/电 " + _fmt(_fnum(_xf.get("work_input_kW")), 1) + " kW；E_P = 物料产品 " +
              _fmt(_fnum(_xp.get("material_products_kW")), 1) + " + 输出功 " + _fmt(_fnum(_xp.get("work_output_kW")), 1) +
              " kW；E_L = 热损失 " + _fmt(_fnum(_xl.get("heat_rejection_kW")), 1) +
              " + 冷量㶲损失 " + _fmt(_fnum(_xl.get("cold_exergy_loss_kW")), 1) +
              (" + 物料损失 " + _fmt(_fnum(_xl.get("material_loss_kW")), 1) if (_fnum(_xl.get("material_loss_kW")) or 0) > 1e-6 else "") +
              " kW。低于环境温度的热㶲为负（㶲流向与热流相反）：冷却热出 E < 0 记为冷量㶲输入（制冷），加热热入 E < 0 记为冷量㶲损失；轴功输出计为产品。",
              size=8.8, color=MUTED, space_after=6)

    # ---------- 能量分析（第一定律） ----------
    en = data.get("energy")
    if isinstance(en, dict) and (en.get("terms") or en.get("hot_utility_total_kW") is not None):
        sec("能量收支（第一定律）")
        terms_e = en.get("terms") or []
        if terms_e:
            rows_e = []
            for t in terms_e:
                _de = str(t.get("direction") or "")
                rows_e.append([
                    str(t.get("connection", "")), str(t.get("block", "")), str(t.get("type", "")),
                    {"in": "热入", "out": "热出", "internal": "内部热回收"}.get(_de, _de),
                    _fmt(_fnum(t.get("duty_kW")), 1), _fmt(_fnum(t.get("temperature_C")), 1),
                    _fmt(_fnum(t.get("exergy_kW")), 2), str(t.get("utility") or "—"),
                ])
            _table(doc, ["连接", "设备", "类型", "方向", "热负荷 [kW]", "温度 [°C]", "热㶲 [kW]", "公用工程"],
                   rows_e, widths=[2.8, 1.8, 2.0, 1.5, 2.1, 1.8, 1.9, 2.7], font_size=8.3,
                   caption=tcap("热负荷与公用工程能流明细"), plain_cols={0, 1, 7}, center_cols={3})
        works_e = en.get("works") or []
        if works_e:
            sub("轴功 / 电功连接")
            rows_w = []
            for w in works_e:
                rows_w.append([str(w.get("connection", "")), str(w.get("block", "")),
                               "功入" if w.get("direction") == "in" else "功出",
                               _fmt(_fnum(w.get("power_kW")), 2)])
            _table(doc, ["连接", "设备", "方向", "功率 [kW]"], rows_w, widths=[4.6, 4.2, 2.4, 5.4],
                   font_size=8.6, caption=tcap("轴功与电功连接明细"), plain_cols={0, 1}, center_cols={2})
        kpi_e = [
            ["加热公用工程合计", f"{_fmt(_fnum(en.get('hot_utility_total_kW')), 1)} kW"],
            ["冷却公用工程合计", f"{_fmt(_fnum(en.get('cold_utility_total_kW')), 1)} kW"],
            ["内部热回收合计（热回收对/能量流）", f"{_fmt(_fnum(en.get('internal_recovery_total_kW')), 1)} kW"],
            ["净供热量 Q_net（热入 − 热出）", f"{_fmt(_fnum(en.get('net_heat_in_kW')), 1)} kW"],
            ["功/电输入合计 W_in", f"{_fmt(_fnum(en.get('work_in_total_kW')), 1)} kW"],
            ["轴功输出合计 W_out", f"{_fmt(_fnum(en.get('work_out_total_kW')), 1)} kW"],
            ["净功输入 W_net（W_in − W_out）", f"{_fmt(_fnum(en.get('net_work_in_kW')), 1)} kW"],
            ["机械/电机损失（轴端 − 物流焓差）", f"{_fmt(_fnum(en.get('mechanical_loss_total_kW')), 1)} kW"],
            ["进出料焓变 ΔH（产品 − 进料）", f"{_fmt(_fnum(en.get('stream_enthalpy_change_kW')), 1)} kW"],
            ["第一定律闭合残差（Q_net + W_net − 机械损失 − ΔH）", f"{_fmt(_fnum(en.get('closure_residual_kW')), 1)} kW（"
             + (f"{100 * (_fnum(en.get('closure_residual_rel')) or 0):.2f}%" if en.get('closure_residual_rel') is not None else "—") + "）"],
            ["系统熵产率 S_gen = E_D / T0", f"{_fmt(_fnum(en.get('entropy_generation_total_kW_K')), 2)} kW/K"],
        ]
        _table(doc, ["项目", "数值"], kpi_e, widths=[6.8, 9.8], font_size=9,
               caption=tcap("系统第一定律能量收支与闭合校核汇总"))
        _para(doc, "说明：热负荷/温度为 Aspen 公用工程与能量流读数（供汽按 TIN、冷却水按 TIN→TOUT 对数平均温度）；"
                   "未指定公用工程的换热器按工艺物流对数平均温位（可逆换热）折算热㶲，温度列由 E/Q 反算以保证与热㶲一致；"
                   "热回收对（一冷一热负荷匹配的 Heater）按内部热回收连接计，不计入外部公用工程。"
                   "闭合按 ΔH = Q_net + W_net 校核，残差 > 1% 时诊断区会给出告警。", size=8.6, color=FAINT)

    # ---------- 夹点分析与能量指标 ----------
    ea = data.get("energy_analysis")
    if isinstance(ea, dict) and isinstance(ea.get("pinch"), dict) and ea["pinch"].get("ok"):
        pin = ea.get("pinch") or {}
        met = ea.get("metrics") or {}
        sec("夹点与余热回收")
        _para(doc, "方法：移位温位法（Linnhoff / Kemp）。热流股温度下调 ΔTmin/2、冷流股上调 ΔTmin/2 至同一移位温位 T*；"
                   "逐个温度区间做热量级联（问题表），得最小公用工程目标 QH_min / QC_min 与夹点；"
                   "复合曲线（HCC/CCC）与总复合曲线（GCC）用于判断热回收潜力与温位匹配；"
                   "ΔTmin 灵敏度给出目标随最小传热温差的变化。", size=9.2, color=MUTED)
        kpi_p = [
            ["最小传热温差 ΔTmin", f"{_fmt(_fnum(pin.get('dtmin')), 1)} K"],
            ["热流股总放热 / 冷流股总吸热", f"{_fmt(_fnum(pin.get('hot_total')), 1)} kW / {_fmt(_fnum(pin.get('cold_total')), 1)} kW"],
            ["最小热公用工程 QH_min", f"{_fmt(_fnum(pin.get('QH_min')), 2)} kW"],
            ["最小冷公用工程 QC_min", f"{_fmt(_fnum(pin.get('QC_min')), 2)} kW"],
            ["最大热回收量 R", f"{_fmt(_fnum(pin.get('heat_recovery')), 2)} kW"
             + (f"（占热流总放热 {100 * float(pin.get('heat_recovery_ratio')):.1f}%）" if pin.get("heat_recovery_ratio") is not None else "")],
            ["夹点温位 T*", ("；".join(f"{_fnum(t):.2f}" for t in (pin.get("pinch_shifted") or [])) + " °C") if pin.get("pinch_shifted") else "—"],
            ["夹点热侧 / 冷侧温度", ("；".join(_fmt(_fnum(t), 2) for t in (pin.get("pinch_hot") or [])) + " / " +
                                     "；".join(_fmt(_fnum(t), 2) for t in (pin.get("pinch_cold") or [])) + " °C")
             if pin.get("pinch_shifted") else "—"],
            ["当前公用工程（热 / 冷）", f"{_fmt(_fnum(met.get('hot_utility_kW')), 1)} kW / {_fmt(_fnum(met.get('cold_utility_kW')), 1)} kW"],
            ["公用工程理论节约上限（热 / 冷）", f"{_fmt(_fnum(met.get('hot_utility_saving_kW')), 1)} kW / {_fmt(_fnum(met.get('cold_utility_saving_kW')), 1)} kW"],
            ["产品产量 / 单位产品热耗", f"{_fmt(_fnum(met.get('product_mass_t_per_h')), 2)} t/h / {_fmt(_fnum(met.get('hot_utility_kWh_per_t')), 1)} kWh/t"],
            ["单位产品冷耗 / 净热", f"{_fmt(_fnum(met.get('cold_utility_kWh_per_t')), 1)} kWh/t / {_fmt(_fnum(met.get('net_heat_kWh_per_t')), 2)} kWh/t"],
            ["比熵产率", f"{_fmt(_fnum(met.get('specific_entropy_generation_kJ_per_t_K')), 0)} kJ/(t·K)"],
        ]
        _table(doc, ["项目", "数值"], kpi_p, widths=[6.8, 9.8], font_size=9,
               caption=tcap("夹点分析目标与单位产品能耗指标"))

        if pin.get("problem_table"):
            sub("问题表（Problem Table，移位温位 T*）")
            rows_pt = []
            for r in pin["problem_table"]:
                rows_pt.append([
                    f"{_fnum(r.get('t_top')):.2f} → {_fnum(r.get('t_bot')):.2f}",
                    _fmt(_fnum(r.get("hot_kW")), 2), _fmt(_fnum(r.get("cold_kW")), 2), _fmt(_fnum(r.get("net_kW")), 2),
                    _fmt(_fnum(r.get("cascade_in_kW")), 2), _fmt(_fnum(r.get("cascade_out_kW")), 2),
                ])
            _table(doc, ["区间 T* [°C]", "热流放热 [kW]", "冷流吸热 [kW]", "净热 [kW]", "级联流入 [kW]", "级联流出 [kW]"],
                   rows_pt, widths=[3.4, 2.6, 2.6, 2.5, 2.75, 2.75], font_size=8.5,
                   caption=tcap("移位温位区间热量级联问题表"))
            _para(doc, "注：级联热流为 0 的边界即夹点；等温流股（再沸/冷凝/相变）的潜热记在温位点上，边界级联明细见报告页夹点章「边界级联」与原始数据表「夹点边界级联」。",
                  size=8.5, color=FAINT)

        pst = ea.get("pinch_streams") or []
        if pst:
            sub("工艺热/冷流股")
            rows_ps = []
            for x in pst:
                rows_ps.append([
                    str(x.get("name", "")), str(x.get("block") or x.get("unit") or ""),
                    ("热流" if x.get("kind") == "hot" else "冷流") + ("（等温）" if x.get("iso") else ""),
                    _fmt(_fnum(x.get("Ts")), 2), _fmt(_fnum(x.get("Tt")), 2), _fmt(_fnum(x.get("Q_kW")), 2),
                    _fmt(_fnum(x.get("CP_kW_K")), 3) if x.get("CP_kW_K") else "—",
                    "换热器物流" if x.get("source") == "exchanger" else "热负荷项",
                    str(x.get("utility") or x.get("mode") or ""),
                ])
            _table(doc, ["名称", "设备", "类型", "Ts [°C]", "Tt [°C]", "Q [kW]", "CP [kW/K]", "来源", "公用工程/模式"],
                   rows_ps, widths=[2.3, 1.6, 1.9, 1.4, 1.4, 1.7, 1.6, 2.0, 2.7], font_size=8.2,
                   caption=tcap("夹点分析工艺热/冷流股清单"), plain_cols={0, 1, 8}, center_cols={2})

        us = ea.get("utility_summary") or []
        if us:
            sub("公用工程分项")
            rows_us = [[str(u.get("utility")), "热入" if u.get("direction") == "in" else "热出",
                        _fmt(_fnum(u.get("duty_kW")), 2), _fmt(_fnum(u.get("exergy_kW")), 2),
                        "、".join(str(b) for b in (u.get("blocks") or [])),
                        " / ".join(f"{_fnum(t):.1f}" for t in (u.get("temps") or []))]
                       for u in us]
            _table(doc, ["公用工程", "方向", "热负荷 [kW]", "热㶲 [kW]", "涉及设备", "温位 [°C]"], rows_us,
                   widths=[2.4, 1.3, 2.5, 2.3, 4.8, 3.3], font_size=8.5,
                   caption=tcap("公用工程分项热负荷与热㶲汇总"), plain_cols={0, 4}, center_cols={1})
        dg = ea.get("diagnosis") or {}
        dg_items = dg.get("items") or []
        if dg_items:
            sub("自动诊断与优化建议")
            _para(doc, "以下条目由工具按固定规则从本次计算数值自动生成（无需 AI）：", size=8.6, color=FAINT, space_after=3)
            for it in dg_items:
                lv_raw = it.get("level")
                lv = {"ok": "通过", "info": "说明", "action": "建议", "warn": "告警"}.get(lv_raw, "说明")
                lv_col = {"ok": "1E8449", "info": ACCENT_MID, "action": ACCENT, "warn": AMBER_INK}.get(lv_raw, MUTED)
                _bullet(doc, f"{it.get('title', '')}：{it.get('detail', '')}", size=9.2,
                        bold_prefix=f"【{lv}】", prefix_color=lv_col)
        chk = pin.get("checks") or {}
        _para(doc, f"自检：全局能量平衡残差 {_fmt(_fnum(chk.get('global_balance_residual_kW')), 4)} kW；"
                   f"复合曲线间距残差 {_fmt(_fnum(chk.get('composite_gap_residual_kW')), 5)} kW；"
                   f"级联非负 {'通过' if chk.get('cascade_nonnegative') else '未通过'}；夹点数 {chk.get('n_pinch_points', '—')}。",
              size=8.5, color=FAINT)

    # ---------- 部件㶲平衡表 ----------
    sec("部件㶲平衡表")
    rows3 = []
    for r in data["components"]:
        rows3.append([
            str(r.get("Component", "")),
            _fmt(_fnum(r.get("E_F [kW]")), 1), _fmt(_fnum(r.get("E_P [kW]")), 1),
            _fmt(_fnum(r.get("E_D [kW]")), 2), _fmt(_fnum(r.get("E_L [kW]")), 2),
            _fmt(_fnum(r.get("IP [kW]")), 2),
            _fmt(_fnum(r.get("epsilon [%]")), 2), _fmt(_fnum(r.get("y [%]")), 2),
            _fmt(_fnum(r.get("y* [%]")), 2),
        ])
    if data["tot"]:
        r = data["tot"]
        rows3.append([
            "TOT", _fmt(_fnum(r.get("E_F [kW]")), 1), _fmt(_fnum(r.get("E_P [kW]")), 1),
            _fmt(_fnum(r.get("E_D [kW]")), 2), _fmt(_fnum(r.get("E_L [kW]")), 2),
            _fmt(_fnum(r.get("IP [kW]")), 2),
            _fmt(_fnum(r.get("epsilon [%]")), 2), _fmt(_fnum(r.get("y [%]")), 2),
            _fmt(_fnum(r.get("y* [%]")), 2),
        ])
    if rows3:
        _table(doc, ["部件", "E_F [kW]", "E_P [kW]", "E_D [kW]", "E_L [kW]", "IP [kW]", "ε [%]", "y [%]", "y* [%]"],
               rows3, widths=[2.2, 1.9, 1.9, 1.9, 1.6, 1.7, 1.8, 1.8, 1.8], font_size=8.3,
               bold_last=bool(data["tot"]), caption=tcap("各部件有效能（㶲）平衡与效率指标"), plain_cols={0})
        _para(doc, "注：E_D 为负的部件属闭合偏差项，不是真实㶲收益；IP = E_D×(1−ε) 为㶲改进潜力（粗略上界），仅对正㶲损部件有意义；y = E_D/E_F,tot 为相对系统总输入㶲的损占比，y* = E_D/E_D,tot 为相对总㶲损的占比；TOT 行为系统汇总行。",
              size=8.5, color=FAINT)
    else:
        _para(doc, "（无 components.csv 数据）", size=9, color=FAINT)

    # ---------- 目的㶲效率（收益㶲 / 代价㶲） ----------
    _pe = (data.get("energy_analysis") or {}).get("purpose_efficiency") or []
    if _pe:
        sec("目的㶲效率（收益㶲 / 代价㶲，与文献参考区间对照）")
        _rows_pe = []
        for p_ in _pe:
            _nr = bool(p_.get("no_range"))
            _lo, _hi = p_.get("ref_low_pct"), p_.get("ref_high_pct")
            _rng = "—" if (_nr or _lo is None or _hi is None) else f"{_lo:g}–{_hi:g}"
            _in = "—" if _nr else ("是" if p_.get("in_range") is True else ("否" if p_.get("in_range") is False else "—"))
            _rows_pe.append([
                str(p_.get("component", "")), str(p_.get("type", "")),
                _fmt(_fnum(p_.get("eta_pct")), 1),
                _fmt(_fnum(p_.get("benefit_kW")), 1), _fmt(_fnum(p_.get("cost_kW")), 1),
                str(p_.get("basis", ""))[:44], _rng, _in,
            ])
        _table(doc, ["部件", "类型", "目的㶲效率 [%]", "收益㶲 [kW]", "代价㶲 [kW]", "计算口径", "参考区间 [%]", "在区间内"],
               _rows_pe, widths=[1.6, 2.1, 1.8, 1.5, 1.5, 5.1, 1.7, 1.3], font_size=8.0,
               caption=tcap("各部件目的㶲效率与文献参考区间对照"), plain_cols={0, 1}, center_cols={6, 7})
        _para(doc, "注：KPI 的 ε = E_P/E_F 是「总㶲效率（保留率）」，含过路化学㶲；本表为收益㶲/代价㶲口径，可与文献参考区间对照。"
                   "未指定公用工程的单股换热器按可逆换热建模（≈100%）；冷却水排热属耗散部件、不套用区间。", size=8.5, color=FAINT)

    # ---------- 物流㶲表 ----------
    if data["materials"]:
        sec("物流㶲表")
        rows4 = []
        for r in data["materials"]:
            rows4.append([
                str(r.get("Connection", "")),
                _fmt(_fnum(r.get("m [kg/s]")), 3), _fmt(_fnum(r.get("T [°C]")), 1),
                _fmt(_fnum(r.get("p [bar]")), 3), _fmt(_fnum(r.get("h [kJ/kg]")), 1),
                _fmt(_fnum(r.get("s [J/kgK]")), 1), _fmt(_fnum(r.get("E [kW]")), 1),
                _fmt(_fnum(r.get("e^PH [kJ/kg]")), 2), _fmt(_fnum(r.get("e^CH [kJ/kg]")), 1),
            ])
        _table(doc, ["物流", "m [kg/s]", "T [°C]", "p [bar]", "h [kJ/kg]", "s [J/(kg·K)]", "E [kW]", "e^PH [kJ/kg]", "e^CH [kJ/kg]"],
               rows4, widths=[2.2, 1.7, 1.5, 1.5, 1.9, 2.0, 1.9, 1.95, 1.95], font_size=8.3,
               caption=tcap("工艺物流热力学状态与物理/化学㶲明细"), plain_cols={0})

    # ---------- 能流表 ----------
    if data["non_material"]:
        sec("能流表")
        rows5 = []
        for r in data["non_material"]:
            rows5.append([str(r.get("Connection", "")), str(r.get("Kind", "")),
                          _fmt(_fnum(r.get("Energy Flow [kW]")), 1),
                          _fmt(_fnum(r.get("Exergy Flow [kW]")), 1)])
        _table(doc, ["能流", "类型", "能量流 [kW]", "㶲流 [kW]"], rows5,
               widths=[5.2, 2.4, 4.5, 4.5], font_size=9,
               caption=tcap("非物料能流（热流与功流）明细"), plain_cols={0}, center_cols={1})

    # ---------- 㶲经济 / 环境 ----------
    _econ_rows = _read_csv(job / "execo_components.csv")
    env_rows = _read_csv(job / "env_components.csv")
    if _econ_rows or env_rows:
        sec("㶲经济 / 㶲环境结果（已填参数）")
        if _econ_rows:
            sub("SPECO 㶲经济学（货币成本，单位见列名）")
            keep_e = [c for c in _econ_rows[0].keys()
                      if c == "Component" or c.startswith(("C_F [", "C_P [", "C_D [", "Z [", "C_D+Z [",
                                                           "f [%]", "r [%]", "c_F [", "c_P ["))]
            if len(keep_e) > 1:
                rows6e = [[str(r.get(c, ""))[:36] for c in keep_e] for r in _econ_rows]
                _table(doc, keep_e, rows6e, widths=[2.6] + [14.0 / max(1, len(keep_e) - 1)] * (len(keep_e) - 1),
                       font_size=8.2, align_right_from=1, caption=tcap("SPECO 部件㶲经济学分析结果"), plain_cols={0})
            else:
                _para(doc, "（execo_components.csv 列名未识别）", size=9, color=FAINT)
        if env_rows:
            sub("㶲环境学（CO2e 分摊）")
            keep = [c for c in env_rows[0].keys() if c in ("Component", "C_F [kgCO2e/h]", "C_P [kgCO2e/h]",
                                                             "C_D [kgCO2e/h]", "Z [kgCO2e/h]", "C_D+Z [kgCO2e/h]", "f [%]", "r [%]")]
            if len(keep) > 1:
                rows6 = [[str(r.get(c, ""))[:40] for c in keep] for r in env_rows]
                _table(doc, keep, rows6, widths=[2.6] + [14.0 / max(1, len(keep) - 1)] * (len(keep) - 1),
                       font_size=8.5, align_right_from=1, caption=tcap("部件㶲环境学（CO2e）分摊结果"), plain_cols={0})
    else:
        sec("㶲经济 / 㶲环境")
        _para(doc, "未填经济/环境参数（电价、物料价、部件投资 Z、CO2e 因子——按「留空不编默认值」原则），本次未计算㶲经济学与㶲环境学；"
                   "可在报告页尾填写参数后重算，再导出 Word。", size=9.5, color=MUTED)

    # ---------- 图表 ----------
    sec("图表（热力学图与㶲流图）")
    fig_no = [0]

    def _add_pic(src, cap, width_cm=15.4, check_tall=False):
        try:
            if check_tall:
                try:
                    from PIL import Image as _PILImage
                    with _PILImage.open(src) as _im:
                        _iw, _ih = _im.size
                    _ar = float(_ih) / max(1.0, float(_iw))
                except Exception:
                    _ar = 0.0
                if _ar > 1.15:
                    doc.add_picture(str(src), height=Cm(20.5))
                else:
                    doc.add_picture(str(src), width=Cm(width_cm))
            else:
                doc.add_picture(src, width=Cm(width_cm))
        except Exception as e:
            _para(doc, f"（插图失败：{e}）", size=9, color=FAINT)
            return
        p_img = doc.paragraphs[-1]
        p_img.alignment = 1
        p_img.paragraph_format.space_before = Pt(6)
        p_img.paragraph_format.space_after = Pt(2)
        p_img.paragraph_format.keep_with_next = True
        fig_no[0] += 1
        _para(doc, f"图 {fig_no[0]}　{cap}", size=9.2, color=MUTED, align="center",
              space_before=0, space_after=8, italic=False, rich=True)

    wf = job / "waterfall.png"
    if wf.is_file():
        _add_pic(wf, "㶲瀑布图（输入㶲 E_F → 各部件㶲损 E_D → 产品㶲 E_P）", width_cm=15.6, check_tall=True)
    else:
        _para(doc, "（本次未生成 waterfall.png，瀑布图缺失）", size=9, color=FAINT)

    if sankey_png and Path(sankey_png).is_file():
        _add_pic(str(sankey_png), "㶲流图（Grassmann 图，由 sankey.html 截图；交互版见报告页 report.html）", width_cm=15.6)
    else:
        _para(doc, "（Sankey 图为交互式 HTML（sankey.html），本机未找到 Edge/Chrome 可截图，故此处未嵌入图片；请在报告页查看。）",
              size=9, color=FAINT)

    if ed_chart is not None:
        _add_pic(ed_chart, "各部件㶲损 E_D 排序图（深蓝为正㶲损，琥珀色为负值/闭合偏差项）", width_cm=15.4)
    else:
        _para(doc, "（部件 E_D 排序图生成失败）", size=9, color=FAINT)
    if share_chart is not None:
        _add_pic(share_chart, "各部件㶲损 E_D 占比（仅统计正㶲损部件）", width_cm=15.0)
    for _fn, _cap in (("composite.png", "热/冷复合曲线（HCC / CCC）· 曲线间距 = 级联热流，重叠段 = 最大热回收 R"),
                      ("gcc.png", "总复合曲线（GCC）· 顶端 QH_min → 底端 QC_min"),
                      ("dtmin_sweep.png", "ΔTmin 灵敏度分析：最小热/冷公用工程目标与最大热回收量 R"),
                      ("th.png", "温焓图（T–h）· 物流状态点与单进单出单元过程线"),
                      ("ts.png", "温熵图（T–s）· 物流状态点与过程线"),
                      ("ph.png", "压焓图（p–h）· 物流状态点与过程线"),
                      ("hs.png", "焓熵图（h–s，Mollier）· 物流状态点与过程线"),
                      ("tp.png", "温压图（T–p）· 物流状态点与过程线"),
                      ("pv.png", "压容图（p–v）· 物流状态点与过程线"),
                      ("tq.png", "公用工程温位–热负荷图（T–Q）"),
                      ("quality.png", "能质系数（能量品质）–温度图 φ–T（φ = 1 − T0/T）"),
                      ("utility_exergy.png", "公用工程/热负荷项：热量 Q 与热㶲 E 对比（φ = E/Q）")):
        _fp = job / _fn
        if _fp.is_file() and _fp.stat().st_size > 1000:
            _add_pic(str(_fp), _cap, width_cm=15.4)

    # 先进㶲自动理想化结果（若已算）
    adv_auto = _json(job / "advance_exergy_auto.json")
    if isinstance(adv_auto, dict) and adv_auto.get("rows"):
        sub("先进㶲分解（自动理想化重算）")
        ar = []
        for r in adv_auto.get("rows") or []:
            ar.append([
                str(r.get("component", "")),
                _fmt(_fnum(r.get("E_D")), 1), _fmt(_fnum(r.get("E_D_UN")), 1),
                _fmt(_fnum(r.get("E_D_AV")), 1), _fmt(_fnum(r.get("E_D_EN")), 1),
                _fmt(_fnum(r.get("E_D_EX")), 1), _fmt(_fnum(r.get("E_D_MEX")), 1),
                "自动" if r.get("auto") else "实际值",
            ])
        _table(doc, ["部件", "E_D", "E_D^UN", "E_D^AV", "E_D^EN", "E_D^EX", "E_D^MEX", "来源"], ar,
               widths=[2.4, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.2], font_size=8.5,
               caption=tcap("先进㶲分析分解结果 [kW]"), plain_cols={0}, center_cols={7})
        _para(doc, "单位：kW。E_D^AV = E_D − E_D^UN；E_D^EX = E_D − E_D^EN；E_D^MEX 为混合外生项。",
              size=8.6, color=FAINT)

    # ---------- AI 分析 ----------
    if with_ai and ai:
        an = ai.get("analysis") or {}
        sec("AI 智能分析与改进建议")
        _para(doc, f"以下内容由大模型（{ai.get('model', '')}"
                   + (f"，思考强度 {ai.get('effort')}" if ai.get("effort") else "")
                   + f"，生成于 {ai.get('generated', '')}）基于本报告数值生成，属分析建议，关键结论请读者结合工艺条件复核。",
              size=8.6, color=FAINT, space_after=6, rich=False)

        summary = an.get("summary")
        if summary:
            sub("总体评价")
            for para_txt in str(summary).split("\n"):
                if para_txt.strip():
                    _para(doc, para_txt.strip(), size=10.5, align="justify", space_after=4.5)

        kf = an.get("key_findings") or []
        if kf:
            sub("关键发现")
            for it in kf:
                _bullet(doc, str(it), size=10)

        ca = an.get("component_analysis") or []
        if ca:
            sub("部件解读")
            comp_ed = {str(r.get("Component", "")).strip(): _fnum(r.get("E_D [kW]")) for r in data["components"]}
            rows2 = []
            for it in ca:
                if not isinstance(it, dict):
                    continue
                nm = str(it.get("component") or "").strip()
                ed = comp_ed.get(nm)
                share = (ed / data["pos_ed_sum"] * 100.0) if (ed is not None and data["pos_ed_sum"]) else None
                rows2.append([nm or "—", _fmt(ed, 1), ("—" if share is None else f"{share:.1f}"),
                              str(it.get("comment") or "")])
            if rows2:
                _table(doc, ["部件", "E_D [kW]", "占正㶲损 [%]", "AI 解读"], rows2,
                       widths=[2.6, 2.1, 2.3, 9.6], font_size=8.8, align_right_from=1,
                       caption=tcap("主要部件㶲损 AI 逐项解读"), plain_cols={0})

        lim = an.get("limitations") or []
        if lim:
            sub("局限与说明")
            for it in lim:
                _bullet(doc, str(it), size=10)

        imp = an.get("improvements") or []
        if imp:
            sub("后续改进建议")
            _para(doc, "（按优先级排序，作为本报告的收尾行动清单）", size=8.6, color=FAINT, space_after=3)
            for idx, it in enumerate(imp, 1):
                if isinstance(it, dict):
                    pri = str(it.get("priority") or "—").strip()
                    ttl = str(it.get("title") or "").strip()
                    det = str(it.get("detail") or "").strip()
                    eff = str(it.get("expected_effect") or "").strip()
                    pri_col = RED_INK if "高" in pri else (AMBER_INK if "中" in pri else ACCENT_MID)
                    _bullet(doc, ttl, size=10, style="List Number",
                            bold_prefix=f"【优先级：{pri}】", prefix_color=pri_col)
                    if det:
                        pp = doc.add_paragraph()
                        pp.paragraph_format.left_indent = Pt(18)
                        pp.paragraph_format.space_after = Pt(1.5)
                        pp.paragraph_format.line_spacing = 1.25
                        _add_rich_runs(pp, "具体做法：", size=9.5, bold=True, color=ACCENT_MID, rich=False)
                        _add_rich_runs(pp, det, size=9.5, bold=False, color=INK, rich=True)
                    if eff:
                        pp = doc.add_paragraph()
                        pp.paragraph_format.left_indent = Pt(18)
                        pp.paragraph_format.space_after = Pt(5)
                        pp.paragraph_format.line_spacing = 1.25
                        _add_rich_runs(pp, "预期效果：", size=9.5, bold=True, color=ACCENT_MID, rich=False)
                        _add_rich_runs(pp, eff, size=9.5, bold=False, color=INK, rich=True)
                else:
                    _bullet(doc, str(it), size=10, style="List Number")

    # ---------- 模型信息与诊断 ----------
    sec("模型信息与诊断")
    rows7 = [
        ["源文件", data["filename"]],
        ["任务号", data["job_id"]],
        ["上传时间", data["uploaded"]],
        ["文件大小", _human_size(data["size"])],
        ["参考环境", amb_txt],
        ["报告生成时间", time.strftime("%Y-%m-%d %H:%M:%S")],
        ["AI 分析", ("已生成（模型 " + str(ai.get("model", "")) + "）") if (with_ai and ai) else "未包含（仅图表版）"],
    ]
    _table(doc, ["项目", "内容"], rows7, widths=[4.2, 12.4], font_size=9,
           caption=tcap("模型源文件与报告生成元数据"), plain_cols={1})

    notes = data["notes"]
    if notes:
        sub(f"诊断与告警（共 {len(notes)} 条，列前 30 条）")
        for n in notes[:30]:
            _bullet(doc, n[:400], size=8.8, color=MUTED)
        if len(notes) > 30:
            _para(doc, f"…… 其余 {len(notes) - 30} 条见 exerpy.log / notes.json。", size=8.6, color=FAINT, rich=False)
    else:
        _para(doc, "无告警。", size=9.2, color=MUTED)

    p_end = _para(doc, "本报告由「Aspen 有效能（㶲）分析工具」自动生成。含 AI 分析时，AI 章节由大模型基于本报告数值撰写，仅作分析建议；"
                       "关键结论与数值请结合工艺条件复核。", size=8.5, color=FAINT, space_before=8, space_after=0, italic=False, rich=False)
    _set_par_borders(p_end, top=("single", 4, BORDER_ROW, 6))

    filename = "report_ai.docx" if with_ai else "report_charts.docx"
    out = job / filename
    tmp = job / (filename + ".tmp")
    doc.save(str(tmp))
    os.replace(tmp, out)
    return {"ok": True, "filename": filename, "with_ai": bool(with_ai),
            "ai_model": (ai.get("model") if with_ai and ai else None),
            "ai_effort": (ai.get("effort") if with_ai and ai else None),
            "sankey_png": bool(sankey_png), "ed_chart": bool(ed_chart is not None),
            "bytes": out.stat().st_size, "elapsed_s": round(time.time() - t0, 1)}


def boundary_equal(a, b) -> bool:
    try:
        return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    except Exception:
        return False


def _human_size(n) -> str:
    try:
        n = float(n)
    except Exception:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"
