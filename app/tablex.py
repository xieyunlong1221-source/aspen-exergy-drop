r"""导出分析用到的原始表格（Excel 工作簿：原始数据表.xlsx，共 23 个工作表）。

工作表：
  1  说明与KPI        源文件/任务号、参考环境、拆分标志、化学㶲库、KPI、边界定义、表清单
  1b 图表总览         嵌入全部图（T–h/T–s/p–h/h–s/T–p/p–v/T–Q/φ–T/Q–E/复合曲线/GCC/ΔTmin 灵敏度/瀑布图/Sankey）
  1c 图数据·状态点与过程线  各物流状态点（T/p/h/s/v/x/相态/m/n/M/e_PH/e_CH/e_tot/E）与单进单出单元过程线
  1d 图数据·公用工程图      T–Q / Q–E 热负荷项（Q、温位、热㶲、φ）与 φ–T 曲线 201 采样点、同温位标注点
  1e 图数据·夹点曲线        热/冷复合曲线与总复合曲线 GCC 的逐点 (x, y)
  1f 图数据·瀑布图          瀑布图逐条 E_F/E_D/E_L/E_P 与累计剩余 %
  1g 图数据·Sankey          Sankey（Grassmann）㶲流边：源/目标、E [kW]、m/T/p、边界角色
  2  部件㶲平衡表      components.csv 全精度（TOT 行高亮）
  3  物流㶲表          material_connections.csv
  4  能流表            non_material_connections.csv
  5  原始物流明细      parsed.json connections（T/p/m/n/v/汽化率/h/s/e_PH/e_T/e_M/e_CH/E…/摩尔分率）
  6  原始部件清单      parsed.json components（单元类型、扩展单元模型说明、Q/P/η）
  7  诊断与告警        notes.json 原文
"""
from __future__ import annotations

import csv
import json
import os
import time
from pathlib import Path


