r"""RadFrac 逐级剖面自动读取 + 逐级㶲损自动估算。

方法（2026-12-19 实测校验，RD 20 级 / STRIPPER 18 级全部通过）：
1. 逐级组成：直接读 \Data\Blocks\<b>\Output\X\i\<comp>（液相摩尔分数）与 Y\i\<comp>（汽相摩尔分数），
   不必解析 .rep（.rep 的 PROFILE 只打印进料/产品/端点级，会漏掉中间级）。
2. 逐级 T/p/L/V/焓：Output 的 B_TEMP / B_PRES / LIQ_FLOW / VAP_FLOW / LIQ_ENTH / VAP_ENTH / DUTY /
   RXN_GEN / FEED_FLOW / PROD_* 逐级数组。
3. 逐级熵：Aspen 的 RadFrac Output 没有逐级熵。在内存副本里为每级液/汽两相分别加一条「虚拟流股」
   （\Data\Streams.Elements.Add("ZXnnn!MATERIAL")），指定其组成=该级 X/Y、流量=该级 L/V、T/P=该级值，
   并设 PHASE=MIXED 为 L 或 V、NPHASE\MIXED=1 强制单相物性计算（不闪蒸），Run2 后读
   Output\HMX_MASS\MIXED（h，J/kg）、SMX_MASS\MIXED（s，J/(kg·K)）。不加 NPHASE=1 时 Aspen 会按
   平衡闪蒸，效率级/近泡露点的级会部分汽化或冷凝（焓偏差可达 325 cal/mol）；加 NPHASE=1 后
   与 Aspen 报告的 LIQ_ENTH/VAP_ENTH 逐级核对，最大偏差 < 0.5 cal/mol（=2 J/mol），
   逐级能量闭合相对偏差 ~0.000%。
4. 逐级㶲损（Gouy–Stodola）：E_D,i = T0·S_gen,i，
   S_gen,i = Σ_out ṁ·s − Σ_in ṁ·s − Q_i/T_i（含进料流股熵（取 Aspen 物流输出 SMX）、含反应熵产），
   E_in 侧：上级液相 L_{i−1} + 下级汽相 V_{i+1} + 进料；E_out 侧：本级液相 L_i + 本级汽相 V_i；
   Q_i 为级热负荷（DUTY，进为正）。T0 = 298.15 K（与主报告环境温度一致；Aspen REF_TEMP 是焓基准，不是环境温度）。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time
import traceback
from pathlib import Path

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

T_AMBIENT_K = 298.15


def _status(d: Path, **kw):
    p = d / "rad_status.json"
    tmp = d / "rad_status.tmp"
    cur = {"updated": time.strftime("%Y-%m-%d %H:%M:%S")}
    cur.update(kw)
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def read_array(tree, outp, fld):
    n = tree.FindNode(outp + "\\" + fld)
    if n is None:
        return None
    try:
        c = n.Elements.Count if n.Elements is not None else 0
    except Exception:
        c = 0
    if not c:
        return None
    vals = []
    for i in range(1, c + 1):
        try:
            x = tree.FindNode(outp + "\\" + fld + "\\" + str(i))
            vals.append(None if x is None or x.Value is None else float(x.Value))
        except Exception:
            vals.append(None)
    return {"unit": n.UnitString, "values": vals}


def _gv(tree, path):
    """返回 (float 值 or None, 单位字符串)。"""
    try:
        n = tree.FindNode(path)
        if n is None:
            return None, ""
        v = n.Value
        try:
            u = n.UnitString or ""
        except Exception:
            u = ""
        if v is None:
            return None, u
        return float(v), u
    except Exception:
        return None, ""


def _gstr(tree, path):
    """返回节点字符串值（如流股名），取不到返回 None。"""
    try:
        n = tree.FindNode(path)
        if n is None or n.Value is None:
            return None
        return str(n.Value).strip() or None
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 单位换算
# --------------------------------------------------------------------------- #
def _temp_to(v, fu, tu):
    fu = str(fu or "").strip().lower()
    tu = str(tu or "").strip().lower()
    if v is None:
        return None
    if fu == tu or not tu:
        return v
    if fu in ("c", "degc"):
        k = v + 273.15
    elif fu in ("f", "degf"):
        k = (v - 32.0) * 5.0 / 9.0 + 273.15
    elif fu in ("r",):
        k = v * 5.0 / 9.0
    else:
        k = v  # K
    if tu in ("k", "degk"):
        return k
    if tu in ("c", "degc"):
        return k - 273.15
    if tu in ("f", "degf"):
        return (k - 273.15) * 9.0 / 5.0 + 32.0
    if tu in ("r",):
        return k * 9.0 / 5.0
    return k


_PA = {"pa": 1.0, "kpa": 1e3, "mpa": 1e6, "bar": 1e5, "atm": 101325.0,
       "psia": 6894.757, "psi": 6894.757, "psig": 6894.757, "mmhg": 133.322}


def _press_to(v, fu, tu):
    fu = str(fu or "").strip().lower()
    tu = str(tu or "").strip().lower()
    if v is None:
        return None
    if fu == tu or not tu:
        return v
    a, b = _PA.get(fu), _PA.get(tu)
    if a and b:
        # psig 是表压：源为表压先加 1 atm 转绝压；目标为表压最后减 1 atm
        p_pa = float(v) * a
        if fu == "psig":
            p_pa += 101325.0
        if tu == "psig":
            p_pa -= 101325.0
        return p_pa / b
    return v


def _u(unit):
    return str(unit or "").strip().lower().replace(" ", "")


_H_MASS = {"j/kg": 1.0, "kj/kg": 1000.0, "cal/gm": 4184.0, "cal/g": 4184.0,
           "kcal/kg": 4184.0, "btu/lb": 2326.0, "btu/lbm": 2326.0}
_S_MASS = {"j/kg-k": 1.0, "j/(kg*k)": 1.0, "j/kgk": 1.0, "kj/kg-k": 1000.0,
           "cal/gm-k": 4184.0, "cal/g-k": 4184.0, "cal/(g*k)": 4184.0,
           "btu/lb-r": 4186.8, "btu/lbm-r": 4186.8}
_H_MOL = {"j/mol": 1.0, "kj/mol": 1000.0, "cal/mol": 4.184, "kcal/mol": 4184.0,
          "j/kmol": 0.001, "kj/kmol": 1.0, "cal/gmol": 4.184, "cal/g-mol": 4.184,
          "btu/lbmol": 2.326, "btu/lb-mol": 2.326}
_S_MOL = {"j/mol-k": 1.0, "j/(mol*k)": 1.0, "cal/mol-k": 4.184, "cal/(mol*k)": 4.184,
          "cal/gmol-k": 4.184, "j/kmol-k": 0.001, "kj/kmol-k": 1.0,
          "btu/lbmol-r": 4.1868}
_FLOW_MOL = {"kmol/hr": 1.0, "kmol/h": 1.0, "kgmol/hr": 1.0, "kgmol/h": 1.0,
             "mol/hr": 0.001, "mol/h": 0.001, "gmol/hr": 0.001, "gmol/h": 0.001,
             "mol/s": 3.6, "mol/sec": 3.6, "gmol/s": 3.6, "gmol/sec": 3.6,
             "kmol/s": 3600.0, "kmol/sec": 3600.0, "kgmol/s": 3600.0, "kgmol/sec": 3600.0,
             "kmol/min": 60.0, "lbmol/hr": 0.45359237, "lbmol/h": 0.45359237,
             "lbmol/s": 1632.93, "lbmol/sec": 1632.93}
_FLOW_MASS = {"kg/hr": 1.0 / 3600.0, "kg/h": 1.0 / 3600.0, "kg/s": 1.0,
              "lb/hr": 0.45359237 / 3600.0, "lb/s": 0.45359237, "g/s": 0.001,
              "tonne/hr": 1000.0 / 3600.0}
_POWER = {"cal/sec": 4.184, "cal/s": 4.184, "w": 1.0, "j/s": 1.0, "j/sec": 1.0,
          "kw": 1000.0, "kj/s": 1000.0, "kj/sec": 1000.0,
          "mw": 1e6, "mj/s": 1e6, "mj/sec": 1e6,
          "btu/hr": 0.293071, "btu/h": 0.293071,
          "mmbtu/hr": 293071.0, "mmbtu/h": 293071.0,
          "kcal/hr": 1.163, "kcal/h": 1.163, "kcal/s": 4184.0, "kcal/sec": 4184.0,
          "gcal/hr": 4.184e9 / 3600.0, "gcal/h": 4.184e9 / 3600.0,
          "mmkcal/hr": 4.184e9 / 3600.0, "mmkcal/h": 4.184e9 / 3600.0,
          "kj/hr": 1000.0 / 3600.0, "kj/h": 1000.0 / 3600.0,
          "mj/hr": 1e6 / 3600.0, "mj/h": 1e6 / 3600.0,
          "gj/hr": 1e9 / 3600.0, "gj/h": 1e9 / 3600.0}


def _fac(table, unit, default=1.0):
    return table.get(_u(unit), default)


def _comp_mw_kg_kmol(comps, tree=None):
    """组分分子量（kg/kmol）：分两阶段查找——
    1) 高置信数据库/别名表：依次对 ANAME / DBNAME / 去连字符 DBNAME / cid 查 blackbox._MW_KG_MOL 与
       blackbox._thermo_atoms_mw（内置防 PB/SN/SI 误判保护，缺 blackbox 时才回退裸 thermo）；
    2) 化学式解析兜底：仅对 ANAME（Aspen 化学式字段）和 cid 跑 blackbox._formula_mass，
       绝不对英文数据库名 DBNAME（如 NONANE/NEON/SILICON）跑式量拆解，避免误把英文单词拼成元素。"""
    out = {}
    Chemical = None
    try:
        from thermo.chemical import Chemical as _C
        Chemical = _C
    except Exception:
        Chemical = None
    try:
        import blackbox
    except Exception:
        blackbox = None
    for c in comps:
        v = None
        aname = None
        dbn = None
        if tree is not None:
            try:
                aname = _gstr(tree, rf"\Data\Components\Specifications\Input\ANAME\{c}")
            except Exception:
                aname = None
            try:
                dbn = _gstr(tree, rf"\Data\Components\Specifications\Input\DBNAME\{c}")
            except Exception:
                dbn = None
        cs = str(c)
        db_cands = []
        for s in (aname, dbn, (dbn.replace("-", " ") if dbn and "-" in dbn else None), cs):
            if s and str(s) not in db_cands:
                db_cands.append(str(s))
        # Pass 1: 别名表 + thermo（带全大写单质保护）
        for nm in db_cands:
            if blackbox is not None:
                try:
                    w = blackbox._MW_KG_MOL.get(blackbox._norm_key(nm))
                    if w and w > 0:
                        v = float(w) * 1000.0
                        break
                except Exception:
                    pass
                try:
                    _at, _mw = blackbox._thermo_atoms_mw(nm)
                    if _mw and _mw > 0:
                        v = float(_mw) * 1000.0
                        break
                except Exception:
                    pass
            elif Chemical is not None:
                try:
                    _w = float(Chemical(nm).MW)  # thermo 的 MW 为 g/mol，数值即 kg/kmol
                    if _w > 0:
                        v = _w
                        break
                except Exception:
                    v = None
        # Pass 2: 化学式解析兜底（仅 ANAME / cid，不解析英文 DBNAME）
        if v is None and blackbox is not None:
            f_cands = []
            for s in (aname, cs):
                if s and str(s) not in f_cands:
                    f_cands.append(str(s))
            for nm in f_cands:
                try:
                    _fm = blackbox._formula_mass(nm)
                    if _fm and _fm > 0:
                        v = float(_fm) * 1000.0
                        break
                except Exception:
                    pass
        out[c] = v
    return out


# --------------------------------------------------------------------------- #
# 虚拟单相闪蒸 + 逐级㶲损
# --------------------------------------------------------------------------- #
def compute_stage_exergy(app, tree, blk, rows, units, T0):
    outp = rf"\Data\Blocks\{blk}\Output"
    res = {"ok": False, "rows": [], "T0_K": T0, "checks": {}, "feeds": [], "notes": []}
    n = len(rows)
    if not n:
        res["notes"].append("没有逐级数据。")
        return res

    # ---- 逐级组成：Output\X\i\<comp>、Output\Y\i\<comp> ----
    xn = tree.FindNode(outp + r"\X\1")
    yn = tree.FindNode(outp + r"\Y\1")
    if xn is None or yn is None:
        res["notes"].append("该塔的输出节点没有逐级组成（X/Y），跳过逐级㶲损自动估算（可在 B 手填）。")
        return res
    comps = [e.Name for e in xn.Elements]
    X = {}
    Y = {}
    for i in range(1, n + 1):
        for c in comps:
            vx, _ = _gv(tree, outp + rf"\X\{i}\{c}")
            vy, _ = _gv(tree, outp + rf"\Y\{i}\{c}")
            if vx is None or vy is None:
                res["notes"].append(f"第 {i} 级组成不完整，跳过整塔逐级㶲损。")
                return res
            X.setdefault(i, {})[c] = vx
            Y.setdefault(i, {})[c] = vy

    # ---- 进料（IN_STRMID / IN_STG）与进料物流的 h、s ----
    feeds = []
    try:
        nm_n = tree.FindNode(outp + r"\IN_STRMID")
        st_n = tree.FindNode(outp + r"\IN_STG")
        n_in = nm_n.Elements.Count if nm_n is not None and nm_n.Elements is not None else 0
        for k in range(1, n_in + 1):
            st = _gstr(tree, outp + rf"\IN_STRMID\{k}")
            sg, _ = _gv(tree, outp + rf"\IN_STG\{k}")
            if st is None or sg is None:
                continue
            so = rf"\Data\Streams\{st}\Output"
            flow, fu = _gv(tree, so + r"\TOT_FLOW")
            h, hu = _gv(tree, so + r"\HMX\MIXED")
            s, su = _gv(tree, so + r"\SMX\MIXED")
            if flow is None:
                # 兜底：HMX_FLOW / HMX = mol/s
                hf, hfu = _gv(tree, so + r"\HMX_FLOW\MIXED")
                if hf is not None and h and abs(h) > 1e-12:
                    flow = hf * _fac(_POWER, hfu) / (h * _fac(_H_MOL, hu)) * 3.6
                    fu = "kmol/hr"
            fi = {"stream": str(st), "stage": int(sg),
                  "flow_kmolh": (flow if fu and _u(fu) in _FLOW_MOL else flow),
                  "h_J_mol": (h * _fac(_H_MOL, hu)) if h is not None else None,
                  "s_J_molK": (s * _fac(_S_MOL, su)) if s is not None else None}
            # 流量单位换算
            if flow is not None:
                if _u(fu) in _FLOW_MOL:
                    fi["flow_kmolh"] = flow * _fac(_FLOW_MOL, fu)
                elif _u(fu) in _FLOW_MASS:
                    mw = None
                    hm, hmu = _gv(tree, so + r"\HMX_MASS\MIXED")
                    hmm, hmmu = _gv(tree, so + r"\HMX\MIXED")
                    if hm and hmm and hm * _fac(_H_MASS, hmu) != 0:
                        mw = (hmm * _fac(_H_MOL, hmmu)) / (hm * _fac(_H_MASS, hmu))  # kg/kmol
                    if mw:
                        fi["flow_kmolh"] = flow * 3600.0 * _fac(_FLOW_MASS, fu) / mw
                else:
                    fi["flow_kmolh"] = flow
            if fi["flow_kmolh"] is None or fi["h_J_mol"] is None or fi["s_J_molK"] is None:
                res["notes"].append(f"进料 {st} 的流量/焓/熵读取不完整，该进料未计入逐级㶲损。")
                continue
            feeds.append(fi)
            res["feeds"].append({"stream": fi["stream"], "stage": fi["stage"],
                                 "flow_kmolh": round(fi["flow_kmolh"], 4)})
    except Exception as e:
        res["notes"].append(f"读取进料信息失败：{e}")

    # ---- 建虚拟流股（每级液/汽各一条，强制单相） ----
    streams_node = tree.FindNode(r"\Data\Streams")
    if streams_node is None:
        res["notes"].append("找不到流股树，跳过。")
        return res

    def _row(i, key):
        try:
            return float(rows[i - 1].get(key)) if rows[i - 1].get(key) is not None else None
        except Exception:
            return None

    tU = (units or {}).get("B_TEMP") or "C"
    pU = (units or {}).get("B_PRES") or "bar"
    fU = (units or {}).get("LIQ_FLOW") or "kmol/hr"
    fvU = (units or {}).get("VAP_FLOW") or fU
    qU = (units or {}).get("DUTY") or "cal/sec"
    tu = None
    pu = None
    made = {}  # name -> dict(phase, stage, T_K, P, flow_kmolh)
    k = 0
    for i in range(1, n + 1):
        Traw = _row(i, "B_TEMP")
        Praw = _row(i, "B_PRES")
        if Traw is None or Praw is None:
            continue
        T_K = _temp_to(Traw, tU, "K")
        for phase, key, flow_key, flow_u in (("L", "X", "LIQ_FLOW", fU), ("V", "Y", "VAP_FLOW", fvU)):
            fraw = _row(i, flow_key)
            _wo = False   # 该虚拟流股仅由采出流量建（级间流为 0 / 全采出）：只作出口，不流向下游级
            if fraw is None or fraw <= 0:
                # 级间流为 0 但该级有同相采出（如分凝器汽相采出、全采出级）：用采出流量建虚拟流股，
                # 否则该级缺相态 h/s，能量与熵平衡会漏掉这份出口
                _pk = "PROD_LFLOW" if phase == "L" else "PROD_VFLOW"
                _pv = _row(i, _pk)
                if _pv is not None and _pv > 0:
                    fraw = _pv
                    flow_u = (units or {}).get(_pk) or flow_u
                    _wo = True
            if fraw is None or fraw <= 0:
                continue
            flow_kmolh = fraw * _fac(_FLOW_MOL, flow_u)
            k += 1
            nm = f"ZX{k:03d}"
            try:
                streams_node.Elements.Add(nm + "!MATERIAL")
            except Exception as e:
                res["notes"].append(f"添加虚拟流股失败（{nm}）：{e}")
                continue
            b = rf"\Data\Streams\{nm}\Input"
            tn = tree.FindNode(b + r"\TEMP\MIXED")
            pn = tree.FindNode(b + r"\PRES\MIXED")
            if tn is None or pn is None:
                continue
            if tu is None:
                tu = tn.UnitString or "C"
                pu = pn.UnitString or "bar"
            okc = True
            # 虚拟流股 FLOW 节点按其自身单位写入：
            #   摩尔基准（kmol/hr、lbmol/hr 等）→ x_i × 总摩尔流量；
            #   质量基准（lb/hr、kg/hr 等，英制/质量输入模型）→ x_i × MW_i × 总摩尔流量
            #   （否则摩尔分数被当成质量流量，虚拟流股组成变成质量分数 → 焓/熵偏差、能量不闭合）
            _MOL_UNITS = {"kmol/hr": 1.0, "kmol/h": 1.0, "kgmol/hr": 1.0, "kgmol/h": 1.0,
                          "kmol/sec": 1.0 / 3600.0, "kmol/s": 1.0 / 3600.0, "kgmol/sec": 1.0 / 3600.0,
                          "mol/hr": 1000.0, "mol/h": 1000.0, "gmol/hr": 1000.0,
                          "mol/sec": 1000.0 / 3600.0, "mol/s": 1000.0 / 3600.0,
                          "lbmol/hr": 2.2046226, "lbmol/sec": 2.2046226 / 3600.0}
            _MASS_UNITS = {"kg/hr": 1.0, "kg/h": 1.0, "kg/s": 1.0 / 3600.0, "kg/sec": 1.0 / 3600.0,
                           "lb/hr": 2.2046226, "lb/s": 2.2046226 / 3600.0, "lb/sec": 2.2046226 / 3600.0,
                           "g/s": 1000.0 / 3600.0, "g/hr": 1000.0}
            _fconv = 1.0
            _mass_basis = False
            _mws = None
            _nd0 = tree.FindNode(b + rf"\FLOW\MIXED\{comps[0]}") if comps else None
            if _nd0 is not None:
                _fu_node = str(_nd0.UnitString or "").strip().lower().replace(" ", "")
                if _fu_node in _MASS_UNITS:
                    _mass_basis = True
                    _fconv = _MASS_UNITS[_fu_node]
                    _mws = _comp_mw_kg_kmol(comps, tree)
                    _miss_mw = [c for c in comps if _mws.get(c) is None]
                    if _miss_mw:
                        res["notes"].append("虚拟流股流量基准为质量单位（" + _fu_node + "），但以下组分取不到分子量，"
                                            "该级按数值原样写入（组成可能有偏差）：" + ", ".join(_miss_mw[:8]))
                        _mass_basis = False
                        _fconv = 1.0
                else:
                    _fconv = _MOL_UNITS.get(_fu_node, 1.0)
            for c in comps:
                nd = tree.FindNode(b + rf"\FLOW\MIXED\{c}")
                if nd is None:
                    okc = False
                    break
                try:
                    _x = float((X if phase == "L" else Y)[i][c])
                    if _mass_basis:
                        nd.Value = _x * _mws[c] * flow_kmolh * _fconv   # kg/kmol × kmol/h × (kg/h→目标单位)
                    else:
                        nd.Value = _x * flow_kmolh * _fconv
                except Exception:
                    okc = False
                    break
            if not okc:
                continue
            try:
                tn.Value = _temp_to(Traw, tU, tu)
                pn.Value = _press_to(Praw, pU, pu)
                ph = tree.FindNode(b + r"\PHASE\MIXED")
                if ph is not None:
                    ph.Value = phase
                nph = tree.FindNode(b + r"\NPHASE\MIXED")
                if nph is not None:
                    nph.Value = 1
            except Exception:
                continue
            made[nm] = {"phase": phase, "stage": i, "T_K": T_K, "flow_kmolh": flow_kmolh, "wo": _wo}

    if not made:
        res["notes"].append("没有可建的虚拟流股（逐级流量均为 0 或缺少 T/p）。")
        return res

    try:
        app.Engine.Run2()
    except Exception as e:
        res["notes"].append(f"虚拟流股 Run2 警告：{str(e)[:160]}")

    # ---- 读回每级液/汽的 h、s、质量流率 ----
    # E[(phase,i)] = dict(H_W, S_WK, h_mol, s_mol, m_kg_s, vf)
    E = {}
    miss = []
    for nm, info in made.items():
        ob = rf"\Data\Streams\{nm}\Output"
        hmv, hmu = _gv(tree, ob + r"\HMX_MASS\MIXED")
        smv, smu = _gv(tree, ob + r"\SMX_MASS\MIXED")
        mf, mfu = _gv(tree, ob + r"\RES_MASSFLOW")
        mo, mou = _gv(tree, ob + r"\RES_MOLEFLOW")
        vf, _ = _gv(tree, ob + r"\MASSVFRA")
        if hmv is None or smv is None or mf is None:
            miss.append(f"{info['phase']}{info['stage']}")
            continue
        h_jkg = hmv * _fac(_H_MASS, hmu)
        s_jkgk = smv * _fac(_S_MASS, smu)
        m_kg_s = mf * _fac(_FLOW_MASS, mfu)
        mw = None
        if mo and mf:
            mw = (mf * _fac(_FLOW_MASS, mfu) * 3600.0) / (mo * _fac(_FLOW_MOL, mou))  # kg/kmol
        E[(info["phase"], info["stage"])] = {
            "H_W": h_jkg * m_kg_s,
            "S_WK": s_jkgk * m_kg_s,
            "h_mol": (h_jkg * mw / 1000.0) if mw else None,
            "s_mol": (s_jkgk * mw / 1000.0) if mw else None,
            "m_kg_s": m_kg_s, "vf": vf, "wo": bool(info.get("wo")),
        }
    if miss:
        res["notes"].append("以下虚拟流股未读到 h/s：" + ", ".join(miss[:12]) + ("…" if len(miss) > 12 else ""))

    # ---- 逐级熵产 / 㶲损 / 校验 ----
    feed_by_stage = {}
    for f in feeds:
        feed_by_stage.setdefault(f["stage"], []).append(f)
    rows_out = []
    tot_ed = 0.0
    max_hdev = 0.0
    max_eres = 0.0
    n_neg = 0
    n_rxn = 0
    n_ok = 0
    for i in range(1, n + 1):
        hi = E.get(("L", i))
        vi = E.get(("V", i))
        if hi is None and vi is None:
            rows_out.append({"stage": i, "E_D_kW": None, "Sgen_W_K": None, "flag": "无两相数据"})
            continue
        Traw_i = _row(i, "B_TEMP")
        T_K = _temp_to(Traw_i, tU, "K") if Traw_i is not None else None
        # 能量、熵进出
        H_in = 0.0
        S_in = 0.0

        # 级间流：Aspen RadFrac 的 LIQ_FLOW(i)/VAP_FLOW(i) 是「离开第 i 级流向相邻级的量」——
        # 实测带全凝器 + 回流比 R=2 的塔：LIQ_FLOW(1)=66.26=2×33.13（回流量，不含馏出液 D=33.13，
        # V2=99.39=L+D）；塔釜 LIQ_FLOW(N)=塔釜采出、无冷凝器塔顶 VAP_FLOW(1)=汽相采出。
        # 所以相邻级进出直接用 LIQ_FLOW(i−1) / VAP_FLOW(i+1)，不按采出比例扣减。
        if i > 1:
            lo = E.get(("L", i - 1))
            if lo and not lo.get("wo"):
                H_in += lo["H_W"]
                S_in += lo["S_WK"]
        if i < n:
            vo = E.get(("V", i + 1))
            if vo and not vo.get("wo"):
                H_in += vo["H_W"]
                S_in += vo["S_WK"]
        for f in feed_by_stage.get(i, []):
            mol_s = f["flow_kmolh"] / 3.6
            H_in += mol_s * f["h_J_mol"]
            S_in += mol_s * f["s_J_molK"]
        H_out = (hi["H_W"] if hi else 0.0) + (vi["H_W"] if vi else 0.0)
        S_out = (hi["S_WK"] if hi else 0.0) + (vi["S_WK"] if vi else 0.0)
        # 采出：塔顶汽相采出（VAP_FLOW(1)=PROD_VFLOW(1)）与塔釜液相采出（LIQ_FLOW(N)=PROD_LFLOW(N)）已含在
        # 级间流里，不能再加；只有中间级的侧线采出（液相 i<n、汽相 i>1）是额外出口，需补进 H_out/S_out。
        # 若该级同相虚拟流股本身就是用采出流量建的（wo=True，级间流为 0 / 全采出），H_out 里的 H_W 已是采出焓，不能再加一遍。
        if i < n:
            _pl = _row(i, "PROD_LFLOW")
            if (_pl is not None and _pl > 0 and hi and not hi.get("wo")
                    and hi.get("h_mol") is not None and hi.get("s_mol") is not None):
                _pm = _pl * _fac(_FLOW_MOL, (units or {}).get("PROD_LFLOW") or fU) / 3.6   # kmol/h → mol/s
                H_out += _pm * hi["h_mol"]
                S_out += _pm * hi["s_mol"]
        if i > 1:
            _pv = _row(i, "PROD_VFLOW")
            if (_pv is not None and _pv > 0 and vi and not vi.get("wo")
                    and vi.get("h_mol") is not None and vi.get("s_mol") is not None):
                _pm = _pv * _fac(_FLOW_MOL, (units or {}).get("PROD_VFLOW") or fvU) / 3.6
                H_out += _pm * vi["h_mol"]
                S_out += _pm * vi["s_mol"]
        qraw = _row(i, "DUTY")
        Q_W = (qraw * _fac(_POWER, qU)) if qraw is not None else 0.0
        resid = (H_in + Q_W) - H_out
        scale = max(abs(H_in), abs(H_out), 1.0)
        eres = resid / scale
        if abs(eres) > max_eres:
            max_eres = abs(eres)
        if T_K is None or T_K <= 0:
            rows_out.append({"stage": i, "E_D_kW": None, "Sgen_W_K": None, "flag": "缺少级温"})
            continue
        S_gen = S_out - S_in - Q_W / T_K
        E_D = T0 * S_gen / 1000.0  # kW

        flags = []
        if feed_by_stage.get(i):
            flags.append("进料:" + "+".join(f["stream"] for f in feed_by_stage[i]))
        rxn = _row(i, "RXN_GEN")
        if rxn is not None and abs(rxn) > 1e-6:
            flags.append(f"反应级(Σ|gen|={rxn:.2f} kmol/h)")
            n_rxn += 1
        if abs(Q_W) > 0.5:
            flags.append(f"Q={Q_W / 1000.0:+.1f} kW")
        if hi and vi:
            devs = []
            hLb = _row(i, "LIQ_ENTH")
            hVb = _row(i, "VAP_ENTH")
            if hLb is not None and hi.get("h_mol") is not None:
                devs.append(abs(hi["h_mol"] - hLb * _fac(_H_MOL, (units or {}).get("LIQ_ENTH"))))
            if hVb is not None and vi.get("h_mol") is not None:
                devs.append(abs(vi["h_mol"] - hVb * _fac(_H_MOL, (units or {}).get("VAP_ENTH"))))
            if devs:
                dmax = max(devs)
                if dmax > max_hdev:
                    max_hdev = dmax
                if dmax > 10.0:
                    flags.append(f"焓偏差 {dmax:.1f} J/mol")
        if abs(eres) > 1e-3:
            flags.append(f"能量不闭合 {100 * eres:+.2f}%")
        if E_D < -1e-6:
            n_neg += 1
            flags.append("E_D<0")
        n_ok += 1
        tot_ed += E_D
        rows_out.append({
            "stage": i,
            "T_C": round(_temp_to(Traw_i, tU, "C"), 2),
            "P_bar": round(_press_to(_row(i, "B_PRES"), pU, "bar"), 4) if _row(i, "B_PRES") is not None else None,
            "L_kmolh": round((_row(i, "LIQ_FLOW") or 0.0) * _fac(_FLOW_MOL, fU), 2),
            "V_kmolh": round((_row(i, "VAP_FLOW") or 0.0) * _fac(_FLOW_MOL, fvU), 2),
            "Q_kW": round(Q_W / 1000.0, 2),
            "Sgen_W_K": round(S_gen, 2),
            "E_D_kW": round(E_D, 2),
            "flag": "；".join(flags),
        })

    res["rows"] = rows_out
    res["ok"] = bool(rows_out)
    res["total_E_D_kW"] = round(tot_ed, 2)
    res["checks"] = {"n_stages": n_ok, "max_h_dev_J_mol": round(max_hdev, 3),
                     "max_energy_resid_rel": max(max_eres, 0.0), "n_negative": n_neg, "n_reactive": n_rxn}
    res["notes"].insert(0, f"逐级焓核对（Aspen 报告 LIQ_ENTH/VAP_ENTH vs 虚拟单相流股）：最大偏差 {max_hdev:.2f} J/mol；"
                           f"逐级能量闭合最大相对偏差 {max_eres:.1e}（{n_ok} 级）。")
    res["notes"].insert(0, f"逐级㶲损：E_D,i = T0·S_gen,i（T0={T0} K，Gouy–Stodola）；"
                           "S_gen,i = Σout ṁs − Σin ṁs − Q_i/T_i，进料熵取 Aspen 物流 SMX，含反应熵产。")
    good = [r for r in rows_out if r.get("E_D_kW") is not None]
    if good:
        worst = max(good, key=lambda r: r["E_D_kW"])
        res["worst_stage"] = worst["stage"]
        res["worst_E_D_kW"] = worst["E_D_kW"]
    if n_neg:
        res["notes"].append(f"有 {n_neg} 级 E_D 为负（检查该级进料/热负荷/焓数据）。")
    if max_eres > 1e-3:
        res["notes"].append(f"逐级能量闭合最大偏差 {100 * max_eres:.2f}%（>0.1%，逐级㶲损结果可信度下降）。")
    return res


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python radrun.py <adv_job_dir>")
        return 2
    d = Path(sys.argv[1]).resolve()
    try:
        import aspenproc
        import atexit
        _base_ap = aspenproc.snapshot_pids()
        atexit.register(lambda: aspenproc.cleanup_new(_base_ap))
    except Exception:
        pass
    bkp = d / "input.bkp"
    try:
        _status(d, state="running", stage="启动 Aspen 并打开模型")
        host = os.environ.get("LSHOST") or os.environ.get("COMPUTERNAME") or socket.gethostname()
        os.environ["LSHOST"] = host
        os.environ.setdefault("LSFORCEHOST", f"{host}:@{host}")
        import win32com.client

        app = win32com.client.Dispatch("Apwn.Document")
        app.SuppressDialogs = 1
        try:
            app.InitFromFile2(str(bkp), True)
            _status(d, state="running", stage="运行模型（Run2）")
            app.Engine.Run2()
            tree = app.Tree
            # T0 取任务参考环境温度（parsed.json ambient_conditions.Tamb），缺省 298.15 K
            T0 = T_AMBIENT_K
            for _pp in (d / "parsed.json", d.parent / "parsed.json"):
                try:
                    if _pp.is_file():
                        _amb = (json.loads(_pp.read_text(encoding="utf-8")).get("ambient_conditions") or {}).get("Tamb")
                        if _amb:
                            T0 = float(_amb)
                            break
                except Exception:
                    pass

            outp_blocks = tree.FindNode(r"\Data\Blocks")
            blocks = []
            for b in outp_blocks.Elements:
                if b is None:
                    continue
                nm = b.Name
                outp = rf"\Data\Blocks\{nm}\Output"
                bt = tree.FindNode(outp + r"\B_TEMP")
                if bt is None:
                    continue
                try:
                    nst = bt.Elements.Count if bt.Elements is not None else 0
                except Exception:
                    nst = 0
                if not nst:
                    continue
                cols = {f: read_array(tree, outp, f) for f in
                        ("B_TEMP", "B_PRES", "LIQ_FLOW", "VAP_FLOW", "LIQ_ENTH", "VAP_ENTH",
                         "MW_LIQ", "MW_GAS", "FEED_FLOW", "PROD_LFLOW", "PROD_VFLOW", "DUTY")}
                units = {f: (cols[f]["unit"] if cols[f] else None) for f in cols}

                def scalar(fld):
                    x = tree.FindNode(outp + "\\" + fld)
                    try:
                        return None if x is None else x.Value
                    except Exception:
                        return None

                rows = []
                for i in range(nst):
                    row = {"stage": i + 1}
                    for f, c in cols.items():
                        row[f] = (c["values"][i] if c and i < len(c["values"]) else None)
                    # 逐级总反应生成量 Σ|RXN_GEN|（kmol/h），用于标记反应级
                    rr = 0.0
                    try:
                        rn = tree.FindNode(outp + rf"\RXN_GEN\{i + 1}")
                        if rn is not None and rn.Elements is not None:
                            for e in rn.Elements:
                                if e.Value is not None:
                                    rr += abs(float(e.Value))
                    except Exception:
                        pass
                    row["RXN_GEN"] = rr
                    rows.append(row)

                # 逐级㶲损自动估算（虚拟单相闪蒸 + 熵产法）
                try:
                    _status(d, state="running", stage=f"逐级㶲损估算（单相虚拟闪蒸）：{nm}")
                    stg = compute_stage_exergy(app, tree, nm, rows, units, T0)
                except Exception as e:
                    stg = {"ok": False, "rows": [], "notes": [f"逐级㶲损估算失败：{e}"]}
                blocks.append({
                    "block": nm, "n_stages": nst, "units": units,
                    "top_temp": scalar("TOP_TEMP"), "bottom_temp": scalar("BOTTOM_TEMP"),
                    "bu_ratio": scalar("BU_RATIO"), "blkstat": scalar("BLKSTAT"),
                    "bot_lflow": scalar("BOT_LFLOW"), "bot_vflow": scalar("BOT_VFLOW"),
                    "rows": rows,
                    "stages_exergy": stg,
                })
            out = {"kind": "radfrac_profile", "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "file": d.name, "T0_K": T0, "blocks": blocks,
                   "notes": [
                       "逐级数据来自 Aspen RadFrac 的 Output 节点：B_TEMP/B_PRES/LIQ_FLOW/VAP_FLOW/LIQ_ENTH/VAP_ENTH/MW_*/DUTY，"
                       "以及逐级组成 X\\i\\<comp>（液）、Y\\i\\<comp>（汽）。",
                       "逐级㶲损：E_D,i = T0·S_gen,i（Gouy–Stodola，T0=298.15 K）；S_gen,i = Σout ṁs − Σin ṁs − Q_i/T_i，"
                       "进料取物流输出熵 SMX，含反应熵产。逐级液/汽的 s 由 Aspen 单相虚拟闪蒸读取"
                       "（内存副本加虚拟流股，组成=级 X/Y、流量=级 L/V、T/P=级值，PHASE=L/V 且 NPHASE=1 强制单相），"
                       "同时用 Aspen 报告焓 LIQ_ENTH/VAP_ENTH 逐级核对并做逐级能量闭合校验（见各塔 checks）。",
                   ]}
            (d / "radfrac.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
            _status(d, state="done", stage="完成", n_blocks=len(blocks))
        finally:
            try:
                app.Quit()
            except Exception:
                pass
        return 0
    except Exception as e:
        try:
            (d / "rad_error.log").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        _status(d, state="error", error=f"{type(e).__name__}: {e}")
        print(traceback.format_exc(), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