def _rcsv(p: Path):
    if not p.is_file():
        return [], []
    try:
        with open(p, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        return (list(rows[0].keys()) if rows else []), rows
    except Exception:
        return [], []


def _fnum(v):
    if v is None:
        return None
    s = str(v).strip()
    if s == "":
        return None
    try:
        return float(s)
    except Exception:
        return v

def _temp_to_c(v, u):
    if v is None:
        return None
    uu = str(u or "").strip().lower()
    try:
        v = float(v)
    except Exception:
        return None
    if uu in ("f", "degf"):
        return (v - 32.0) * 5.0 / 9.0
    if uu in ("k", "degk"):
        return v - 273.15
    if uu in ("r", "degr", "rankine"):
        return (v - 491.67) * 5.0 / 9.0
    return v


def _press_to_bar(v, u):
    if v is None:
        return None
    uu = str(u or "").strip().lower()
    try:
        v = float(v)
    except Exception:
        return None
    if uu == "psig":
        return (v + 14.6959) * 0.0689476
    f = {"bar": 1.0, "kpa": 0.01, "mpa": 10.0, "pa": 1e-5, "atm": 1.01325,
         "psia": 0.0689476, "psi": 0.0689476, "mmhg": 0.00133322}
    return v * f.get(uu, 1.0)


def _flow_to_kmolh(v, u):
    if v is None:
        return None
    uu = str(u or "").strip().lower().replace(" ", "")
    try:
        v = float(v)
    except Exception:
        return None
    f = {"kmol/hr": 1.0, "kmol/h": 1.0, "kgmol/hr": 1.0, "mol/hr": 1e-3, "mol/h": 1e-3,
         "kmol/s": 3600.0, "kmol/sec": 3600.0, "lbmol/hr": 0.45359237, "lbmol/h": 0.45359237,
         "lbmol/s": 1632.93, "lbmol/sec": 1632.93}
    return v * f.get(uu, 1.0)


def _power_to_kw(v, u):
    if v is None:
        return None
    uu = str(u or "").strip().lower().replace(" ", "")
    try:
        v = float(v)
    except Exception:
        return None
    f = {"kw": 1.0, "w": 1e-3, "j/s": 1e-3, "mw": 1e3,
         "btu/hr": 0.293071e-3, "btu/h": 0.293071e-3,
         "mmbtu/hr": 293.071, "mmbtu/h": 293.071,
         "cal/sec": 0.004184, "cal/s": 0.004184,
         "kcal/s": 4.184, "kcal/sec": 4.184,
         "kcal/hr": 1.163e-3, "kcal/h": 1.163e-3,
         "kj/hr": 1.0 / 3600.0, "kj/h": 1.0 / 3600.0,
         "mj/hr": 1000.0 / 3600.0, "mj/h": 1000.0 / 3600.0,
         "gj/hr": 1e6 / 3600.0, "gj/h": 1e6 / 3600.0}
    return v * f.get(uu, 1.0)



def build_tables_xlsx(job: Path) -> dict:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from openpyxl import load_workbook

    job = Path(job)
    out = job / "原始数据表.xlsx"
    meta = json.loads((job / "meta.json").read_text(encoding="utf-8")) if (job / "meta.json").is_file() else {}
    parsed = json.loads((job / "parsed.json").read_text(encoding="utf-8")) if (job / "parsed.json").is_file() else {}
    notes = json.loads((job / "notes.json").read_text(encoding="utf-8")) if (job / "notes.json").is_file() else []
    boundary = json.loads((job / "boundary.json").read_text(encoding="utf-8")) if (job / "boundary.json").is_file() else {}

    HDR_FILL = PatternFill("solid", fgColor="1B365D")
    HDR_FONT = Font(name="宋体", size=10, bold=True, color="FFFFFF")
    BODY_FONT = Font(name="宋体", size=10, color="1A202C")
    NUM_FONT = Font(name="Times New Roman", size=10, color="1A202C")
    TOT_FONT_TEXT = Font(name="宋体", size=10, bold=True, color="1B365D")
    TOT_FONT_NUM = Font(name="Times New Roman", size=10, bold=True, color="1B365D")
    TITLE_FONT = Font(name="宋体", size=14, bold=True, color="1B365D")
    SUB_FONT = Font(name="宋体", size=10, color="4A5568")
    BOLD_FONT = Font(name="宋体", size=11, bold=True, color="1B365D")
    THIN = Side(style="thin", color="CBD5E1")
    BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
    ALT_FILL = PatternFill("solid", fgColor="F8FAFC")
    TOT_FILL = PatternFill("solid", fgColor="EDF2F7")

    wb = Workbook()

    def _is_ascii_val(v):
        if isinstance(v, (int, float)):
            return True
        if isinstance(v, str) and v and all(ord(ch) < 128 for ch in v):
            return True
        return False

    def style_header(ws, row, ncol):
        ws.row_dimensions[row].height = 24
        for c in range(1, ncol + 1):
            cell = ws.cell(row=row, column=c)
            cell.fill = HDR_FILL
            cell.font = HDR_FONT
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = BORDER

    def write_table(ws, start_row, headers, rows, numfmt=None, widths=None, hdr=True, tot_marker=None):
        numfmt = numfmt or {}
        r0 = start_row
        if hdr:
            for j, h in enumerate(headers, 1):
                ws.cell(row=r0, column=j, value=h)
            style_header(ws, r0, len(headers))
            r0 += 1
        for i, row in enumerate(rows):
            for j, v in enumerate(row, 1):
                cell = ws.cell(row=r0 + i, column=j, value=v)
                cell.font = NUM_FONT if _is_ascii_val(v) else BODY_FONT
                cell.border = BORDER
                if j in numfmt and isinstance(v, (int, float)):
                    cell.number_format = numfmt[j]
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left" if j == 1 else "right", vertical="center")
                if i % 2 == 1:
                    cell.fill = ALT_FILL
            if tot_marker and row and str(row[0]).strip().upper() == tot_marker:
                for j in range(1, len(headers) + 1):
                    c_tot = ws.cell(row=r0 + i, column=j)
                    c_tot.fill = TOT_FILL
                    c_tot.font = TOT_FONT_NUM if _is_ascii_val(c_tot.value) else TOT_FONT_TEXT
        if widths:
            for j, w in enumerate(widths, 1):
                ws.column_dimensions[get_column_letter(j)].width = w
        if hdr:
            ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
        return r0 + len(rows) + 1

    # 1) 说明与KPI
    ws = wb.active
    ws.title = "说明与KPI"
    ws["A1"] = "Aspen Plus 有效能（㶲）分析 · 原始数据表"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = f"源文件：{meta.get('filename', '')}　·　任务号：{meta.get('job', job.name)}　·　生成：{time.strftime('%Y-%m-%d %H:%M:%S')}"
    ws["A2"].font = SUB_FONT

    amb = parsed.get("ambient_conditions") or {}
    st = parsed.get("settings") or {}
    info_rows = [
        ["源文件", meta.get("filename", "")], ["任务号", meta.get("job", job.name)],
        ["上传时间", meta.get("uploaded", "")], ["文件大小 (bytes)", meta.get("size_bytes")],
        ["参考环境 T0 (K)", amb.get("Tamb")], ["参考环境 p0 (Pa)", amb.get("pamb")],
        ["物理㶲拆分 split_physical_exergy", st.get("split_physical_exergy")],
        ["化学㶲库 chemExLib", st.get("chemExLib")],
    ]
    write_table(ws, 4, ["项目", "值"], info_rows, widths=[34, 60])

    _, comps = _rcsv(job / "components.csv")
    tot = next((r for r in comps if str(r.get("Component", "")).strip().upper() == "TOT"), None)
    kpi = []
    if tot:
        kpi = [
            ["㶲效率 ε [%]", _fnum(tot.get("epsilon [%]"))],
            ["输入㶲 E_F [kW]", _fnum(tot.get("E_F [kW]"))],
            ["产品㶲 E_P [kW]", _fnum(tot.get("E_P [kW]"))],
            ["㶲损 E_D [kW]", _fnum(tot.get("E_D [kW]"))],
            ["㶲损失 E_L [kW]", _fnum(tot.get("E_L [kW]"))],
        ]
    r = 14
    r = write_table(ws, r, ["KPI", "数值"], kpi, widths=[34, 60], numfmt={2: "#,##0.00"}) + 1

    ws.cell(row=r, column=1, value="边界定义（boundary.json）").font = BOLD_FONT
    brows = []
    for k in ("E_F", "E_P", "E_L"):
        d = boundary.get(k) or {}
        brows.append([k, "输入 inputs", "、".join(d.get("inputs") or []) or "—"])
        brows.append([k, "输出 outputs", "、".join(d.get("outputs") or []) or "—"])
    r = write_table(ws, r + 1, ["边界", "侧", "流股列表"], brows) + 1
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 60
    ws.column_dimensions["C"].width = 60

    ws.cell(row=r, column=1, value="本工作簿包含的原始表格").font = BOLD_FONT
    sheets_desc = [
        ["图表总览", "全部图表嵌入（T–h / T–s / p–h / h–s / T–p / p–v / T–Q / φ–T / Q–E / 复合曲线 / GCC / ΔTmin 灵敏度 / 瀑布图 / Sankey），每张图标注对应「图数据·…」工作表"],
        ["图数据·状态点与过程线", "热力学状态图的数据点：各物流 T/p/h/s/v/x/相态/m/n/M/e_PH/e_CH/E（T–h 取 h–T，T–s 取 s–T，p–h 取 h–p，h–s 取 s–h，T–p 取 T–p，p–v 取 v–p）及单进单出单元过程线（进→出状态、Δh、ΔT）"],
        ["图数据·公用工程图", "T–Q / Q–E 图的热负荷项（Q、温位、热㶲、φ=E/Q 与 φ=1−T0/T）；φ–T 曲线 201 个采样点及同温位合并标注点（ΣQ、ΣQ·φ）"],
        ["图数据·夹点曲线", "复合曲线 hot_composite / cold_composite 与总复合曲线 GCC 的逐点 (x, y) 坐标（Q [kW] / T* [°C]）；ΔTmin 灵敏度数据见「ΔTmin灵敏度」表"],
        ["图数据·瀑布图", "㶲瀑布图逐条数据：E_F 100% → 各部件按 y 降序扣减（E_D、y%、累计剩余%）→ E_L → E_P"],
        ["图数据·Sankey", "Sankey（Grassmann）㶲流图的节点/边表：每条连接的源/目标、㶲流 E [kW]、m/T/p 与边界角色"],
        ["部件㶲平衡表", "components.csv：各部件 E_F/E_P/E_D/E_L、IP 改进潜力、ε、y、y*（单位 kW / %）"],
        ["物流㶲表", "material_connections.csv：各物流 m、T、p、h、s、E、e^PH、e^CH"],
        ["能流表", "non_material_connections.csv：热/功能流与㶲流"],
        ["原始物流明细", "parsed.json connections：物流原始字段（T,p,m,n,v,x,h,s,e_PH,e_CH,E…）与各组分摩尔分率"],
        ["原始部件清单", "parsed.json components：部件类型（含扩展单元模型说明）与 Aspen 参数"],
        ["能量分析", "energy_summary.json：第一定律公用工程热负荷、能量闭合与熵产"],
        ["能量指标", "energy_analysis.json：产品产量、单位产品能耗、㶲改进潜力 IP、夹点目标与节约上限、ΔTmin 灵敏度"],
        ["夹点问题表", "energy_analysis.json pinch：移位温位 T* 区间热负荷、净热与级联热流"],
        ["夹点边界级联", "energy_analysis.json pinch.boundaries：各温位边界点负荷与级联热流"],
        ["工艺流股（夹点）", "energy_analysis.json pinch_streams：热/冷流股 Ts、Tt、Q、CP 与来源"],
        ["公用工程汇总", "energy_analysis.json utility_summary：按公用工程/设备的热量、热㶲、φ、内外部标记"],
        ["ΔTmin灵敏度", "energy_analysis.json sweep：2–40 K 公用工程目标与热回收量"],
        ["能量诊断与建议", "energy_analysis.json diagnosis：规则化自动诊断条目、温位匹配候选、公用工程对账"],
        ["原始物流组成", "parsed.json：各物流摩尔分率与质量分率"],
        ["塔逐级剖面", "rad_job/radfrac.json：RadFrac 逐级 T/p/L/V/焓/热负荷/逐级㶲损（若有）"],
        ["先进㶲", "advance_exergy.json：先进㶲分解 E_D^UN/AV/EN/EX（若已计算）"],
        ["自动理想化", "advance_exergy_auto.json：自动理想化重算的先进㶲（若已计算）"],
        ["公用工程链", "advance_utility.json：公用工程链效率估算结果（若已计算）"],
        ["诊断与告警", "notes.json：口径说明与告警原文"],
    ]
    write_table(ws, r + 1, ["工作表", "来源 / 内容"], sheets_desc)
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 95

    # 1b) 图表总览（嵌入图片）+ 各类图的具体数据点
    def _load_json_p(p: Path):
        try:
            return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        except Exception:
            return {}

    en0 = _load_json_p(job / "energy_summary.json")
    ea0 = _load_json_p(job / "energy_analysis.json")
    T0k = _fnum(en0.get("T0_K")) or _fnum(amb.get("Tamb")) or 298.15

    # ---- 图表总览（嵌入 PNG，图片悬浮在单元格上）----
    chart_list = [
        ("th.png", "温焓图（T–h）：物流状态点 + 单进单出单元过程线", "图数据·状态点与过程线"),
        ("ts.png", "温熵图（T–s）：物流状态点 + 过程线", "图数据·状态点与过程线"),
        ("ph.png", "压焓图（p–h）：物流状态点 + 过程线（压力对数轴）", "图数据·状态点与过程线"),
        ("hs.png", "焓熵图（h–s，Mollier）：物流状态点 + 过程线", "图数据·状态点与过程线"),
        ("tp.png", "温压图（T–p）：物流状态点 + 过程线（压力对数轴）", "图数据·状态点与过程线"),
        ("pv.png", "压容图（p–v）：物流状态点 + 过程线（双对数轴）", "图数据·状态点与过程线"),
        ("tq.png", "公用工程温位–热负荷图（T–Q）", "图数据·公用工程图"),
        ("quality.png", "能质系数–温度图（φ–T，φ = 1 − T0/T）", "图数据·公用工程图"),
        ("utility_exergy.png", "公用工程/热负荷项：热量 Q 与热㶲 E 对比（φ = E/Q）", "图数据·公用工程图"),
        ("composite.png", "夹点复合曲线（热/冷复合曲线，水平间距 = 级联热流）", "图数据·夹点曲线"),
        ("gcc.png", "总复合曲线（GCC：x = 级联热流 H，y = 移位温位 T*）", "图数据·夹点曲线"),
        ("dtmin_sweep.png", "ΔTmin 灵敏度（QH_min / QC_min / 最大热回收量 vs ΔTmin）", "ΔTmin灵敏度"),
        ("waterfall.png", "㶲瀑布图（E_F 100% → 各部件 E_D 逐项扣减 → E_L → E_P）", "图数据·瀑布图"),
        ("sankey.png", "㶲流 Sankey 图（Grassmann 图）", "图数据·Sankey"),
    ]
    ws = wb.create_sheet("图表总览")
    ws["A1"] = "各类图表总览（图片嵌入；每张图的具体数据点见对应「图数据·…」工作表）"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = (f"源文件：{meta.get('filename', '')}　·　任务号：{meta.get('job', job.name)}　·　"
                "图由本机数据自动生成（matplotlib，白底论文式）；横纵坐标列见各图题注与对应数据表")
    ws["A2"].font = SUB_FONT
    ws.column_dimensions["A"].width = 4
    ws.column_dimensions["B"].width = 14
    try:
        from openpyxl.drawing.image import Image as XLImage
        _r = 4
        _nimg = 0
        for _fn, _cap, _dat in chart_list:
            _p = job / _fn
            if not _p.is_file():
                continue
            ws.cell(row=_r, column=2,
                    value=f"图 {_nimg + 1}　{_cap}　（数据见工作表：{_dat}）").font = BOLD_FONT
            _r += 1
            try:
                _img = XLImage(str(_p))
                _ow, _oh = int(_img.width), int(_img.height)
                if _ow > 0 and _oh > 0:
                    _sc = min(1.0, 760.0 / float(_ow))
                    _img.width = int(_ow * _sc)
                    _img.height = int(_oh * _sc)
                ws.add_image(_img, f"B{_r}")
                _hpx = int(getattr(_img, "height", 420) or 420)
                _used = max(6, int((_hpx + 19) // 20) + 1)
            except Exception:
                _used = 8
            _r += _used + 1
            _nimg += 1
        if _nimg == 0:
            ws.cell(row=4, column=2, value="（本任务目录下没有可嵌入的图表 PNG）").font = SUB_FONT
    except Exception as _e:
        ws.cell(row=4, column=2, value=f"嵌入图片失败：{_e}").font = SUB_FONT

    # ---- 图数据·状态点与过程线（T–h / T–s / p–h / h–s / T–p / p–v）----
    conns0 = parsed.get("connections") or {}
    comps0 = parsed.get("components") or {}
    ctype_of = {}
    for _ct, _insts in comps0.items():
        if isinstance(_insts, dict):
            for _nm in _insts:
                ctype_of[str(_nm)] = str(_ct)
    ws = wb.create_sheet("图数据·状态点与过程线")
    ws["A1"] = "热力学状态图（T–h / T–s / p–h / h–s / T–p / p–v）的具体数据点：物流状态点 + 单进单出单元过程线"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = ("各状态图取用的坐标列：T–h→(h, T)；T–s→(s, T)；p–h→(h, p)；h–s→(s, h)；T–p→(T, p)；p–v→(v, p)；"
                "状态点颜色：红=汽相(x≥0.95)、紫=两相(0.05<x<0.95)、蓝=液相(x≤0.05)；点大小 ∝ log 质量流量；"
                "有汽化率 x 的物流才画点（m>0 且 T/p/h/s 齐全）")
    ws["A2"].font = SUB_FONT
    pts0 = []
    by_name0 = {}
    for _cn, _c in conns0.items():
        if not isinstance(_c, dict) or (_c.get("kind") or "material") != "material":
            continue
        _m = _fnum(_c.get("m")) or 0.0
        if _m <= 1e-12:
            continue
        _T, _P, _h, _s = _fnum(_c.get("T")), _fnum(_c.get("p")), _fnum(_c.get("h")), _fnum(_c.get("s"))
        if None in (_T, _P, _h, _s):
            continue
        _v = _fnum(_c.get("v"))
        _vs = (_v / _m) if (_v is not None and _v > 0 and _m > 0) else None
        _x = _fnum(_c.get("x")) or 0.0
        _ph = "汽相" if _x >= 0.95 else ("两相" if _x > 0.05 else "液相")
        _n = _fnum(_c.get("n"))
        _mw = (_m / _n * 1000.0) if (_n and _n > 0) else None
        _eph = _fnum(_c.get("e_PH"))
        _ech = _fnum(_c.get("e_CH"))
        _etot = ((_eph or 0.0) + (_ech or 0.0)) if (_eph is not None or _ech is not None) else None
        _E = (_etot / 1000.0 * _m) if _etot is not None else ((_fnum(_c.get("E")) or 0.0) / 1000.0)
        _row = {"name": _cn, "Tc": _T - 273.15, "TK": _T, "p": _P / 1e5, "h": _h / 1000.0, "s": _s / 1000.0,
                "v": _vs, "x": _x, "ph": _ph, "m": _m, "n": _n, "mw": _mw,
                "ePH": (_eph / 1000.0) if _eph is not None else None,
                "eCH": (_ech / 1000.0) if _ech is not None else None,
                "eTot": (_etot / 1000.0) if _etot is not None else None,
                "E": _E}
        pts0.append(_row)
        by_name0[_cn] = _row
    hdr = ["物流", "T [°C]", "T [K]", "p [bar]", "h [kJ/kg]", "s [kJ/(kg·K)]", "v [m³/kg]", "汽化率 x [-]", "相态",
           "m [kg/s]", "n [mol/s]", "M [g/mol]", "e_PH [kJ/kg]", "e_CH [kJ/kg]", "e_tot [kJ/kg]", "E [kW]"]
    rows = [[p_["name"], p_["Tc"], p_["TK"], p_["p"], p_["h"], p_["s"], p_["v"], p_["x"], p_["ph"], p_["m"], p_["n"],
             p_["mw"], p_["ePH"], p_["eCH"], p_["eTot"], p_["E"]] for p_ in pts0]
    r = write_table(ws, 4, hdr, rows,
                    numfmt={2: "0.00", 3: "0.00", 4: "0.0000", 5: "#,##0.00", 6: "#,##0.0000", 7: "0.0000",
                            8: "0.0000", 10: "#,##0.000", 11: "#,##0.00", 12: "0.00", 13: "#,##0.00",
                            14: "#,##0.00", 15: "#,##0.00", 16: "#,##0.00"},
                    widths=[16, 9, 9, 10, 11, 13, 10, 9, 7, 10, 10, 8, 11, 11, 11, 11])
    ws.cell(row=r + 1, column=1, value="单进单出单元过程线（状态图上 进口状态 → 出口状态 的过程线）").font = BOLD_FONT
    links0 = []
    for _cn in ctype_of:
        _ins, _outs = [], []
        for _c in conns0.values():
            if not isinstance(_c, dict) or (_c.get("kind") or "material") != "material":
                continue
            if (_fnum(_c.get("m")) or 0.0) <= 0:
                continue
            if _c.get("target_component") == _cn:
                _ins.append(_c.get("name"))
            if _c.get("source_component") == _cn:
                _outs.append(_c.get("name"))
        if len(_ins) == 1 and len(_outs) == 1 and _ins[0] in by_name0 and _outs[0] in by_name0:
            _a, _b = by_name0[_ins[0]], by_name0[_outs[0]]
            _dh = _b["h"] - _a["h"]
            _dir = "吸热/升温" if _dh > 1e-6 else ("放热/降温" if _dh < -1e-6 else "等焓")
            links0.append([_cn, ctype_of.get(_cn, ""), _ins[0], _outs[0], _dir,
                           _a["Tc"], _b["Tc"], _a["p"], _b["p"], _a["h"], _b["h"], _a["s"], _b["s"],
                           _dh, _b["Tc"] - _a["Tc"]])
    hdr2 = ["单元", "类型", "进口物流", "出口物流", "过程方向", "进口 T [°C]", "出口 T [°C]", "进口 p [bar]",
            "出口 p [bar]", "进口 h [kJ/kg]", "出口 h [kJ/kg]", "进口 s [kJ/(kg·K)]", "出口 s [kJ/(kg·K)]",
            "Δh [kJ/kg]", "ΔT [°C]"]
    write_table(ws, r + 2, hdr2, links0,
                numfmt={6: "0.00", 7: "0.00", 8: "0.0000", 9: "0.0000", 10: "#,##0.00", 11: "#,##0.00",
                        12: "#,##0.0000", 13: "#,##0.0000", 14: "#,##0.00", 15: "0.00"},
                widths=[14, 20, 12, 12, 10, 11, 11, 11, 11, 12, 12, 13, 13, 11, 9])

    # ---- 图数据·公用工程图（T–Q / Q–E / φ–T）----
    ws = wb.create_sheet("图数据·公用工程图")
    ws["A1"] = "公用工程/热负荷项的图（T–Q 温位–热负荷图、Q–E 热量–热㶲对比图、φ–T 能质系数–温度图）数据点"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = (f"T0 = {T0k:.2f} K（{T0k - 273.15:.2f} °C）；T–Q 图：横轴热负荷（热入向右/热出向左）、纵轴温位 T；"
                f"Q–E 图：每项画 Q 与 E 成对条形；φ–T 图：φ = 1 − T0/T，标注点按温位 ±0.5 °C 合并（含低温项，E 为表内热㶲，低温为负）")
    ws["A2"].font = SUB_FONT
    terms0 = en0.get("terms") or []
    hdr = ["连接", "设备", "类型", "方向", "热负荷 Q [kW]", "温位 T [°C]", "热㶲 E [kW]", "φ = E/Q", "φ = 1 − T0/T",
           "公用工程", "模式", "工艺温位 [°C]"]
    rows = []
    for _t in terms0:
        if not isinstance(_t, dict):
            continue
        _q = _fnum(_t.get("duty_kW")) or 0.0
        _e = _fnum(_t.get("exergy_kW")) or 0.0
        _tc = _fnum(_t.get("temperature_C"))
        _phi_q = (_e / _q) if abs(_q) > 1e-12 else None
        _phi_t = (1.0 - T0k / (_tc + 273.15)) if _tc is not None else None
        _d = {"in": "热入", "out": "热出", "internal": "内部热回收"}.get(str(_t.get("direction") or ""), str(_t.get("direction") or ""))
        rows.append([str(_t.get("connection", "")), str(_t.get("block", "")), str(_t.get("type", "")), _d,
                     _q, _tc, _e, _phi_q, _phi_t, str(_t.get("utility") or ""), str(_t.get("mode") or ""),
                     _fnum(_t.get("process_temperature_C"))])
    r = write_table(ws, 4, hdr, rows,
                    numfmt={5: "#,##0.0000", 6: "0.00", 7: "#,##0.0000", 8: "0.0000", 9: "0.0000", 12: "0.00"},
                    widths=[16, 12, 20, 10, 14, 10, 13, 10, 12, 12, 14, 11])
    if not rows:
        ws.cell(row=r, column=1,
                value="（本次模型没有公用工程/热负荷项——例如全部为工艺间换热的热泵/制冷循环；工艺流股与热回收见「工艺流股（夹点）」与「图数据·夹点曲线」）").font = SUB_FONT
        r += 1
    # φ–T 曲线采样点（与 quality.png 相同的 201 点；温区按热负荷项动态确定）
    _t0c = T0k - 273.15
    _tt = []
    for _t in terms0:
        try:
            _q = float(_t.get("duty_kW") or 0.0)
            _tc = _t.get("temperature_C")
            if _tc is None:
                _tc = _t.get("process_temperature_C")
            _tc = float(_tc)
            if abs(_q) > 1e-12 and _tc + 273.15 > 1.0:
                _tt.append(_tc)
        except Exception:
            continue
    _tmin = max(min([_t0c + 5.0, 20.0] + ([min(_tt) - 10.0] if _tt else [])), -220.0)
    _tmax = max([320.0] + ([max(_tt) + 20.0] if _tt else []))
    ws.cell(row=r + 1, column=1, value=f"φ–T 曲线采样点（φ = 1 − T0/T，T0 = {T0k:.2f} K；T 从 {_tmin:.2f} °C 到 {_tmax:.2f} °C，共 201 点）").font = BOLD_FONT
    _curve = []
    for _i in range(201):
        _tc = _tmin + (_tmax - _tmin) * _i / 200.0
        if _tc + 273.15 <= 1.0:
            continue
        _curve.append([_i, _tc, _tc + 273.15, 1.0 - T0k / (_tc + 273.15)])
    r2 = write_table(ws, r + 2, ["序号", "温度 T [°C]", "温度 T [K]", "φ = 1 − T0/T [-]"], _curve,
                     numfmt={2: "0.000", 3: "0.000", 4: "0.000000"}, widths=[8, 14, 14, 16])
    # φ–T 标注点（同温位合并，与 quality.png 一致；含低温项，E 取表内热㶲）
    _bucket: dict = {}
    for _t in terms0:
        if not isinstance(_t, dict):
            continue
        try:
            _q = float(_t.get("duty_kW") or 0.0)
            _e = float(_t.get("exergy_kW") or 0.0)
        except Exception:
            continue
        _tc = _t.get("temperature_C")
        if _tc is None:
            _tc = _t.get("process_temperature_C")
        try:
            _tc = float(_tc)
        except Exception:
            continue
        if abs(_q) <= 1e-12 or _tc + 273.15 <= 1.0:
            continue
        _key = round(_tc * 2.0) / 2.0
        _b = _bucket.setdefault(_key, {"tc": _tc, "names": [], "q": 0.0, "e": 0.0, "dirs": set()})
        _b["names"].append(str(_t.get("connection", "")))
        _b["q"] += _q
        _b["e"] += _e
        _dd0 = str(_t.get("direction") or "")
        _b["dirs"].add(_dd0 if _dd0 in ("in", "out", "internal") else "out")
    _qrows = []
    for _key in sorted(_bucket):
        _b = _bucket[_key]
        _tc = _b["tc"]
        _phi = 1.0 - T0k / (_tc + 273.15)
        _dd = ("热入" if _b["dirs"] == {"in"} else
               ("热出" if _b["dirs"] == {"out"} else
                ("内部热回收" if _b["dirs"] == {"internal"} else "混合")))
        _qrows.append([_tc, _phi, _b["q"], _b["e"], _dd, "、".join(_b["names"])])
    ws.cell(row=r2 + 1, column=1, value="φ–T 图上标注点（同温位 ±0.5 °C 合并；ΣE = 该温位热负荷项的表内热㶲合计，低温项为负的冷量㶲）").font = BOLD_FONT
    write_table(ws, r2 + 2, ["温位 [°C]", "φ = 1 − T0/T [-]", "ΣQ [kW]", "ΣE 热㶲 [kW]", "方向", "合并的热负荷项"],
                _qrows, numfmt={1: "0.00", 2: "0.0000", 3: "#,##0.00", 4: "#,##0.00"},
                widths=[10, 13, 14, 14, 14, 46])

    # ---- 图数据·夹点曲线（composite / gcc）----
    pin0 = ea0.get("pinch") or {}
    ws = wb.create_sheet("图数据·夹点曲线")
    ws["A1"] = "夹点图（composite.png 复合曲线、gcc.png 总复合曲线 GCC）的具体数据点"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = (f"ΔTmin = {pin0.get('dtmin')} K；QH_min = {pin0.get('QH_min')} kW；QC_min = {pin0.get('QC_min')} kW；"
                f"最大热回收量 R = {pin0.get('heat_recovery')} kW；夹点 T* = {pin0.get('pinch_shifted')} °C"
                f"（热侧 {pin0.get('pinch_hot')} / 冷侧 {pin0.get('pinch_cold')} °C）；"
                "复合曲线水平间距 = 级联热流；ΔTmin 灵敏度逐点数据见「ΔTmin灵敏度」表")
    ws["A2"].font = SUB_FONT
    rows_h = [[i + 1, _fnum(x), _fnum(y)] for i, (x, y) in enumerate(pin0.get("hot_composite") or [])]
    r = write_table(ws, 4, ["点号", "x = 热复合曲线累计热量 Q [kW]", "y = 移位温位 T* [°C]"], rows_h,
                    numfmt={2: "#,##0.00", 3: "0.00"}, widths=[8, 30, 24])
    ws.cell(row=r + 1, column=1, value="冷复合曲线 cold_composite（x = 冷流股累计吸热 [kW]，y = 移位温位 T* [°C]）").font = BOLD_FONT
    rows_c = [[i + 1, _fnum(x), _fnum(y)] for i, (x, y) in enumerate(pin0.get("cold_composite") or [])]
    r = write_table(ws, r + 2, ["点号", "x = 冷复合曲线累计热量 Q [kW]", "y = 移位温位 T* [°C]"], rows_c,
                    numfmt={2: "#,##0.00", 3: "0.00"}, widths=[8, 30, 24])
    ws.cell(row=r + 1, column=1, value="总复合曲线 GCC（x = 级联热流 H [kW] ≥ 0，y = 移位温位 T* [°C]；H = 0 处为夹点，顶端为 QH_min，底端为 QC_min）").font = BOLD_FONT
    rows_g = [[i + 1, _fnum(x), _fnum(y)] for i, (x, y) in enumerate(pin0.get("grand_composite") or [])]
    write_table(ws, r + 2, ["点号", "x = 级联热流 H [kW]", "y = 移位温位 T* [°C]"], rows_g,
                numfmt={2: "#,##0.00", 3: "0.00"}, widths=[8, 30, 24])

    # ---- 图数据·瀑布图（waterfall.png）----
    _, comps_csv = _rcsv(job / "components.csv")
    tot0 = next((x for x in comps_csv if str(x.get("Component", "")).strip().upper() == "TOT"), None)
    if tot0:
        ws = wb.create_sheet("图数据·瀑布图")
        ws["A1"] = "㶲瀑布图（waterfall.png）逐条数据：E_F 100% → 各部件按 y 降序逐项扣减 → 㶲损失 E_L → 产品㶲 E_P"
        ws["A1"].font = TITLE_FONT
        _EF_tot = _fnum(tot0.get("E_F [kW]")) or 0.0
        _EL_tot = _fnum(tot0.get("E_L [kW]")) or 0.0
        _EP_tot = _fnum(tot0.get("E_P [kW]")) or 0.0
        _eps_tot = _fnum(tot0.get("epsilon [%]")) or 0.0
        ws["A2"] = f"E_F = {_EF_tot:,.2f} kW；E_L = {_EL_tot:,.2f} kW；E_P = {_EP_tot:,.2f} kW；ε = {_eps_tot:.3f}%；占 E_F 百分比 y = E_D / E_F × 100"
        ws["A2"].font = SUB_FONT
        _items = []
        for _x in comps_csv:
            _nm = str(_x.get("Component", "")).strip()
            if _nm.upper() == "TOT":
                continue
            _yv = _fnum(_x.get("y [%]"))
            if _yv is None:
                continue        # 耗散部件（如 Valve）E_F 为空/NaN 但 E_D、y 有效，不能因 E_F 缺失被跳过
            _items.append((_nm, _fnum(_x.get("E_D [kW]")), _yv))
        _items.sort(key=lambda t: -(t[2] or 0.0))
        _rows = [["起始", "㶲输入 E_F", "E_F", _EF_tot, 100.0, 100.0, _EF_tot]]
        _cum = 100.0
        for _nm, _edv, _yv in _items:
            _cum -= _yv
            _rows.append([f"扣减 {len(_rows):02d}", _nm, "部件 E_D", _edv, _yv, _cum, _EF_tot * _cum / 100.0])
        _loss_pct = (_EL_tot / _EF_tot * 100.0) if abs(_EF_tot) > 1e-12 else 0.0
        _cum -= _loss_pct
        _rows.append([f"扣减 {len(_rows):02d}", "㶲损失 E_L", "E_L", _EL_tot, _loss_pct, _cum, _EF_tot * _cum / 100.0])
        _rows.append(["结果", "产品㶲 E_P", "E_P", _EP_tot, _eps_tot, _eps_tot, _EF_tot * _eps_tot / 100.0])
        write_table(ws, 4, ["顺序", "条形标签", "类别", "E_D（或 E_F/E_L/E_P）[kW]", "占 E_F [%]（y）",
                            "扣减后累计剩余 [%]", "扣减后累计剩余 [kW]"], _rows,
                    numfmt={4: "#,##0.00", 5: "0.00", 6: "0.00", 7: "#,##0.00"},
                    widths=[10, 26, 10, 22, 14, 16, 18])

    # ---- 图数据·Sankey（sankey.png）----
    if conns0:
        ws = wb.create_sheet("图数据·Sankey")
        ws["A1"] = "㶲流 Sankey 图（sankey.png，Grassmann 图）的节点与㶲流边数据（ExerPy plot_sankey mode=1：连接㶲流 E）"
        ws["A1"].font = TITLE_FONT
        ws["A2"] = "每条连接 = 一条㶲流边：源节点 → 目标节点；源/目标为空的一端记为「边界(外部)」；边界角色取自 boundary.json"
        ws["A2"].font = SUB_FONT
        _role = {}
        for _g in ("E_F", "E_P", "E_L"):
            _gp = boundary.get(_g) or {}
            for _side in ("inputs", "outputs"):
                for _x in _gp.get(_side) or []:
                    _role[str(_x)] = f"{_g}({_side})"
        _srows = []
        for _cn, _c in conns0.items():
            if not isinstance(_c, dict):
                continue
            _e = _fnum(_c.get("E"))
            if _e is None:
                continue
            _src, _tgt = _c.get("source_component"), _c.get("target_component")
            _T = _fnum(_c.get("T"))
            _P = _fnum(_c.get("p"))
            _srows.append([str(_cn), str(_c.get("kind") or "material"),
                           str(_src) if _src else "边界(外部)", str(_tgt) if _tgt else "边界(外部)",
                           _e / 1000.0, _fnum(_c.get("m")),
                           (_T - 273.15) if _T is not None else None,
                           (_P / 1e5) if _P is not None else None,
                           _role.get(str(_cn), "内部")])
        write_table(ws, 4, ["连接（㶲流边）", "类型", "源节点", "目标节点", "㶲流 E [kW]", "m [kg/s]", "T [°C]",
                             "p [bar]", "边界角色"], _srows,
                    numfmt={5: "#,##0.0000", 6: "#,##0.000", 7: "0.00", 8: "0.0000"},
                    widths=[16, 9, 14, 14, 14, 10, 9, 10, 15])

    # 2) 部件㶲平衡表
    ws = wb.create_sheet("部件㶲平衡表")
    hdr = ["部件", "E_F [kW]", "E_P [kW]", "E_D [kW]", "E_L [kW]", "IP [kW]", "ε [%]", "y [%]", "y* [%]"]
    rows = [[c["Component"], _fnum(c.get("E_F [kW]")), _fnum(c.get("E_P [kW]")), _fnum(c.get("E_D [kW]")),
             _fnum(c.get("E_L [kW]")), _fnum(c.get("IP [kW]")),
             _fnum(c.get("epsilon [%]")), _fnum(c.get("y [%]")), _fnum(c.get("y* [%]"))]
            for c in comps]
    write_table(ws, 1, hdr, rows, numfmt={i: "#,##0.0000" for i in range(2, 10)},
                widths=[16, 16, 16, 16, 12, 14, 14, 12, 12], tot_marker="TOT")

    # 3) 物流㶲表
    ws = wb.create_sheet("物流㶲表")
    _, mrows = _rcsv(job / "material_connections.csv")
    hdr = ["物流", "m [kg/s]", "T [°C]", "p [bar]", "h [kJ/kg]", "s [J/kgK]", "E [kW]", "e^PH [kJ/kg]", "e^CH [kJ/kg]"]
    rows = [[c["Connection"], _fnum(c.get("m [kg/s]")), _fnum(c.get("T [°C]")), _fnum(c.get("p [bar]")),
             _fnum(c.get("h [kJ/kg]")), _fnum(c.get("s [J/kgK]")), _fnum(c.get("E [kW]")),
             _fnum(c.get("e^PH [kJ/kg]")), _fnum(c.get("e^CH [kJ/kg]"))] for c in mrows]
    write_table(ws, 1, hdr, rows,
                numfmt={2: "#,##0.0000", 3: "#,##0.00", 4: "#,##0.0000", 5: "#,##0.00",
                        6: "#,##0.00", 7: "#,##0.0000", 8: "#,##0.0000", 9: "#,##0.0000"},
                widths=[14, 13, 10, 10, 16, 16, 16, 16, 16])

    # 4) 能流表
    ws = wb.create_sheet("能流表")
    _, nrows = _rcsv(job / "non_material_connections.csv")
    hdr = ["能流", "类型", "能量流 [kW]", "㶲流 [kW]"]
    rows = [[c["Connection"], c.get("Kind", ""), _fnum(c.get("Energy Flow [kW]")), _fnum(c.get("Exergy Flow [kW]"))]
            for c in nrows]
    write_table(ws, 1, hdr, rows, numfmt={3: "#,##0.00", 4: "#,##0.0000"}, widths=[20, 10, 16, 16])

    # 5) 原始物流明细
    ws = wb.create_sheet("原始物流明细")
    conns = parsed.get("connections") or {}
    comp_ids = []
    for c in conns.values():
        for k in (c.get("molar_composition") or {}):
            if k not in comp_ids:
                comp_ids.append(k)
    hdr = ["流股", "kind", "来源部件", "来源端口", "去向部件", "去向端口",
           "T [°C]", "p [bar]", "m [kg/s]", "n [kmol/h]", "v [m³/s]", "汽化率 x [-]", "h [kJ/kg]", "s [J/kgK]",
           "e_PH [kJ/kg]", "e_T [kJ/kg]", "e_M [kJ/kg]", "e_CH [kJ/kg]",
           "E_PH [kW]", "E_CH [kW]", "E [kW]", "energy_flow [kW]"] + [f"x_{c}" for c in comp_ids]
    rows = []
    for nm, c in conns.items():
        mc = c.get("molar_composition") or {}
        T = c.get("T")
        p = c.get("p")
        rows.append([
            c.get("name", nm), c.get("kind", ""),
            c.get("source_component") or "—", c.get("source_connector"),
            c.get("target_component") or "—", c.get("target_connector"),
            (T - 273.15) if T is not None else None,
            (p / 1e5) if p is not None else None,
            c.get("m"), (c.get("n") * 3.6) if c.get("n") is not None else None,
            c.get("v"), c.get("x"),
            (c.get("h") / 1000.0) if c.get("h") is not None else None, c.get("s"),
            (c.get("e_PH") / 1000.0) if c.get("e_PH") is not None else None,
            (c.get("e_T") / 1000.0) if c.get("e_T") is not None else None,
            (c.get("e_M") / 1000.0) if c.get("e_M") is not None else None,
            (c.get("e_CH") / 1000.0) if c.get("e_CH") is not None else None,
            (c.get("E_PH") / 1000.0) if c.get("E_PH") is not None else None,
            (c.get("E_CH") / 1000.0) if c.get("E_CH") is not None else None,
            (c.get("E") / 1000.0) if c.get("E") is not None else None,
            (c.get("energy_flow") / 1000.0) if c.get("energy_flow") is not None else None,
        ] + [mc.get(cc) for cc in comp_ids])
    nf = {i: "#,##0.000" for i in range(7, 23)}
    nf.update({8: "0.0000", 10: "0.000000", 12: "0.0000", 13: "0.0000"})
    write_table(ws, 1, hdr, rows, numfmt=nf,
                widths=[13, 9, 12, 9, 12, 9, 9, 9, 11, 11, 11, 9, 13, 12, 12, 12, 12, 14, 12, 13, 12, 13] + [9] * len(comp_ids))

    # 6) 原始部件清单
    ws = wb.create_sheet("原始部件清单")
    try:
        import units_ext
        formula_map = units_ext._UNIT_FORMULA
    except Exception:
        formula_map = {}
    try:
        from exerpy.components.component import component_registry
        reg = component_registry.items
    except Exception:
        reg = {}
    hdr = ["类型（Aspen/ExerPy）", "部件", "单元模型说明", "Q [kW]", "P [kW]", "eta_s", "eta_mech"]
    rows = []
    for ctype, insts in (parsed.get("components") or {}).items():
        for name, c in (insts or {}).items():
            desc = formula_map.get(ctype, "")
            if not desc:
                desc = ("ExerPy 内置：" + ctype) if reg.get(ctype) else "通用黑箱兜底"
            rows.append([ctype, name, desc,
                         (c.get("Q") / 1000.0) if c.get("Q") is not None else None,
                         (c.get("P") / 1000.0) if c.get("P") is not None else None,
                         c.get("eta_s"), c.get("eta_mech")])
    rows.sort(key=lambda x: (str(x[0]), str(x[1])))
    write_table(ws, 1, hdr, rows, numfmt={4: "#,##0.000", 5: "#,##0.000"}, widths=[18, 14, 70, 12, 12, 10, 10])

    # 6.5) 能量分析（第一定律）
    try:
        en = json.loads((job / "energy_summary.json").read_text(encoding="utf-8"))
    except Exception:
        en = None
    if isinstance(en, dict):
        ws = wb.create_sheet("能量分析")
        ws["A1"] = "能量分析（第一定律）：公用工程热负荷与能量闭合"
        ws["A1"].font = TITLE_FONT
        krows = [
            ["加热公用工程合计 [kW]", en.get("hot_utility_total_kW")],
            ["冷却公用工程合计 [kW]", en.get("cold_utility_total_kW")],
            ["内部热回收合计 [kW]", en.get("internal_recovery_total_kW")],
            ["净供热量 Q_net [kW]", en.get("net_heat_in_kW")],
            ["功/电输入合计 W_in [kW]", en.get("work_in_total_kW")],
            ["轴功输出合计 W_out [kW]", en.get("work_out_total_kW")],
            ["净功输入 W_net [kW]", en.get("net_work_in_kW")],
            ["机械/电机损失 [kW]", en.get("mechanical_loss_total_kW")],
            ["进出料焓变 ΔH [kW]", en.get("stream_enthalpy_change_kW")],
            ["闭合残差 Q_net + W_net − 机械损失 − ΔH [kW]", en.get("closure_residual_kW")],
            ["闭合残差相对值", en.get("closure_residual_rel")],
            ["系统熵产率 S_gen [kW/K]", en.get("entropy_generation_total_kW_k") or en.get("entropy_generation_total_kW_K")],
            ["参考温度 T0 [K]", en.get("T0_K")],
        ]
        r = write_table(ws, 3, ["项目", "数值"], krows, widths=[34, 40])
        terms = en.get("terms") or []
        _rr = r
        if terms:
            th = ["连接", "设备", "类型", "方向", "热负荷 [kW]", "温度 [°C]", "热㶲 [kW]", "公用工程", "模式"]
            trow = [[t.get("connection"), t.get("block"), t.get("type"),
                     {"in": "热入", "out": "热出", "internal": "内部热回收"}.get(str(t.get("direction") or ""), str(t.get("direction") or "")),
                     _fnum(t.get("duty_kW")), _fnum(t.get("temperature_C")), _fnum(t.get("exergy_kW")),
                     t.get("utility") or "—", t.get("mode")]
                    for t in terms]
            _rr = write_table(ws, r + 2, th, trow,
                              numfmt={5: "#,##0.00", 6: "#,##0.0", 7: "#,##0.00"},
                              widths=[16, 12, 18, 10, 14, 12, 12, 16, 14])
        # 功/电连接表独立于热项（纯热泵/压缩制冷等无外部热项的流程也要输出）
        works = en.get("works") or []
        if works:
            wh = ["功/电连接", "设备", "方向", "功率 [kW]"]
            wrow = [[w.get("connection"), w.get("block"),
                     "功入" if w.get("direction") == "in" else "功出", _fnum(w.get("power_kW"))]
                    for w in works]
            write_table(ws, _rr + 2, wh, wrow, numfmt={4: "#,##0.00"}, widths=[20, 14, 8, 16])

    # 6.6) 夹点分析与能量指标（energy_analysis.json）
    try:
        ea = json.loads((job / "energy_analysis.json").read_text(encoding="utf-8"))
    except Exception:
        ea = None
    if isinstance(ea, dict) and isinstance(ea.get("pinch"), dict):
        pin = ea.get("pinch") or {}
        met = ea.get("metrics") or {}
        sw = ea.get("sweep") or []

        # 能量指标
        ws = wb.create_sheet("能量指标")
        ws["A1"] = "能量指标与夹点目标（energy_analysis.json）"
        ws["A1"].font = TITLE_FONT
        ws["A2"] = f"生成：{ea.get('generated', '')}　·　ΔTmin = {ea.get('dtmin_K')} K"
        ws["A2"].font = SUB_FONT
        mrows = [
            ["产品产量 [t/h]", _fnum(met.get("product_mass_t_per_h"))],
            ["净产品流股", "、".join(met.get("product_streams") or [])],
            ["热公用工程 [kW]", _fnum(met.get("hot_utility_kW"))],
            ["冷公用工程 [kW]", _fnum(met.get("cold_utility_kW"))],
            ["净供热量 Q_net [kW]", _fnum(met.get("net_heat_kW"))],
            ["功/电输入合计 W_in [kW]", _fnum(met.get("work_in_total_kW"))],
            ["轴功输出合计 W_out [kW]", _fnum(met.get("work_out_total_kW"))],
            ["净功输入 W_net [kW]", _fnum(met.get("net_work_in_kW"))],
            ["机械/电机损失 [kW]", _fnum(met.get("mechanical_loss_total_kW"))],
            ["内部热回收（热回收对/能量流）[kW]", _fnum(met.get("internal_recovery_kW"))],
            ["单位产品热耗 [kWh/t]", _fnum(met.get("hot_utility_kWh_per_t"))],
            ["单位产品冷耗 [kWh/t]", _fnum(met.get("cold_utility_kWh_per_t"))],
            ["单位产品净热 [kWh/t]", _fnum(met.get("net_heat_kWh_per_t"))],
            ["㶲效率 ε [%]", _fnum(met.get("exergy_eff_pct"))],
            ["㶲损 E_D [kW]", _fnum(met.get("exergy_destruction_kW"))],
            ["系统熵产率 [kW/K]", _fnum(met.get("entropy_generation_kW_K"))],
            ["比熵产率 [kJ/(t·K)]", _fnum(met.get("specific_entropy_generation_kJ_per_t_K"))],
            ["进/出料焓变 ΔH [kW]", _fnum(met.get("stream_enthalpy_change_kW"))],
            ["第一定律闭合残差 [kW]", _fnum(met.get("energy_closure_residual_kW"))],
            ["第一定律闭合残差（相对）", _fnum(met.get("energy_closure_residual_rel"))],
            ["㶲改进潜力 IP [kW] = E_D×(1−ε)", _fnum(met.get("improvement_potential_kW"))],
            ["单位产品㶲损 [MJ/t]", _fnum(met.get("exergy_destruction_MJ_per_t"))],
            ["夹点目标热耗 [kWh/t]", _fnum(met.get("pinch_target_hot_kWh_per_t"))],
            ["夹点 ΔTmin [K]", _fnum(pin.get("dtmin"))],
            ["最小热公用工程 QH_min [kW]", _fnum(pin.get("QH_min"))],
            ["最小冷公用工程 QC_min [kW]", _fnum(pin.get("QC_min"))],
            ["最大热回收量 R [kW]", _fnum(pin.get("heat_recovery"))],
            ["热回收率（占热流总放热）", _fnum(pin.get("heat_recovery_ratio"))],
            ["热流股总放热 [kW]", _fnum(pin.get("hot_total"))],
            ["冷流股总吸热 [kW]", _fnum(pin.get("cold_total"))],
            ["夹点移位温位 T* [°C]", " / ".join(f"{float(x):.2f}" for x in (pin.get("pinch_shifted") or []))],
            ["夹点热侧温度 [°C]", " / ".join(f"{float(x):.2f}" for x in (pin.get("pinch_hot") or []))],
            ["夹点冷侧温度 [°C]", " / ".join(f"{float(x):.2f}" for x in (pin.get("pinch_cold") or []))],
            ["热公用工程理论节约上限 [kW]", _fnum(met.get("hot_utility_saving_kW"))],
            ["冷公用工程理论节约上限 [kW]", _fnum(met.get("cold_utility_saving_kW"))],
        ]
        r = write_table(ws, 4, ["指标", "数值"], mrows, widths=[36, 46])
        if sw:
            ws.cell(row=r + 1, column=1, value="ΔTmin 灵敏度").font = BOLD_FONT
            sh = ["ΔTmin [K]", "QH_min [kW]", "QC_min [kW]", "最大热回收量 [kW]", "热回收率", "夹点热侧 [°C]", "夹点冷侧 [°C]"]
            srows = [[_fnum(x.get("dtmin")), _fnum(x.get("QH_min")), _fnum(x.get("QC_min")), _fnum(x.get("heat_recovery")),
                      _fnum(x.get("heat_recovery_ratio")), _fnum(x.get("pinch_hot_main")), _fnum(x.get("pinch_cold_main"))]
                     for x in sw]
            write_table(ws, r + 2, sh, srows, numfmt={1: "0.0", 2: "#,##0.00", 3: "#,##0.00", 4: "#,##0.00", 5: "0.0000"},
                        widths=[12, 14, 14, 16, 12, 14, 14])
        # 目的㶲效率（收益㶲 / 代价㶲）与参考区间对照
        pe = ea.get("purpose_efficiency") or []
        if pe:
            rr = ws.max_row + 2
            ws.cell(row=rr, column=1, value="目的㶲效率（收益㶲 / 代价㶲，与文献参考区间对照）").font = BOLD_FONT
            ws.cell(row=rr + 1, column=1,
                    value="注：KPI 的 ε = E_P/E_F 是「总㶲效率（保留率）」，含过路物料化学㶲，对分离流程天然接近 100%；"
                          "本表按收益㶲/代价㶲口径计算，可与文献参考区间对照。").font = SUB_FONT
            ph = ["部件", "类型", "目的㶲效率 [%]", "收益㶲 [kW]", "代价㶲 [kW]", "计算口径",
                  "参考区间低 [%]", "参考区间高 [%]", "是否在区间内"]
            prows = [[p.get("component"), p.get("type"), _fnum(p.get("eta_pct")), _fnum(p.get("benefit_kW")),
                      _fnum(p.get("cost_kW")), p.get("basis") or "",
                      (None if p.get("no_range") else _fnum(p.get("ref_low_pct"))),
                      (None if p.get("no_range") else _fnum(p.get("ref_high_pct"))),
                      ("—" if p.get("no_range") else ("是" if p.get("in_range") is True else ("否" if p.get("in_range") is False else "—")))]
                     for p in pe]
            write_table(ws, rr + 2, ph, prows,
                        numfmt={3: "0.00", 4: "#,##0.00", 5: "#,##0.00", 7: "0.0", 8: "0.0"},
                        widths=[14, 20, 14, 13, 13, 30, 14, 14, 12])

        # 夹点问题表
        ws = wb.create_sheet("夹点问题表")
        ws["A1"] = "夹点分析 · 问题表（移位温位 T*：热流股 −ΔTmin/2，冷流股 +ΔTmin/2）"
        ws["A1"].font = TITLE_FONT
        pt = pin.get("problem_table") or []
        if pt:
            hdr = ["T* 上限 [°C]", "T* 下限 [°C]", "热流放热 [kW]", "冷流吸热 [kW]", "净热 [kW]",
                   "等温热流 [kW]", "等温冷流 [kW]", "级联流入 [kW]", "级联流出 [kW]", "夹点边界"]
            rows = [[_fnum(x.get("t_top")), _fnum(x.get("t_bot")), _fnum(x.get("hot_kW")), _fnum(x.get("cold_kW")),
                     _fnum(x.get("net_kW")), _fnum(x.get("point_in_kW")), _fnum(x.get("point_out_kW")),
                     _fnum(x.get("cascade_in_kW")), _fnum(x.get("cascade_out_kW")), "是" if x.get("pinch") else ""]
                    for x in pt]
            write_table(ws, 3, hdr, rows,
                        numfmt={1: "0.00", 2: "0.00", 3: "#,##0.00", 4: "#,##0.00", 5: "#,##0.00",
                                6: "#,##0.00", 7: "#,##0.00", 8: "#,##0.00", 9: "#,##0.00"},
                        widths=[12, 12, 14, 14, 12, 13, 13, 14, 14, 10])

        # 工艺流股（夹点）
        ws = wb.create_sheet("工艺流股（夹点）")
        pst = ea.get("pinch_streams") or []
        hdr = ["名称", "设备", "类型", "等温", "Ts [°C]", "Tt [°C]", "Q [kW]", "CP [kW/K]", "来源", "公用工程", "模式"]
        rows = [[str(x.get("name", "")), str(x.get("block") or x.get("unit") or ""),
                 "热流" if x.get("kind") == "hot" else "冷流", "是" if x.get("iso") else "否",
                 _fnum(x.get("Ts")), _fnum(x.get("Tt")), _fnum(x.get("Q_kW")), _fnum(x.get("CP_kW_K")),
                 "换热器物流" if x.get("source") == "exchanger" else "热负荷项",
                 str(x.get("utility") or ""), str(x.get("mode") or "")]
                for x in pst]
        write_table(ws, 1, hdr, rows, numfmt={5: "0.00", 6: "0.00", 7: "#,##0.00", 8: "0.0000"},
                    widths=[18, 12, 8, 7, 10, 10, 12, 12, 12, 14, 14])

    # 6.7) 能量诊断与自动建议
    if isinstance(ea, dict) and isinstance(ea.get("diagnosis"), dict):
        dg = ea.get("diagnosis") or {}
        ws = wb.create_sheet("能量诊断与建议")
        ws["A1"] = "能量分析 · 自动诊断与优化建议（规则化、数据驱动，无需 AI）"
        ws["A1"].font = TITLE_FONT
        ws["A2"] = f"生成：{dg.get('generated', '')}"
        ws["A2"].font = SUB_FONT
        lv_cn = {"ok": "通过", "info": "说明", "action": "建议", "warn": "告警"}
        rows = [[i + 1, lv_cn.get(it.get("level"), str(it.get("level"))), str(it.get("title", "")), str(it.get("detail", ""))]
                for i, it in enumerate(dg.get("items") or [])]
        r = write_table(ws, 4, ["序号", "级别", "标题", "说明"], rows, widths=[6, 8, 34, 110])
        mt = dg.get("matches") or []
        if mt:
            ws.cell(row=r + 1, column=1, value="直接换热温位匹配候选（热侧 Ts − 冷侧 Ts ≥ ΔTmin）").font = BOLD_FONT
            hdr = ["冷流股（需热）", "冷侧 Ts [°C]", "冷侧 Tt [°C]", "热流股（余热）", "热侧 Ts [°C]", "热侧 Tt [°C]",
                   "冷流股热负荷 [kW]", "匹配方式"]
            rows_m = [[str(m.get("cold", "")), _fnum((m.get("cold_range_C") or [None, None])[0]),
                       _fnum((m.get("cold_range_C") or [None, None])[1]), str(m.get("hot", "")),
                       _fnum((m.get("hot_range_C") or [None, None])[1]), _fnum((m.get("hot_range_C") or [None, None])[0]),
                       _fnum(m.get("cold_Q_kW")), str(m.get("mode", ""))] for m in mt]
            write_table(ws, r + 2, hdr, rows_m, numfmt={2: "0.00", 3: "0.00", 5: "0.00", 6: "0.00", 7: "#,##0.00"},
                        widths=[16, 11, 11, 16, 11, 11, 15, 34])

    # 6.8) 公用工程汇总 / 边界级联 / ΔTmin 灵敏度 / 组成 / 先进㶲 / 逐级 / 公用工程链
    if isinstance(ea, dict):
        # 公用工程汇总
        us = ea.get("utility_summary") or []
        if us:
            ws = wb.create_sheet("公用工程汇总")
            hdr = ["公用工程 / 热负荷项", "方向", "内部热回收", "热负荷 [kW]", "热㶲 [kW]", "φ = 热㶲/热量", "涉及设备", "温位 [°C]"]
            rows = [[str(u.get("utility", "")), "热入" if u.get("direction") == "in" else "热出", "是" if u.get("internal") else "否",
                     _fnum(u.get("duty_kW")), _fnum(u.get("exergy_kW")), _fnum(u.get("exergy_factor")),
                     "、".join(str(b) for b in (u.get("blocks") or [])), " / ".join(f"{float(t):.1f}" for t in (u.get("temps") or []))]
                    for u in us]
            write_table(ws, 1, hdr, rows, numfmt={4: "#,##0.00", 5: "#,##0.00", 6: "0.0000"}, widths=[26, 8, 10, 14, 14, 12, 28, 14])
        # 边界级联
        bnds = (ea.get("pinch") or {}).get("boundaries") or []
        if bnds:
            ws = wb.create_sheet("夹点边界级联")
            hdr = ["移位温位 T* [°C]", "热侧温度 [°C]", "冷侧温度 [°C]", "等温热流 [kW]", "等温冷流 [kW]", "级联热流 [kW]", "夹点"]
            rows = [[_fnum(b.get("T_shifted")), _fnum(b.get("T_hot_side")), _fnum(b.get("T_cold_side")),
                     _fnum(b.get("hot_point_kW")), _fnum(b.get("cold_point_kW")), _fnum(b.get("cascade_kW")),
                     "是" if b.get("pinch") else ""] for b in bnds]
            write_table(ws, 1, hdr, rows, numfmt={1: "0.00", 2: "0.00", 3: "0.00", 4: "#,##0.00", 5: "#,##0.00", 6: "#,##0.00"},
                        widths=[14, 14, 14, 15, 15, 15, 8])
        # ΔTmin 灵敏度
        sw = ea.get("sweep") or []
        if sw:
            ws = wb.create_sheet("ΔTmin灵敏度")
            hdr = ["ΔTmin [K]", "QH_min [kW]", "QC_min [kW]", "最大热回收量 [kW]", "热回收率", "夹点热侧 [°C]", "夹点冷侧 [°C]", "夹点数"]
            rows = [[_fnum(x.get("dtmin")), _fnum(x.get("QH_min")), _fnum(x.get("QC_min")), _fnum(x.get("heat_recovery")),
                     _fnum(x.get("heat_recovery_ratio")), _fnum(x.get("pinch_hot_main")), _fnum(x.get("pinch_cold_main")),
                     x.get("n_pinch_points")] for x in sw]
            write_table(ws, 1, hdr, rows, numfmt={1: "0.0", 2: "#,##0.00", 3: "#,##0.00", 4: "#,##0.00", 5: "0.0000"},
                        widths=[10, 14, 14, 16, 12, 14, 14, 8])

    # 原始物流组成
    conns0 = parsed.get("connections") or {}
    comp_ids0 = []
    for c in conns0.values():
        for k in (c.get("molar_composition") or {}):
            if k not in comp_ids0:
                comp_ids0.append(k)
    if comp_ids0:
        ws = wb.create_sheet("原始物流组成")
        hdr = ["流股"] + [f"y_{c} (mol/mol)" for c in comp_ids0] + [f"w_{c} (kg/kg)" for c in comp_ids0]
        rows = []
        for nm, c in conns0.items():
            if (c.get("kind") or "material") != "material":
                continue
            mc = c.get("molar_composition") or {}
            wc = c.get("mass_composition") or {}
            rows.append([nm] + [mc.get(x) for x in comp_ids0] + [wc.get(x) for x in comp_ids0])
        write_table(ws, 1, hdr, rows, numfmt={i: "0.000000" for i in range(2, len(hdr) + 1)}, widths=[14] + [12] * (len(hdr) - 1))

    # 塔逐级剖面（若已读取）
    try:
        rj = job / "rad_job" / "radfrac.json"
        if rj.is_file():
            rd = json.loads(rj.read_text(encoding="utf-8"))
            ws = wb.create_sheet("塔逐级剖面")
            # 全部换算成标准单位（°C / bar / kmol·h⁻¹ / kW）；优先取 stages_exergy.rows 的标准字段，缺则按 units 换算
            hdr = ["塔", "级", "T [°C]", "p [bar]", "L [kmol/h]", "V [kmol/h]", "Q [kW]",
                   "E_D [kW]", "S_gen [W/K]", "进料/反应标记"]
            rows = []
            for b in rd.get("blocks") or []:
                blk = str(b.get("block", ""))
                u = b.get("units") or {}
                sr = {r.get("stage"): r for r in ((b.get("stages_exergy") or {}).get("rows") or [])}
                for r in b.get("rows") or []:
                    e = sr.get(r.get("stage")) or {}
                    T = e.get("T_C")
                    if T is None:
                        T = _temp_to_c(r.get("B_TEMP"), u.get("B_TEMP"))
                    P = e.get("P_bar")
                    if P is None:
                        P = _press_to_bar(r.get("B_PRES"), u.get("B_PRES"))
                    L = e.get("L_kmolh")
                    if L is None:
                        L = _flow_to_kmolh(r.get("LIQ_FLOW"), u.get("LIQ_FLOW"))
                    V = e.get("V_kmolh")
                    if V is None:
                        V = _flow_to_kmolh(r.get("VAP_FLOW"), u.get("VAP_FLOW"))
                    Q = e.get("Q_kW")
                    if Q is None:
                        Q = _power_to_kw(r.get("DUTY"), u.get("DUTY"))
                    rows.append([blk, r.get("stage"), _fnum(T), _fnum(P), _fnum(L), _fnum(V), _fnum(Q),
                                 _fnum(e.get("E_D_kW")), _fnum(e.get("Sgen_W_K")), str(e.get("flag") or "")])
            write_table(ws, 1, hdr, rows, numfmt={3: "0.00", 4: "0.0000", 5: "#,##0.0", 6: "#,##0.0",
                                                  7: "#,##0.00", 8: "#,##0.0000", 9: "#,##0.00"},
                        widths=[12, 6, 10, 10, 12, 12, 12, 12, 12, 30])
            notes_rad = []
            for b in rd.get("blocks") or []:
                st = b.get("stages_exergy") or {}
                notes_rad.append(f"{b.get('block')}：级数 {b.get('n_stages')}，ΣE_D={st.get('total_E_D_kW')} kW，"
                                 f"最大级 {st.get('worst_stage')}（{st.get('worst_E_D_kW')} kW）；校验 "
                                 f"max_h_dev={((st.get('checks') or {}).get('max_h_dev_J_mol'))} J/mol")
            ws.cell(row=len(rows) + 4, column=1, value="说明").font = BOLD_FONT
            for i, t in enumerate(notes_rad):
                ws.cell(row=len(rows) + 5 + i, column=1, value=t).font = SUB_FONT
    except Exception:
        pass

    # 先进㶲
    for fname, sheetname in (("advance_exergy.json", "先进㶲"), ("advance_exergy_auto.json", "自动理想化")):
        fp = job / fname
        if not fp.is_file():
            continue
        try:
            ad = json.loads(fp.read_text(encoding="utf-8"))
            rows_a = ad.get("rows") or []
            if not rows_a:
                continue
            ws = wb.create_sheet(sheetname)
            if sheetname == "先进㶲":
                hdr = ["部件", "E_D [kW]", "E_D^UN [kW]", "E_D^AV 可避免 [kW]", "E_D^EN [kW]", "E_D^EX 外生 [kW]"]
                rows = [[str(x.get("component", "")), _fnum(x.get("E_D")), _fnum(x.get("E_D_UN")), _fnum(x.get("E_D_AV")),
                         _fnum(x.get("E_D_EN")), _fnum(x.get("E_D_EX"))] for x in rows_a]
            else:
                hdr = ["部件", "E_D [kW]", "E_D^UN [kW]", "E_D^AV 可避免 [kW]", "E_D^EN [kW]", "E_D^EX 外生 [kW]",
                       "E_D^MEX 混合外生 [kW]", "来源"]
                rows = [[str(x.get("component", "")), _fnum(x.get("E_D")), _fnum(x.get("E_D_UN")), _fnum(x.get("E_D_AV")),
                         _fnum(x.get("E_D_EN")), _fnum(x.get("E_D_EX")), _fnum(x.get("E_D_MEX")),
                         "自动理想化" if x.get("auto") else "实际值"] for x in rows_a]
            write_table(ws, 1, hdr, rows, numfmt={i: "#,##0.0000" for i in range(2, len(hdr) + 1)}, widths=[16, 14, 14, 16, 14, 14, 18, 12])
        except Exception:
            pass

    # 公用工程链
    up = job / "advance_utility.json"
    if up.is_file():
        try:
            ud = json.loads(up.read_text(encoding="utf-8"))
            ws = wb.create_sheet("公用工程链")
            res = ud.get("results") or {}
            r2 = write_table(ws, 1, ["结果指标", "数值"], [
                ["链㶲效率 ε_chain [%]", _fnum(res.get("eta_chain_pct"))],
                ["输入㶲 E_F [kW]", _fnum(res.get("E_F_total_kW"))],
                ["用热㶲 E_P [kW]", _fnum(res.get("E_P_kW"))],
                ["链㶲损 E_D,chain [kW]", _fnum(res.get("E_D_chain_kW"))],
            ], widths=[32, 20])
            steps = ud.get("steps") or []
            if steps:
                sh = ["环节", "能量 [kW]", "㶲 [kW]"]
                srow = [[str(t.get("step", "")), _fnum(t.get("energy_kW")), _fnum(t.get("exergy_kW"))] for t in steps]
                write_table(ws, r2 + 1, sh, srow, numfmt={2: "#,##0.00", 3: "#,##0.00"}, widths=[32, 20, 20])
        except Exception:
            pass

    # 7) 诊断与告警
    ws = wb.create_sheet("诊断与告警")
    rows = [[i + 1, str(n)] for i, n in enumerate(notes)]
    write_table(ws, 1, ["序号", "内容"], rows, widths=[6, 120])

    tmp = job / "原始数据表.tmp.xlsx"
    wb.save(str(tmp))
    os.replace(tmp, out)
    try:
        wb2 = load_workbook(str(out), read_only=True)
        sheets = list(wb2.sheetnames)
        wb2.close()
    except Exception:
        sheets = []
    return {"ok": True, "filename": out.name, "bytes": out.stat().st_size, "sheets": sheets,
            "elapsed_s": 0.0}
