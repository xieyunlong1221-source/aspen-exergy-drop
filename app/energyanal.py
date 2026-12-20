r"""能量分析扩展：夹点分析（问题表 / 复合曲线 / 总复合曲线 / ΔTmin 灵敏度）与能耗指标。

方法依据（公开实现参考，均为 Linnhoff / Kemp 夹点技术标准算法，本文件按同一口径自实现，
以便直接对接从 Aspen 读取的物流与热负荷数据）：
- Kemp, Pinch Analysis and Process Integration (2nd ed.)：冷/热流股各平移 ΔTmin/2 到「移位温位」T*；
  问题表（PTA）逐区间做热量级联；最小公用工程 QH_min = max(0, −min_k S_k)；QC_min = QH_min + S_last；
  复合曲线（HCC/CCC）与总复合曲线（GCC）；夹点 = 级联热流为 0 的温位。
- GitHub 参考实现（算法口径核对，未复制代码）：alisboainegi/PyPinch、tarao1006/pyheatintegration、
  FitzOReilly/pina、OpenPinch、IACDecarb/IAC-Decarb-Tools(PIT)。

符号与约定：
- 流股 {name, kind:"hot"|"cold", Ts(供给温度 °C), Tt(目标温度 °C), Q(kW 正值)}；
  热流股：Ts ≥ Tt，冷流股：Tt ≥ Ts；Ts == Tt 视为等温流股（冷凝/再沸/相变，显热 CP=0，潜热 Q 记在温位点上）。
- 移位温位：热流股 T* = T − ΔTmin/2（Ts_s ≥ Tt_s）；冷流股 T* = T + ΔTmin/2（Ts_s ≤ Tt_s）。
- 边界 T[0] > T[1] > … > T[n−1]（全部移位温位端点去重）。
  区间 k（T[k]→T[k+1]）净热 net_k = 热可放 hot_k − 冷需热 cold_k；
  等温流股的 Q 作为边界点负荷 point_net[j] = Σ等温热流 Q − Σ等温冷流 Q（在边界 T[j] 处加入级联）。
- 定义 S_k = Σ_{j≤k} point_net[j] + Σ_{j<k} net_j（边界 T[k] 以上「热源 − 冷需求」的累计净热）。
  级联热流 H_k = QH + S_k（自上而下穿过边界 T[k] 的热量），要求 H_k ≥ 0；
  ⇒ QH_min = max(0, −min_k S_k)，QC_min = H_{n−1} = QH_min + S_{n−1}。
- 复合曲线（x = 自高温端起累计换热量，y = T*）：
  热复合曲线 x = QH_min + hot_above(T*)，冷复合曲线 x = cold_above(T*)（均含边界点负荷）；
  两曲线水平间距恒等于 H(T*) ≥ 0，夹点处相切；重叠段 = 最大热回收量；
  左端冷曲线超出部分 = QH_min（热公用工程），右端热曲线超出部分 = QC_min（冷公用工程）。
- 热回收量 R = cold_total − QH_min = hot_total − QC_min（两者恒等，代码内做闭合校验）。
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

_TOL = 1e-6


def _f(v, d=None):
    try:
        if v is None:
            return d
        x = float(v)
        if math.isnan(x) or math.isinf(x):
            return d
        return x
    except Exception:
        return d


# ---------------------------------------------------------------------------
# 目的㶲效率（收益㶲 / 代价㶲）—— 文献口径，按单元类型计算；参考区间取工程经验值
# ---------------------------------------------------------------------------
# 注意：与报告 KPI 的「总㶲效率」ε = E_P / E_F 不同。总㶲效率的分子分母都包含大量「过路」
# 物料的化学㶲（对物理分离为主的流程几乎不变），数值天然接近 100%；文献常引用的
# 「精馏塔 5–30%、压缩机 70–85%、全流程 40–65%」是收益㶲/代价㶲口径。
_PURPOSE_REF = {
    "Compressor": (70.0, 85.0), "Pump": (70.0, 85.0), "Turbine": (70.0, 85.0),
    "RadFrac": (5.0, 30.0), "DSTWU": (5.0, 30.0), "Distl": (5.0, 30.0), "Extract": (5.0, 30.0),
    "SimpleHeatExchanger": (60.0, 85.0), "HeatExchanger": (60.0, 85.0), "HeatX": (60.0, 85.0),
}


def _purpose_efficiency(conns: dict, comps: dict, terms: list, T0: float = 298.15) -> list:
    """按单元类型计算「目的㶲效率 = 收益㶲 / 代价㶲」（%）。

    口径（工程文献常用，与 KPI 的总㶲效率 E_P/E_F 区分）：
      - 压缩机 / 泵：收益 = 物流㶲升 ΣE_out−ΣE_in；代价 = 轴功输入（含机械损失）
      - 透平（或按焓差判为膨胀机的 Compr）：收益 = 输出功；代价 = 物流㶲降
      - 精馏塔（有再沸热㶲输入）：收益 = 物流㶲增（分离㶲）；代价 = 再沸热㶲输入；无热输入的吸收塔不适用
      - 换热器：两股流按端口配对，收益 = 冷侧物流㶲升，代价 = 热侧物流㶲降
      - 单股加热/冷却器：加热 → 物流㶲升 / 热㶲输入；冷却 → 热㶲输出 / 物流㶲降
        （未指定公用工程的换热器按可逆换热建模：热㶲 = 物流㶲变，目的㶲效率按构造≈100%，
          属模型口径而非真实传热温差损失，basis 里注明）
    """
    ctype = {}
    for k, v in (comps or {}).items():
        if isinstance(v, dict):
            # parsed.json 形式 {type: {name: {...}}} 或 {name: {...}}（含 type 字段）
            if "type" in v or "inl" in v:
                ctype[k] = str(v.get("type") or v.get("_type") or "?")
            else:
                for nm in v:
                    ctype[nm] = k
        else:
            # ean.components 形式 {name: Component 对象}
            ctype[k] = type(v).__name__
    if not ctype:
        return []
    term_names = {str(t.get("connection")) for t in (terms or []) if isinstance(t, dict)}

    def _E(c):
        v = c.get("E")
        if v is None:
            v = c.get("energy_flow")
        return float(v or 0.0) / 1000.0  # W → kW

    mi, mo = {}, {}
    mats = []
    for cn, c in (conns or {}).items():
        if not isinstance(c, dict) or (c.get("kind") or "material") != "material":
            continue
        e = _E(c)
        tg, sc = c.get("target_component"), c.get("source_component")
        if tg in ctype:
            mi[tg] = mi.get(tg, 0.0) + e
        if sc in ctype:
            mo[sc] = mo.get(sc, 0.0) + e
        mats.append((cn, c, e))
    wi, wo = {}, {}
    for cn, c in (conns or {}).items():
        if not isinstance(c, dict) or c.get("kind") != "power" or str(cn) in term_names:
            continue
        e = _E(c)
        tg, sc = c.get("target_component"), c.get("source_component")
        # 内部功连接（如 电机→压缩机、泵电机→泵）也要计入：按目标/源分别归入功入/功出
        if tg in ctype:
            wi[tg] = wi.get(tg, 0.0) + e
        if sc in ctype:
            wo[sc] = wo.get(sc, 0.0) + e
    hi, ho = {}, {}
    for t in (terms or []):
        if not isinstance(t, dict):
            continue
        b = str(t.get("block") or "")
        e = float(t.get("exergy_kW") or 0.0)
        if str(t.get("direction")) == "in":
            hi[b] = hi.get(b, 0.0) + e
        else:
            ho[b] = ho.get(b, 0.0) + e

    rows = []
    for nm, t in ctype.items():
        dmat = mo.get(nm, 0.0) - mi.get(nm, 0.0)
        eta = None
        basis = ""
        benefit = cost = None
        no_range = False   # True：耗散部件 / 低温 / 可逆建模 → 不做参考区间判定
        if t in ("Compressor", "Pump", "Turbine"):
            w_in, w_out = wi.get(nm, 0.0), wo.get(nm, 0.0)
            if w_in > 0.01 and dmat > 0:
                eta = dmat / w_in * 100.0
                basis = "ΔE_物流 / 轴功输入"
                benefit, cost = dmat, w_in
            elif w_out > 0.01 and dmat < 0:
                eta = w_out / (-dmat) * 100.0
                basis = "输出功 / ΔE_物流(降)"
                benefit, cost = w_out, -dmat
        elif t in ("RadFrac", "DSTWU", "Distl", "Extract"):
            q = hi.get(nm, 0.0)
            qc_ = ho.get(nm, 0.0)
            cold_cost = abs(qc_) if qc_ < -0.01 else 0.0   # 冷凝器低于环境温度 → 冷量㶲也是代价
            cost_tot = max(0.0, q) + cold_cost
            if cost_tot > 0.01 and dmat > 0:
                eta = dmat / cost_tot * 100.0
                basis = ("ΔE_物流(分离㶲) / (再沸热㶲 + 冷凝冷量㶲)" if cold_cost > 0.01
                         else "ΔE_物流(分离㶲) / 再沸热㶲输入")
                benefit, cost = dmat, cost_tot
        elif t in ("HeatExchanger", "HeatX"):
            ins = [x for x in mats if x[1].get("target_component") == nm]
            outs = [x for x in mats if x[1].get("source_component") == nm]
            pairs = []
            if len(ins) == 1 and len(outs) == 1:
                pairs = [(ins[0], outs[0])]
            elif len(ins) > 1 and len(ins) == len(outs):
                used = set()
                okp = True
                for ci in ins:
                    tc = ci[1].get("target_connector")
                    cand = [co for co in outs if co[1].get("source_connector") == tc and id(co) not in used]
                    if tc is None or len(cand) != 1:
                        okp = False
                        break
                    pairs.append((ci, cand[0]))
                    used.add(id(cand[0]))
                if not okp:
                    pairs = []
            gain = loss = 0.0
            temps = []
            for ci, co in pairs:
                dE = co[2] - ci[2]
                if dE > 0:
                    gain += dE
                else:
                    loss += -dE
                for cc in (ci[1], co[1]):
                    try:
                        if cc.get("T") is not None:
                            temps.append(float(cc["T"]))
                    except Exception:
                        pass
            subamb = bool(temps) and max(temps) < T0 - 1e-6
            if gain > 0.01 and loss > 0.01:
                eta = gain / loss * 100.0
                basis = ("低温（全低于环境温度）：冷量㶲升 / 冷量㶲降" if subamb
                         else "冷侧物流㶲升 / 热侧物流㶲降")
                benefit, cost = gain, loss
                if subamb:
                    no_range = True
        elif t == "SimpleHeatExchanger":
            hi_v, ho_v = hi.get(nm, 0.0), ho.get(nm, 0.0)
            _tm = [x for x in (terms or []) if isinstance(x, dict) and str(x.get("block") or "") == nm]
            _has_util = any(str(x.get("utility") or "").strip() for x in _tm)
            if hi_v > 0.01 and dmat > 0:
                eta = dmat / hi_v * 100.0
                basis = "ΔE_物流(升) / 热㶲输入"
                benefit, cost = dmat, hi_v
            elif ho_v > 0.01 and dmat < 0:
                eta = ho_v / (-dmat) * 100.0
                basis = "热㶲输出 / ΔE_物流(降)"
                benefit, cost = ho_v, -dmat
                if _has_util:
                    no_range = True
                    basis += "；冷却水/公用工程排热（耗散部件，不套用 60–85% 区间）"
            elif ho_v < -0.01 and dmat > 0:
                # 低温冷却器（制冷）：冷量㶲输入 |ho| 为代价，物流冷量㶲升 dmat 为收益
                eta = dmat / abs(ho_v) * 100.0
                benefit, cost = dmat, abs(ho_v)
                basis = "低于环境温度（制冷/冷却）：ΔE_物流(升) / |冷量㶲输入|（不套用常规区间）"
                no_range = True
            elif hi_v < -0.01 and dmat < 0:
                # 低温加热器（复温）：物流释放冷量㶲 |dmat| 为代价，输出冷量㶲 |hi| 为收益
                eta = abs(hi_v) / abs(dmat) * 100.0
                benefit, cost = abs(hi_v), abs(dmat)
                basis = "低于环境温度（复温/冷量回收）：|冷量㶲输出| / |ΔE_物流(降)|（不套用常规区间）"
                no_range = True
            if eta is not None and eta >= 99.5:
                # 未指定公用工程的单股换热器按可逆换热建模（热㶲 = 物流热㶲变），≈100% 属模型口径
                basis += "；未指定公用工程按可逆换热建模（≈100%，不含真实传热温差损失）"
                no_range = True
        if eta is None:
            continue
        ref = _PURPOSE_REF.get(t)
        in_range = None
        if ref is not None and not no_range:
            in_range = bool(ref[0] - 1e-9 <= eta <= ref[1] + 1e-9)
        rows.append({
            "component": nm, "type": t,
            "eta_pct": round(eta, 2),
            "benefit_kW": round(benefit, 2) if benefit is not None else None,
            "cost_kW": round(cost, 2) if cost is not None else None,
            "basis": basis,
            "ref_low_pct": ref[0] if ref else None,
            "ref_high_pct": ref[1] if ref else None,
            "no_range": no_range,
            "in_range": in_range,
        })
    rows.sort(key=lambda r: (r["type"], r["component"]))
    return rows


def _prep_streams(streams, dt: float):
    """规范化流股并按 ΔTmin 平移到移位温位。返回 (hot, cold)。"""
    hot, cold = [], []
    for s in streams or []:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or s.get("unit") or "")
        kind = str(s.get("kind") or "").strip().lower()
        Ts = _f(s.get("Ts"))
        Tt = _f(s.get("Tt"))
        Q = _f(s.get("Q") if s.get("Q") is not None else s.get("Q_kW"))
        if Q is None:
            Q = _f(s.get("Q_kW"))
        if Ts is None or Tt is None or Q is None:
            continue
        Q = abs(Q)
        if Q <= 1e-9:
            continue
        if kind == "hot":
            if Ts < Tt:
                Ts, Tt = Tt, Ts
            if Ts - Tt <= _TOL:
                # 等温放热（冷凝/等温冷却）：Q 全部记在温位点 T* = T − ΔTmin/2
                hot.append({"name": name, "kind": "hot", "Ts": round(Ts, 4), "Tt": round(Tt, 4),
                            "Q": round(Q, 3), "CP": 0.0, "iso": True,
                            "Ts_s": Ts - dt / 2.0, "Tt_s": Ts - dt / 2.0})
            else:
                hot.append({"name": name, "kind": "hot", "Ts": round(Ts, 4), "Tt": round(Tt, 4),
                            "Q": round(Q, 3), "CP": round(Q / (Ts - Tt), 6), "iso": False,
                            "Ts_s": Ts - dt / 2.0, "Tt_s": Tt - dt / 2.0})
        elif kind == "cold":
            if Tt < Ts:
                Ts, Tt = Tt, Ts
            if Tt - Ts <= _TOL:
                # 等温吸热（再沸/蒸发）：T* = T + ΔTmin/2
                cold.append({"name": name, "kind": "cold", "Ts": round(Ts, 4), "Tt": round(Tt, 4),
                             "Q": round(Q, 3), "CP": 0.0, "iso": True,
                             "Ts_s": Ts + dt / 2.0, "Tt_s": Ts + dt / 2.0})
            else:
                cold.append({"name": name, "kind": "cold", "Ts": round(Ts, 4), "Tt": round(Tt, 4),
                             "Q": round(Q, 3), "CP": round(Q / (Tt - Ts), 6), "iso": False,
                             "Ts_s": Ts + dt / 2.0, "Tt_s": Tt + dt / 2.0})
    return hot, cold


def compute_pinch(streams: list, dtmin: float = 10.0) -> dict:
    """问题表算法 + 复合曲线 + 总复合曲线。返回可直接 JSON 化的字典。"""
    dt = float(dtmin)
    hot, cold = _prep_streams(streams, dt)
    out = {
        "dtmin": dt, "streams": hot + cold, "hot_streams": hot, "cold_streams": cold,
        "ok": bool(hot or cold), "boundaries": [], "intervals": [], "problem_table": [],
        "cascade_kW": [], "hot_composite": [], "cold_composite": [], "grand_composite": [],
        "QH_min": 0.0, "QC_min": 0.0, "heat_recovery": 0.0, "heat_recovery_ratio": None,
        "pinch_shifted": [], "pinch_hot": [], "pinch_cold": [],
        "pinch_hot_main": None, "pinch_cold_main": None, "pinch_shifted_main": None,
        "hot_total": round(sum(h["Q"] for h in hot), 3),
        "cold_total": round(sum(c["Q"] for c in cold), 3),
        "checks": {},
    }
    if not hot and not cold:
        return out

    # ---- 边界（移位温位，降序去重）----
    raw = []
    for s in hot + cold:
        raw.append(s["Ts_s"])
        raw.append(s["Tt_s"])
    T: list[float] = []
    for t in sorted(raw, reverse=True):
        if not T or abs(t - T[-1]) > _TOL:
            T.append(round(float(t), 6))
    n = len(T)

    # ---- 等温流股 → 边界点负荷 ----
    pt_h = [0.0] * n
    pt_c = [0.0] * n

    def _bidx(tstar):
        j = min(range(n), key=lambda k: abs(T[k] - tstar))
        return j if abs(T[j] - tstar) <= 1e-4 else None

    for s in hot:
        if s["iso"]:
            j = _bidx(s["Ts_s"])
            if j is not None:
                pt_h[j] += s["Q"]
    for s in cold:
        if s["iso"]:
            j = _bidx(s["Ts_s"])
            if j is not None:
                pt_c[j] += s["Q"]

    # ---- 区间热负荷 ----
    int_raw = []
    for k in range(n - 1):
        top, bot = T[k], T[k + 1]
        h_load = 0.0
        c_load = 0.0
        if top - bot > 1e-9:
            for s in hot:
                if s["iso"]:
                    continue
                hi, lo = max(s["Ts_s"], s["Tt_s"]), min(s["Ts_s"], s["Tt_s"])
                ov = min(hi, top) - max(lo, bot)
                if ov > 0.0:
                    h_load += s["CP"] * ov
            for s in cold:
                if s["iso"]:
                    continue
                hi, lo = max(s["Ts_s"], s["Tt_s"]), min(s["Ts_s"], s["Tt_s"])
                ov = min(hi, top) - max(lo, bot)
                if ov > 0.0:
                    c_load += s["CP"] * ov
        int_raw.append({"t_top": top, "t_bot": bot, "hot": h_load, "cold": c_load,
                        "net": h_load - c_load, "pt_h": pt_h[k], "pt_c": pt_c[k],
                        "pt_net": pt_h[k] - pt_c[k]})

    # ---- 热量级联（含边界点负荷）----
    S = []
    acc_int = 0.0
    acc_pt = 0.0
    for k in range(n):
        acc_pt += pt_h[k] - pt_c[k]
        S.append(acc_int + acc_pt)
        if k < n - 1:
            acc_int += int_raw[k]["net"]
    pmin = min(S)
    qh = max(0.0, -pmin)
    H = [qh + s for s in S]           # 穿过边界 T[k] 向下的热流（H_0 = QH + point_net[0]）
    qc = H[-1]
    hot_total = sum(h["Q"] for h in hot)
    cold_total = sum(c["Q"] for c in cold)
    # 全局能量平衡校验：QH + hot_total = QC + cold_total
    bal_res = qh + hot_total - qc - cold_total
    # 热回收：冷侧总需求 − 热公用工程 = 热侧总放热 − 冷公用工程
    rec_c = cold_total - qh
    rec_h = hot_total - qc
    recovery = max(0.0, min(rec_c, rec_h))

    # ---- 夹点（H_k ≈ 0 的边界）----
    ptol = max(1e-6, 1e-7 * max(1.0, qh, hot_total, cold_total))
    pinch_ts = []
    for k in range(n):
        if abs(H[k]) <= ptol:
            if not pinch_ts or abs(T[k] - pinch_ts[-1]) > 1e-4:
                pinch_ts.append(T[k])

    # ---- 自高温端累加（含边界点负荷）----
    hot_before, hot_after, cold_before, cold_after = [], [], [], []
    ah = ac = 0.0
    for k in range(n):
        hot_before.append(ah)
        cold_before.append(ac)
        ah += pt_h[k]
        ac += pt_c[k]
        hot_after.append(ah)
        cold_after.append(ac)
        if k < n - 1:
            ah += int_raw[k]["hot"]
            ac += int_raw[k]["cold"]

    # 热复合曲线 x = QH_min + hot_above；冷复合曲线 x = cold_above（间距 = 级联热流 H）
    # 曲线只画在各侧流股实际存在的温位范围内（不外延到无该侧流股的温区）
    def _crange(lo_t, hi_t):
        return [k for k in range(n) if lo_t - 1e-6 <= T[k] <= hi_t + 1e-6]

    hc = []
    if hot:
        ks = _crange(min(s["Tt_s"] for s in hot), max(s["Ts_s"] for s in hot))
        if ks:
            k0, k1 = ks[0], ks[-1]
            hc.append((round(qh + hot_before[k0], 4), round(T[k0], 3)))
            for k in range(k0, k1 + 1):
                if pt_h[k] > 1e-9:
                    hc.append((round(qh + hot_after[k], 4), round(T[k], 3)))
                if k < k1:
                    hc.append((round(qh + hot_before[k + 1], 4), round(T[k + 1], 3)))
    cc = []
    if cold:
        ks = _crange(min(s["Ts_s"] for s in cold), max(s["Tt_s"] for s in cold))
        if ks:
            k0, k1 = ks[0], ks[-1]
            cc.append((round(cold_before[k0], 4), round(T[k0], 3)))
            for k in range(k0, k1 + 1):
                if pt_c[k] > 1e-9:
                    cc.append((round(cold_after[k], 4), round(T[k], 3)))
                if k < k1:
                    cc.append((round(cold_before[k + 1], 4), round(T[k + 1], 3)))

    # 总复合曲线 GCC：x = 级联热流 H，y = T*；起点 (QH_min, T[0]) 为最高温位上方的热公用工程
    gcc = [(round(qh, 4), round(T[0], 3))] + [(round(H[k], 4), round(T[k], 3)) for k in range(n)]

    # ---- 问题表（区间行 + 边界级联行）----
    ptab = []
    for k in range(n - 1):
        it = int_raw[k]
        ptab.append({
            "t_top": round(it["t_top"], 3), "t_bot": round(it["t_bot"], 3),
            "hot_kW": round(it["hot"], 4), "cold_kW": round(it["cold"], 4),
            "net_kW": round(it["net"], 4),
            "point_in_kW": round(it["pt_h"], 4), "point_out_kW": round(it["pt_c"], 4),
            "cascade_in_kW": round(H[k], 4), "cascade_out_kW": round(H[k + 1], 4),
            "pinch": bool(abs(H[k]) <= ptol or abs(H[k + 1]) <= ptol),
        })
    bnd = []
    for k in range(n):
        bnd.append({
            "T_shifted": round(T[k], 3),
            "T_hot_side": round(T[k] + dt / 2.0, 3),
            "T_cold_side": round(T[k] - dt / 2.0, 3),
            "hot_point_kW": round(pt_h[k], 4), "cold_point_kW": round(pt_c[k], 4),
            "cascade_kW": round(H[k], 4),
            "pinch": bool(abs(H[k]) <= ptol),
        })

    # ---- 自检：曲线间距 = 级联热流 ----
    gap_err = 0.0
    for k in range(n):
        gap = (cold_after[k]) - (qh + hot_after[k])
        gap_err = max(gap_err, abs(gap + H[k]))
    out.update({
        "boundaries": bnd,
        "intervals": [{"t_top": round(it["t_top"], 3), "t_bot": round(it["t_bot"], 3),
                       "hot_kW": round(it["hot"], 4), "cold_kW": round(it["cold"], 4),
                       "net_kW": round(it["net"], 4)} for it in int_raw],
        "problem_table": ptab,
        "cascade_kW": [round(v, 4) for v in H],
        "hot_composite": hc,
        "cold_composite": cc,
        "grand_composite": gcc,
        "QH_min": round(qh, 3), "QC_min": round(qc, 3),
        "heat_recovery": round(recovery, 3),
        "heat_recovery_ratio": (round(recovery / min(hot_total, cold_total), 5)
                                if min(hot_total, cold_total) > 1e-9 else None),
        "pinch_shifted": [round(t, 3) for t in pinch_ts],
        "pinch_hot": [round(t + dt / 2.0, 3) for t in pinch_ts],
        "pinch_cold": [round(t - dt / 2.0, 3) for t in pinch_ts],
        "pinch_shifted_main": round(pinch_ts[0], 3) if pinch_ts else None,
        "pinch_hot_main": round(pinch_ts[0] + dt / 2.0, 3) if pinch_ts else None,
        "pinch_cold_main": round(pinch_ts[0] - dt / 2.0, 3) if pinch_ts else None,
        "checks": {
            "global_balance_residual_kW": round(bal_res, 4),
            "hot_total_kW": round(hot_total, 3), "cold_total_kW": round(cold_total, 3),
            "recovery_from_cold_side_kW": round(rec_c, 4),
            "recovery_from_hot_side_kW": round(rec_h, 4),
            "composite_gap_residual_kW": round(gap_err, 5),
            "n_pinch_points": len(pinch_ts),
            "cascade_nonnegative": bool(all(h >= -1e-6 for h in H)),
        },
    })
    return out


def pinch_sweep(streams: list, dt_values=None, dtmin_default: float = 10.0) -> list:
    """ΔTmin 灵敏度扫描：不同最小传热温差下的公用工程目标与最大热回收量。"""
    vals = [2.0, 5.0, 7.5, 10.0, 12.5, 15.0, 20.0, 25.0, 30.0, 35.0, 40.0]
    try:
        vals.append(float(dtmin_default))
    except Exception:
        pass
    if dt_values:
        vals.extend(float(x) for x in dt_values)
    ds = sorted(set(round(v, 3) for v in vals if v > 0))
    rows = []
    for d in ds:
        p = compute_pinch(streams, d)
        rows.append({
            "dtmin": d,
            "QH_min": p.get("QH_min"),
            "QC_min": p.get("QC_min"),
            "heat_recovery": p.get("heat_recovery"),
            "heat_recovery_ratio": p.get("heat_recovery_ratio"),
            "pinch_hot_main": p.get("pinch_hot_main"),
            "pinch_cold_main": p.get("pinch_cold_main"),
            "n_pinch_points": len(p.get("pinch_shifted") or []),
        })
    return rows


def _pinch_pngs(job: Path, pin: dict, sweep: list | None = None) -> list:
    made: list = []
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import rcParams
        import chartstyle as cs

        cs.apply_style(rcParams)
        job = Path(job)
        dt_val = _f(pin.get("dtmin"))
        dt_str = f"{dt_val:g}" if dt_val is not None else "—"

        # 1) 复合曲线
        hc = pin.get("hot_composite") or []
        cc = pin.get("cold_composite") or []
        if len(hc) > 1 or len(cc) > 1:
            fig, ax = plt.subplots(figsize=(8.6, 5.4), dpi=cs.DEFAULT_DPI)
            rec = _f(pin.get("heat_recovery"), 0.0) or 0.0
            qh = _f(pin.get("QH_min"), 0.0) or 0.0
            qc = _f(pin.get("QC_min"), 0.0) or 0.0

            hc_x = [p[0] for p in hc]
            hc_y = [p[1] for p in hc]
            cc_x = [p[0] for p in cc]
            cc_y = [p[1] for p in cc]
            all_x = hc_x + cc_x
            all_y = hc_y + cc_y
            xmin, xmax = min(all_x), max(all_x)
            ymin, ymax = min(all_y), max(all_y)
            xspan = max(xmax - xmin, 1.0)
            yspan = max(ymax - ymin, 1.0)

            if rec > 1e-6 and len(cc) > 1:
                # 重叠段（可回收热量）：[QH_min, QH_min + recovery]（冷复合曲线从 QH_min 起向右）
                ax.axvspan(qh, qh + rec, color=cs.PALETTE["amber_fill"], alpha=0.82, lw=0, zorder=0)
            if len(hc) > 1:
                ax.plot(hc_x, hc_y, color=cs.PALETTE["red"], lw=2.2, zorder=3,
                        label="热复合曲线 HCC（放热）")
            if len(cc) > 1:
                ax.plot(cc_x, cc_y, color=cs.PALETTE["navy"], lw=2.2, zorder=3,
                        label="冷复合曲线 CCC（吸热）")

            # 扩展比例尺，在曲线上方专设净空带放置热回收双箭头，避免遮挡曲线
            ax.set_xlim(xmin - 0.05 * xspan, xmax + 0.08 * xspan)
            ax.set_ylim(ymin - 0.09 * yspan, ymax + 0.18 * yspan)
            cs.style_axes(ax, grid_axis="both", minor_ticks=True)

            y_arr = ymax + 0.068 * yspan
            if rec > 1e-6:
                ax.vlines([qh, qh + rec], ymin, y_arr, colors=cs.PALETTE["amber"],
                          linestyles=":", lw=0.75, alpha=0.65, zorder=1)
                ax.annotate("", xy=(qh, y_arr), xytext=(qh + rec, y_arr),
                            arrowprops=dict(arrowstyle="<->", color=cs.PALETTE["amber_ink"], lw=1.25), zorder=5)
                ax.text(qh + rec / 2.0, y_arr + 0.018 * yspan, f"最大热回收 $R = {rec:,.1f}$ kW",
                        ha="center", va="bottom", fontsize=8.8, color=cs.PALETTE["amber_ink"],
                        bbox=dict(boxstyle="round,pad=0.18", fc="white", ec="none", alpha=0.88), zorder=6)

            ax.set_xlabel("累计换热量 $Q$ [kW]（自高温端起，热/冷复合曲线水平间距 = 级联热流）",
                          fontsize=9.6, color=cs.PALETTE["label"], labelpad=6)
            ax.set_ylabel(r"移位温位 $T^*$ [$^\circ\mathrm{C}$]",
                          fontsize=9.8, color=cs.PALETTE["label"], labelpad=6)
            ax.set_title(
                f"复合曲线（$\\Delta T_{{\\min}} = {dt_str}$ K）："
                f"$Q_{{\\mathrm{{H}},\\min}} = {qh:,.1f}$ kW，$Q_{{\\mathrm{{C}},\\min}} = {qc:,.1f}$ kW，$R = {rec:,.1f}$ kW",
                fontsize=11.0, fontweight="bold", color=cs.PALETTE["ink"], pad=26,
            )
            ax.legend(fontsize=8.8, frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=2)

            # 夹点线与防重叠标注（先 tight_layout 冻结真实像素坐标系，同时避开曲线与上方热回收双箭头）
            pts = pin.get("pinch_shifted") or []
            for t in pts:
                ax.axhline(t, color=cs.PALETTE["muted"], ls="--", lw=0.85, alpha=0.8, zorder=1)
            fig.tight_layout()
            if pts:
                t0 = _f(pts[0])
                th0 = _f((pin.get("pinch_hot") or [None])[0]) if pin.get("pinch_hot") else None
                tc0 = _f((pin.get("pinch_cold") or [None])[0]) if pin.get("pinch_cold") else None
                if t0 is not None:
                    ref_pts = hc if len(hc) > 1 else cc
                    nearest = min(ref_pts, key=lambda p: abs(p[1] - t0))
                    x_pin = nearest[0]
                    ax.scatter([x_pin], [t0], s=44, fc="white", ec=cs.PALETTE["ink"], lw=1.4, zorder=6)
                    if th0 is not None and tc0 is not None:
                        lbl_p = f"夹点 $T^* = {t0:.1f}\\,^\\circ\\mathrm{{C}}$（热 {th0:.1f} / 冷 {tc0:.1f} °C）"
                    else:
                        lbl_p = f"夹点 $T^* = {t0:.1f}\\,^\\circ\\mathrm{{C}}$"
                    try:
                        fig.canvas.draw()
                    except Exception:
                        pass
                    avoid_c = cs.sample_curve_boxes(ax, hc_x, hc_y, pad_px=6.0) + cs.sample_curve_boxes(ax, cc_x, cc_y, pad_px=6.0)
                    if rec > 1e-6:
                        try:
                            p1 = ax.transData.transform((qh, y_arr))
                            p2 = ax.transData.transform((qh + rec, y_arr + 0.08 * yspan))
                            pmid = ax.transData.transform((qh + rec / 2.0, y_arr + 0.04 * yspan))
                            avoid_c.append((
                                min(p1[0], p2[0], pmid[0] - 95.0) - 16.0,
                                min(p1[1], p2[1]) - 8.0,
                                max(p1[0], p2[0], pmid[0] + 95.0) + 16.0,
                                max(p1[1], p2[1]) + 18.0,
                            ))
                        except Exception:
                            pass
                    cs.place_labels(ax, fig, [(x_pin, t0, lbl_p, cs.PALETTE["ink"])],
                                    fontsize=8.4, avoid_boxes=avoid_c)

            fig.savefig(str(job / "composite.png"), dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
            plt.close(fig)
            made.append("composite.png")

        # 2) 总复合曲线 GCC
        g = pin.get("grand_composite") or []
        if len(g) > 1:
            fig, ax = plt.subplots(figsize=(8.0, 5.2), dpi=cs.DEFAULT_DPI)
            xs = [p[0] for p in g]
            ys = [p[1] for p in g]
            xmax = max(xs) if xs else 1.0
            xspan = max(xmax, 1.0)
            ymin, ymax = min(ys), max(ys)
            yspan = max(ymax - ymin, 1.0)

            ax.fill_betweenx(ys, 0, xs, color=cs.PALETTE["navy_fill"], alpha=0.85, lw=0, zorder=1)
            ax.plot(xs, ys, color=cs.PALETTE["navy"], lw=2.1, zorder=3)
            for t in pin.get("pinch_shifted") or []:
                ax.axhline(t, color=cs.PALETTE["muted"], ls="--", lw=0.85, alpha=0.8, zorder=2)
            ax.axvline(0, color=cs.PALETTE["spine"], lw=0.9, zorder=2)

            ax.set_xlim(-0.06 * xspan, xmax + 0.30 * xspan)
            ax.set_ylim(ymin - 0.12 * yspan, ymax + 0.14 * yspan)
            cs.style_axes(ax, grid_axis="both", minor_ticks=True)

            ax.set_xlabel(r"级联热流 $H$ [kW]（顶端 $Q_{\mathrm{H},\min} \rightarrow$ 底端 $Q_{\mathrm{C},\min}$）",
                          fontsize=9.6, color=cs.PALETTE["label"], labelpad=6)
            ax.set_ylabel(r"移位温位 $T^*$ [$^\circ\mathrm{C}$]",
                          fontsize=9.8, color=cs.PALETTE["label"], labelpad=6)
            ax.set_title(f"总复合曲线 GCC（$\\Delta T_{{\\min}} = {dt_str}$ K）",
                         fontsize=11.4, fontweight="bold", color=cs.PALETTE["ink"], pad=12)
            fig.tight_layout()

            gcc_items = []
            if xs[0] > 1e-6:
                ax.scatter([xs[0]], [ys[0]], s=36, c=cs.PALETTE["red"], edgecolors="white", lw=0.9, zorder=5)
                gcc_items.append((xs[0], ys[0], f"$Q_{{\\mathrm{{H}},\\min}} = {xs[0]:,.1f}$ kW", cs.PALETTE["red"]))
            t_pin = _f(pin.get("pinch_shifted_main"))
            if t_pin is not None:
                ax.scatter([0.0], [t_pin], s=44, fc="white", ec=cs.PALETTE["ink"], lw=1.4, zorder=6)
                gcc_items.append((0.0, t_pin, f"夹点 $T^* = {t_pin:.1f}\\,^\\circ\\mathrm{{C}}$", cs.PALETTE["ink"]))
            if xs[-1] > 1e-6:
                ax.scatter([xs[-1]], [ys[-1]], s=36, c=cs.PALETTE["navy"], edgecolors="white", lw=0.9, zorder=5)
                gcc_items.append((xs[-1], ys[-1], f"$Q_{{\\mathrm{{C}},\\min}} = {xs[-1]:,.1f}$ kW", cs.PALETTE["navy"]))
            if gcc_items:
                try:
                    fig.canvas.draw()
                except Exception:
                    pass
                cs.place_labels(ax, fig, gcc_items, fontsize=8.6,
                                avoid_boxes=cs.sample_curve_boxes(ax, xs, ys, pad_px=6.0))

            fig.savefig(str(job / "gcc.png"), dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
            plt.close(fig)
            made.append("gcc.png")

        # 3) ΔTmin 灵敏度
        sw = [r for r in (sweep or []) if r.get("QH_min") is not None]
        if len(sw) > 1:
            fig, ax = plt.subplots(figsize=(8.4, 5.0), dpi=cs.DEFAULT_DPI)
            dx = [r["dtmin"] for r in sw]
            y_qh = [r["QH_min"] for r in sw]
            y_qc = [r["QC_min"] for r in sw]
            y_rec = [r["heat_recovery"] for r in sw]
            ax.plot(dx, y_qh, color=cs.PALETTE["red"], lw=2.1, marker="o", ms=4.2,
                    markeredgecolor="white", markeredgewidth=0.6,
                    label=r"最小热公用工程 $Q_{\mathrm{H},\min}$", zorder=3)
            ax.plot(dx, y_qc, color=cs.PALETTE["navy"], lw=2.0, marker="s", ms=4.0, ls="--",
                    markeredgecolor="white", markeredgewidth=0.6,
                    label=r"最小冷公用工程 $Q_{\mathrm{C},\min}$", zorder=3)
            ax.plot(dx, y_rec, color=cs.PALETTE["green"], lw=2.1, marker="^", ms=4.4, ls="-.",
                    markeredgecolor="white", markeredgewidth=0.6,
                    label=r"最大热回收量 $R$", zorder=3)

            all_sy = [v for v in (y_qh + y_qc + y_rec) if v is not None]
            sy_min, sy_max = (min(all_sy), max(all_sy)) if all_sy else (0.0, 1.0)
            sy_span = max(sy_max - sy_min, 1.0)
            sx_span = max(max(dx) - min(dx), 1.0)
            ax.set_xlim(min(dx) - 0.06 * sx_span, max(dx) + 0.06 * sx_span)
            y_lo = max(0.0, sy_min - 0.06 * sy_span) if sy_min >= 0 else (sy_min - 0.08 * sy_span)
            y_hi = sy_max + 0.18 * sy_span
            ax.set_ylim(y_lo, y_hi)
            cs.style_axes(ax, grid_axis="both", minor_ticks=True)

            d0 = _f(pin.get("dtmin"))
            if d0 is not None:
                ax.axvline(d0, color=cs.PALETTE["muted"], ls=":", lw=1.15, zorder=2)
                on_left = d0 <= (min(dx) + max(dx)) / 2.0
                ax.annotate(
                    f"当前 $\\Delta T_{{\\min}} = {d0:g}$ K",
                    xy=(d0, y_hi - 0.05 * (y_hi - y_lo)),
                    xytext=(6 if on_left else -6, 0),
                    textcoords="offset points",
                    ha="left" if on_left else "right",
                    va="top",
                    fontsize=8.6,
                    color=cs.PALETTE["ink"],
                    bbox=dict(boxstyle="round,pad=0.22", fc="white", ec=cs.PALETTE["grid"], lw=0.6, alpha=0.92),
                    zorder=5,
                )
            ax.set_xlabel(r"最小传热温差 $\Delta T_{\min}$ [K]", fontsize=9.8, color=cs.PALETTE["label"], labelpad=6)
            ax.set_ylabel("热负荷 [kW]", fontsize=9.8, color=cs.PALETTE["label"], labelpad=6)
            ax.set_title(r"$\Delta T_{\min}$ 灵敏度分析：公用工程目标与最大热回收量",
                         fontsize=11.4, fontweight="bold", color=cs.PALETTE["ink"], pad=26)
            ax.legend(fontsize=8.8, frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=3)
            fig.tight_layout()
            fig.savefig(str(job / "dtmin_sweep.png"), dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
            plt.close(fig)
            made.append("dtmin_sweep.png")
    except Exception:
        pass
    return made


def _pinch_metrics(metrics: dict, pin: dict) -> None:
    """把夹点目标写进能量指标（供页面/Word/Excel 统一读取）。"""
    qh = _f(pin.get("QH_min"), 0.0)
    qc = _f(pin.get("QC_min"), 0.0)
    rec = _f(pin.get("heat_recovery"), 0.0)
    hot_cur = _f(metrics.get("hot_utility_kW"), 0.0) or 0.0
    cold_cur = _f(metrics.get("cold_utility_kW"), 0.0) or 0.0
    metrics.update({
        "pinch_dtmin_K": pin.get("dtmin"),
        "pinch_QH_min_kW": round(qh, 2),
        "pinch_QC_min_kW": round(qc, 2),
        "pinch_heat_recovery_kW": round(rec, 2),
        "pinch_heat_recovery_ratio_pct": (round(100.0 * float(pin.get("heat_recovery_ratio")), 2)
                                          if pin.get("heat_recovery_ratio") is not None else None),
        "pinch_hot_C": pin.get("pinch_hot_main"),
        "pinch_cold_C": pin.get("pinch_cold_main"),
        "hot_utility_saving_kW": round(max(0.0, hot_cur - qh), 2),
        "cold_utility_saving_kW": round(max(0.0, cold_cur - qc), 2),
    })


def _fm(v, d=1):
    x = _f(v)
    return "—" if x is None else f"{x:,.{d}f}"


def build_diagnosis(out: dict) -> dict:
    """规则化自动诊断与优化建议（数据驱动、无需 AI）：写入 out['diagnosis']，返回该字典。

    规则覆盖：第一定律闭合、夹点目标与夹点温位、热回收潜力 / 温位不匹配提温幅度、
    直接换热温位匹配候选、ΔTmin 灵敏度、公用工程结构与能质系数 φ、单位产品能耗、
    夹点流股与公用工程汇总对账、低于环境温度的冷却需求（制冷）识别。
    """
    met = out.get("metrics") or {}
    pin = out.get("pinch") or {}
    sw = out.get("sweep") or []
    esum = out.get("energy_summary") or {}
    pst = out.get("pinch_streams") or []
    items: list = []

    def add(level, title, detail):
        items.append({"level": level, "title": str(title), "detail": str(detail)})

    dt = _f(pin.get("dtmin"), 10.0) or 10.0
    hot_total = _f(pin.get("hot_total"), 0.0) or 0.0
    cold_total = _f(pin.get("cold_total"), 0.0) or 0.0
    qh = _f(pin.get("QH_min"), 0.0) or 0.0
    qc = _f(pin.get("QC_min"), 0.0) or 0.0
    rec = _f(pin.get("heat_recovery"), 0.0) or 0.0
    ratio = _f(pin.get("heat_recovery_ratio"))
    hot_util = _f(esum.get("hot_utility_total_kW"), _f(met.get("hot_utility_kW"), 0.0)) or 0.0
    cold_util = _f(esum.get("cold_utility_total_kW"), _f(met.get("cold_utility_kW"), 0.0)) or 0.0
    internal = _f(esum.get("internal_recovery_total_kW"), _f(met.get("internal_recovery_kW"), 0.0)) or 0.0
    tol = max(1.0, 0.005 * max(1.0, hot_util, cold_util, cold_total, hot_total))

    # ---- 1) 第一定律闭合（热 + 功 − 机械/电机损失）----
    res = _f(met.get("energy_closure_residual_kW"))
    rel = _f(met.get("energy_closure_residual_rel"))
    if res is not None and rel is not None:
        qnet = _f(met.get("net_heat_kW"), 0.0) or 0.0
        wnet = _f(met.get("net_work_in_kW"), 0.0) or 0.0
        mloss = _f(met.get("mechanical_loss_total_kW"), 0.0) or 0.0
        dh = _f(met.get("stream_enthalpy_change_kW"), 0.0) or 0.0
        has_w = any(_f(met.get(k)) is not None for k in ("net_work_in_kW", "work_in_total_kW", "work_out_total_kW"))
        w_txt = (f" + 净功 W_net = {wnet:,.2f} kW（功入 {_fm(met.get('work_in_total_kW'), 2)} − 功出 {_fm(met.get('work_out_total_kW'), 2)}）"
                 if has_w else "")
        l_txt = (f" − 机械/电机损失 {mloss:,.2f} kW" if mloss > 0.05 else "")
        bal = qnet + wnet - mloss
        if abs(rel) <= 0.01:
            add("ok", "第一定律能量闭合通过（热 + 功）",
                f"净供热 Q_net = {qnet:,.2f} kW{w_txt}{l_txt}，Q_net + W_net{(' − 机械损失') if mloss > 0.05 else ''} = "
                f"{bal:,.2f} kW 与进出料焓变 ΔH = {dh:,.2f} kW 之差（闭合残差）= {res:+.3f} kW（相对 {100.0 * rel:.3f}%），"
                f"在 1% 阈值内；能量汇总与物流焓一致。")
        else:
            add("warn", "第一定律能量闭合偏差偏大",
                f"闭合残差 {res:+.2f} kW（相对 {100.0 * rel:.2f}%）超过 1% 阈值：Q_net = {qnet:,.2f} kW{w_txt}{l_txt}、"
                f"ΔH = {dh:,.2f} kW；请核查公用工程热负荷项、Aspen 能量流/散热项、轴功连接或缺失的进/出料焓。")

    # ---- 1b) 㶲改进潜力（IP）----
    _ed = _f(met.get("exergy_destruction_kW"))
    _eps = _f(met.get("exergy_eff_pct"))
    if _ed is not None and _eps is not None:
        _ip = _f(met.get("improvement_potential_kW"))
        if _ip is None:
            _ip = max(0.0, _ed * (1.0 - _eps / 100.0))
        _spec = _f(met.get("exergy_destruction_MJ_per_t"))
        add("info", "㶲改进潜力（IP）",
            f"系统㶲损 E_D = {_ed:,.1f} kW，㶲效率 ε = {_eps:.2f}%；按 IP = E_D×(1−ε) 估算，理论上最多还能减少约 {_ip:,.1f} kW 的㶲损"
            + (f"，对应单位产品㶲损 {_spec:,.0f} MJ/t" if _spec is not None else "")
            + "。IP 只是粗略上界（未区分可避免/不可避免、内生/外生）；部件级拆分见报告页「先进㶲」模块。"
            + "注意：这里的 ε 是总㶲效率（含过路化学㶲），对 ε≈99% 的分离流程会把 IP 压得很小，"
            + "优化优先级建议以 E_D 排序与「目的㶲效率」为准。")

    # ---- 1c) 㶲效率口径说明 + 目的㶲效率（参考口径）----
    pe = out.get("purpose_efficiency") or []
    _bd = out.get("exergy_breakdown") or {}
    _ef = _f(((_bd.get("E_F") or {}) if isinstance(_bd, dict) else {}).get("total_kW"))
    if _eps is not None:
        _edtxt = f"，E_D/E_F = {100.0 * _ed / _ef:.2f}%" if (_ed is not None and _ef) else ""
        add("info", "㶲效率口径说明（为什么 KPI 的 ε 很高）",
            f"KPI 的 ε = E_P / E_F = {_eps:.2f}% 是「总㶲效率（保留率）」：分子分母都包含大量过路物料的化学㶲"
            f"（只经过流程、化学㶲几乎不变）{_edtxt}，所以对以物理分离/换热为主的流程天然接近 100%。"
            f"文献常引用的参考区间（精馏塔 5–30%、压缩机 70–85%、换热器 60–85%、全流程 40–65%）是"
            f"「目的㶲效率 = 收益㶲 / 代价㶲」口径，与本 KPI 定义不同，不能直接对比；"
            f"判断过程好坏应看 E_D 的绝对值与部件分布（见下方「目的㶲效率」与㶲损表）。")
    if pe:
        groups: dict = {}
        for r in pe:
            groups.setdefault(r["type"], []).append(r)
        parts = []
        n_in = n_out = 0
        for t, rs in groups.items():
            lo, hi = rs[0].get("ref_low_pct"), rs[0].get("ref_high_pct")
            has_applicable = any(not r.get("no_range") for r in rs)
            items_txt = "、".join(f"{r['component']} {r['eta_pct']:.1f}%" for r in rs[:8])
            if len(rs) > 8:
                items_txt += f" 等 {len(rs)} 个"
            rng = f"（参考 {lo:g}–{hi:g}%）" if (has_applicable and lo is not None and hi is not None) else ""
            parts.append(f"{t}{rng}：{items_txt}")
            for r in rs:
                if r.get("in_range") is True:
                    n_in += 1
                elif r.get("in_range") is False:
                    n_out += 1
        add("info", "目的㶲效率（收益㶲 / 代价㶲，与文献区间对照）",
            "按单元类型计算：压缩机/泵 = 物流㶲升 / 轴功输入；精馏塔 = 物流㶲增（分离㶲）/ 再沸热㶲输入；"
            "换热器 = 冷侧物流㶲升 / 热侧物流㶲降；单股加热/冷却器 = 物流㶲变 / 热㶲输入(出)。"
            + "；".join(parts) + "。"
            + (f"在参考区间内 {n_in} 个、区间外 {n_out} 个；" if (n_in + n_out) else "")
            + "区间外不等于算错（设备规模/工艺条件不同会偏离），仅作量级参考。"
            + "无热输入的吸收塔等不适用目的㶲效率，看 E_D 即可；"
            + "未指定公用工程的单股换热器按可逆换热建模（热㶲 = 物流㶲变），其目的㶲效率≈100% 属模型口径、不含真实传热温差损失。")

    # ---- 2) 夹点目标 ----
    matches: list = []
    if not pst:
        add("warn", "夹点分析缺少工艺流股",
            "未能从换热器物流或热负荷项提取到热/冷流股，夹点分析不可用；请检查模型是否包含换热单元/公用工程热项。")
    else:
        if pin.get("pinch_shifted"):
            pts_txt = "；夹点温位 " + "、".join(
                f"T* = {float(t):.2f} °C（热侧 {float(pin['pinch_hot'][i]):.2f} / 冷侧 {float(pin['pinch_cold'][i]):.2f} °C）"
                for i, t in enumerate(pin["pinch_shifted"])
                if i < len(pin.get("pinch_hot") or []) and i < len(pin.get("pinch_cold") or []))
        else:
            pts_txt = "；未出现级联热流为 0 的内部夹点（可能为单侧流股或夹点位于端部）"
        n_hot = sum(1 for x in pst if x.get("kind") == "hot")
        n_cold = sum(1 for x in pst if x.get("kind") == "cold")
        add("info", f"夹点目标（ΔTmin = {dt:g} K）",
            f"共提取热流股 {n_hot} 条、冷流股 {n_cold} 条（换热器物流取真实进出口焓差，其余热负荷项按等温流股记在工艺温位）。"
            f"最小热公用工程 QH_min = {qh:,.2f} kW，最小冷公用工程 QC_min = {qc:,.2f} kW，最大热回收量 R = {rec:,.2f} kW"
            + (f"（占热流股总放热 {100.0 * float(ratio):.1f}%）" if ratio is not None else "")
            + f"；热流股总放热 {hot_total:,.2f} kW、冷流股总吸热 {cold_total:,.2f} kW{pts_txt}。")

        hot_s = sorted([x for x in pst if x.get("kind") == "hot"], key=lambda x: -(_f(x.get("Ts"), 0.0) or 0.0))
        cold_s = sorted([x for x in pst if x.get("kind") == "cold"], key=lambda x: -(_f(x.get("Q_kW"), 0.0) or 0.0))

        # ---- 3) 热回收潜力 / 温位不匹配诊断 ----
        hot_sav = _f(met.get("hot_utility_saving_kW"), 0.0) or 0.0
        cold_sav = _f(met.get("cold_utility_saving_kW"), 0.0) or 0.0
        thr = max(1.0, 0.001 * min(hot_total, cold_total) if min(hot_total, cold_total) > 0 else 1.0)
        matches = []
        if rec > thr and hot_util <= tol and cold_util <= tol:
            qh_t = _f(met.get("pinch_QH_min_kW"), _f(pin.get("QH_min"), 0.0))
            qc_t = _f(met.get("pinch_QC_min_kW"), _f(pin.get("QC_min"), 0.0))
            add("info", f"夹点目标：工艺内部可回收 {rec:,.1f} kW（无外部公用工程）",
                f"模型没有外部热/冷公用工程，全部为工艺间换热（热流股总放热 {hot_total:,.1f} kW = 冷流股总吸热 {cold_total:,.1f} kW）。"
                f"按 ΔTmin = {dt:g} K 的夹点目标，最多可回收 {rec:,.1f} kW；尚有 QH_min = {_fm(qh_t, 2)} kW / "
                f"QC_min = {_fm(qc_t, 2)} kW 的热量需跨越夹点传热——若流程含热泵/制冷循环（如冷凝器↔蒸发器），"
                f"这正是提温/降温所必需的净外供与外排热量，可据此评估循环温升是否合理、能否降低温升或改用直接换热。")
            for c in cold_s:
                cts, ctt = _f(c.get("Ts"), 0.0) or 0.0, _f(c.get("Tt"), 0.0) or 0.0
                cq = _f(c.get("Q_kW"), 0.0) or 0.0
                for h in hot_s:
                    hts, htt = _f(h.get("Ts"), 0.0) or 0.0, _f(h.get("Tt"), 0.0) or 0.0
                    if hts - cts >= dt - 1e-6:
                        mode = ("可满足全部温位" if hts - ctt >= dt - 1e-6
                                else "可预热（达到目标温位仍需更高温位热源）")
                        matches.append({
                            "cold": c.get("name"), "hot": h.get("name"),
                            "cold_range_C": [round(min(cts, ctt), 2), round(max(cts, ctt), 2)],
                            "hot_range_C": [round(min(htt, hts), 2), round(max(htt, hts), 2)],
                            "mode": mode, "cold_Q_kW": round(cq, 2),
                            "cold_block": c.get("block"), "hot_block": h.get("block"),
                        })
                        break
            if matches:
                mtxt = "；".join(
                    f"{m['cold']}（{m['cold_range_C'][0]:.1f}→{m['cold_range_C'][1]:.1f} °C）← {m['hot']}"
                    f"（{m['hot_range_C'][0]:.1f}→{m['hot_range_C'][1]:.1f} °C，{m['mode']}）" for m in matches[:6])
                add("action", "温位匹配建议（直接换热候选）",
                    "按「热流股 Ts − 冷流股 Ts ≥ ΔTmin」筛选的候选组合：" + mtxt +
                    "。仅按温位可行性筛选，实际换热网络还需核算热负荷匹配、换热面积、压降与可操作性。")
        elif rec > thr:
            add("action", f"热集成可回收余热 {rec:,.1f} kW",
                f"按 ΔTmin = {dt:g} K 的夹点目标，相对当前公用工程（热 {hot_util:,.1f} kW / 冷 {cold_util:,.1f} kW）"
                f"理论节约上限：热公用工程 {hot_sav:,.1f} kW、冷公用工程 {cold_sav:,.1f} kW。"
                f"下一步可按下方温位匹配候选布置换热网络，并按夹点规则（避免跨越夹点传热）校核。")
            for c in cold_s:
                cts, ctt = _f(c.get("Ts"), 0.0) or 0.0, _f(c.get("Tt"), 0.0) or 0.0
                cq = _f(c.get("Q_kW"), 0.0) or 0.0
                for h in hot_s:
                    hts, htt = _f(h.get("Ts"), 0.0) or 0.0, _f(h.get("Tt"), 0.0) or 0.0
                    if hts - cts >= dt - 1e-6:
                        mode = ("可满足全部温位" if hts - ctt >= dt - 1e-6
                                else "可预热（达到目标温位仍需更高温位热源）")
                        matches.append({
                            "cold": c.get("name"), "hot": h.get("name"),
                            "cold_range_C": [round(min(cts, ctt), 2), round(max(cts, ctt), 2)],
                            "hot_range_C": [round(min(htt, hts), 2), round(max(htt, hts), 2)],
                            "mode": mode, "cold_Q_kW": round(cq, 2),
                            "cold_block": c.get("block"), "hot_block": h.get("block"),
                        })
                        break
            if matches:
                mtxt = "；".join(
                    f"{m['cold']}（{m['cold_range_C'][0]:.1f}→{m['cold_range_C'][1]:.1f} °C）← {m['hot']}"
                    f"（{m['hot_range_C'][0]:.1f}→{m['hot_range_C'][1]:.1f} °C，{m['mode']}）" for m in matches[:6])
                add("action", "温位匹配建议（直接换热候选）",
                    "按「热流股 Ts − 冷流股 Ts ≥ ΔTmin」筛选的候选组合：" + mtxt +
                    "。仅按温位可行性筛选，实际换热网络还需核算热负荷匹配、换热面积、压降与可操作性。")
        else:
            hot_max = max([(_f(x.get("Ts"), -1e9) or -1e9) for x in hot_s], default=None) if hot_s else None
            cold_min = min([min(_f(x.get("Ts"), 1e9) or 1e9, _f(x.get("Tt"), 1e9) or 1e9) for x in cold_s], default=None) if cold_s else None
            if hot_max is not None and cold_min is not None and hot_max < cold_min:
                lift = cold_min + dt - hot_max
                add("action", "温位不匹配：工艺余热无法直接用于用热需求",
                    f"热流股最高温位 {hot_max:.2f} °C，低于冷流股最低用热温位 {cold_min:.2f} °C"
                    f"（按 ΔTmin = {dt:g} K，热侧至少需达到 {cold_min + dt:.2f} °C），直接换热最大热回收量为 0。"
                    f"若用热泵 / MVR 提温利用余热，最小提温幅度约 {lift:.1f} K；"
                    f"其他方向：降低用热温位（如降低再沸温度或蒸汽品级）、优化换热网络，或与相邻工段做跨过程热集成。")
            else:
                add("info", "未发现可回收余热（按当前 ΔTmin）",
                    f"热流股与冷流股在 ΔTmin = {dt:g} K 下无可回收的温位重叠，或余热已由内部能量流回收"
                    f"（内部热回收 {internal:,.1f} kW）。")

    # ---- 4) ΔTmin 灵敏度 ----
    if len(sw) >= 2:
        def _at(tgt):
            return min(sw, key=lambda r: abs((_f(r.get("dtmin"), 0.0) or 0.0) - tgt))
        r5, r10, r20 = _at(5.0), _at(10.0), _at(20.0)
        Rs = [_f(r.get("heat_recovery"), 0.0) or 0.0 for r in sw]
        thr_r = max(1e-6, 0.001 * max(1.0, min(hot_total, cold_total) if min(hot_total, cold_total) > 0 else 1.0))
        base_r = min(sw, key=lambda r: abs((_f(r.get("dtmin"), 0.0) or 0.0) - dt))
        base_R = _f(base_r.get("heat_recovery"), 0.0) or 0.0
        better = [r for r in sw if ((_f(r.get("heat_recovery"), 0.0) or 0.0) - base_R) > thr_r]
        if not better:
            add("info", "ΔTmin 灵敏度：目标对 ΔTmin 不敏感",
                f"ΔTmin 在 {_f(sw[0].get('dtmin'), 0):g}–{_f(sw[-1].get('dtmin'), 0):g} K 范围内，"
                f"QH_min 恒为 {_fm(qh, 2)} kW、最大热回收量恒为 {_fm(rec, 2)} kW——"
                f"限制因素是用热/余热温位不匹配或内部已回收，而非最小传热温差。")
        else:
            best = max(better, key=lambda r: (_f(r.get("heat_recovery"), 0.0) or 0.0))
            bdt = _f(best.get("dtmin"), 0.0) or 0.0
            bR = _f(best.get("heat_recovery"), 0.0) or 0.0
            bqh = _f(best.get("QH_min"), 0.0) or 0.0
            crit = max((_f(r.get("dtmin"), 0.0) or 0.0) for r in better)
            # 比临界值更大的相邻扫描点（目标回到当前值）
            nxt = [(_f(r.get("dtmin"), 0.0) or 0.0) for r in sw if (_f(r.get("dtmin"), 0.0) or 0.0) > crit + 1e-9]
            nxt_txt = f"ΔTmin ≥ {min(nxt):g} K 时目标维持当前值（QH_min {_fm(qh, 2)} kW、R {_fm(rec, 2)} kW）" if nxt else ""
            add("action", "ΔTmin 灵敏度与权衡",
                f"当 ΔTmin 降至 {crit:g} K 及以下时，最大热回收量高于当前值：ΔTmin={bdt:g} K 时 "
                f"QH_min {_fm(qh, 2)}→{_fm(bqh, 2)} kW（{bqh - qh:+,.2f} kW）、"
                f"最大热回收量 {_fm(rec, 2)}→{_fm(bR, 2)} kW（{bR - rec:+,.2f} kW）"
                + (f"；{nxt_txt}。" if nxt_txt else "。")
                + "更小的 ΔTmin 可回收更多余热，但换热面积与投资上升，需结合经济性选定设计 ΔTmin。")

    # ---- 5) 公用工程结构与能质 ----
    us = out.get("utility_summary") or []
    if us:
        us_ext = [u for u in us if not u.get("internal")]
        ins = sorted([u for u in us_ext if u.get("direction") == "in"], key=lambda u: -(_f(u.get("duty_kW"), 0.0) or 0.0))
        outs = sorted([u for u in us_ext if u.get("direction") == "out"], key=lambda u: -(_f(u.get("duty_kW"), 0.0) or 0.0))

        def _fu(u):
            q = _f(u.get("duty_kW"), 0.0) or 0.0
            e = _f(u.get("exergy_kW"), 0.0) or 0.0
            phi = (e / q) if q > 0 else None
            return (f"{u.get('utility') or '未指定'}（{q:,.1f} kW，热㶲 {e:,.1f} kW"
                    + (f"，φ={phi:.3f}" if phi is not None else "") + "）")

        parts = []
        if ins:
            parts.append("热入项 " + "、".join(_fu(u) for u in ins[:3]))
        if outs:
            parts.append("热出项 " + "、".join(_fu(u) for u in outs[:3]))
        if parts:
            _int_txt = (f"；另有内部热回收 {internal:,.1f} kW，不列作公用工程" if internal > 0.5 else "")
            add("info", "公用工程结构与能质",
                "；".join(parts) + _int_txt + "。φ = 热㶲/热量 = 1 − T0/T：温位越高 φ 越大，同样热负荷可转化的㶲越多；"
                "φ 为负表示换热温位低于环境温度（热㶲流向相反，等价于冷量㶲输入）。"
                "未指定公用工程的换热器按工艺物流对数平均温位（可逆换热）折算热㶲，其与真实公用工程的传热温差㶲损"
                "需在 Aspen 中指定 UTILITY_ID 后自动计入。")

    # ---- 6) 单位产品能耗 ----
    pm = _f(met.get("product_mass_t_per_h"))
    if pm and pm > 0:
        kwh_t = hot_util / pm
        kwh_c = cold_util / pm
        tgt = qh / pm
        saving_t = max(0.0, kwh_t - tgt)
        add("info", "单位产品能耗",
            f"产品产量 {pm:,.3f} t/h；单位产品热公用工程 {kwh_t:,.1f} kWh/t、冷公用工程 {kwh_c:,.1f} kWh/t、"
            f"净热 {(hot_util - cold_util) / pm:+.2f} kWh/t；夹点目标热耗 {tgt:,.1f} kWh/t"
            + (f"（理论可降 {saving_t:,.1f} kWh/t，降幅 {100.0 * saving_t / kwh_t:.1f}%）" if saving_t > 0.05 else "（当前已接近/达到夹点目标）")
            + "。")

    # ---- 7) 夹点流股与公用工程汇总对账 ----
    d1 = cold_total - hot_util
    d2 = hot_total - cold_util
    tol = max(1.0, 0.005 * max(1.0, hot_util, cold_util, cold_total, hot_total))
    rec_ok = bool(abs(d1) <= tol and abs(d2) <= tol)
    explained = bool(internal > 0 and (abs(d1 - internal) <= tol or abs(d2 + internal) <= tol))
    no_util = bool(hot_util <= tol and cold_util <= tol and cold_total > tol and hot_total > tol
                   and abs(cold_total - hot_total) <= tol)
    reconcile = {
        "cold_total_kW": round(cold_total, 2), "hot_total_kW": round(hot_total, 2),
        "hot_utility_kW": round(hot_util, 2), "cold_utility_kW": round(cold_util, 2),
        "internal_recovery_kW": round(internal, 2),
        "cold_total_minus_hot_utility_kW": round(d1, 2),
        "hot_total_minus_cold_utility_kW": round(d2, 2),
        "ok": bool(rec_ok or explained or no_util),
        "explained_by_internal_recovery": explained,
        "all_internal_heat_exchange": no_util,
    }
    if pst:
        if rec_ok:
            add("ok", "夹点流股热量与公用工程汇总一致",
                f"冷流股总吸热 {cold_total:,.1f} kW ≈ 热公用工程 {hot_util:,.1f} kW；热流股总放热 {hot_total:,.1f} kW ≈ "
                f"冷公用工程 {cold_util:,.1f} kW（差 {d1:+,.1f} / {d2:+,.1f} kW，在容差内）。")
        elif explained:
            add("ok", "夹点流股热量与公用工程汇总已对账（差额 = 内部热回收）",
                f"冷流股总吸热 − 热公用工程 = {d1:+,.1f} kW；热流股总放热 − 冷公用工程 = {d2:+,.1f} kW；"
                f"与内部热回收（热回收对/Aspen 能量流，{internal:,.1f} kW）一致：内部已回收的热量不再由外部公用工程提供。")
        elif no_util:
            add("ok", "夹点流股热量与公用工程汇总已对账（全部为工艺间换热）",
                f"模型没有外部热/冷公用工程（热 {hot_util:,.1f} / 冷 {cold_util:,.1f} kW），冷流股总吸热与热流股总放热均为 "
                f"{cold_total:,.1f} kW——全部是工艺物流之间的内部换热（如热泵/制冷循环的冷凝器与蒸发器），"
                f"因此与公用工程汇总的差额就等于这份内部换热量，不是数据缺失。")
        else:
            detail = (f"冷流股总吸热 − 热公用工程 = {d1:+,.1f} kW；热流股总放热 − 冷公用工程 = {d2:+,.1f} kW。")
            detail += "可能原因：多进/多出换热单元按等温流股近似、Aspen 能量流/散热项口径差异，或部分热负荷未形成流股。"
            add("info", "夹点流股总量与公用工程汇总的差异说明", detail)

    # ---- 8) 低于环境温度的冷却需求（制冷）----
    T0C = (_f(met.get("T0_K")) or _f(esum.get("T0_K")) or 298.15) - 273.15
    sub = [x for x in pst if x.get("kind") == "hot"
           and min(_f(x.get("Ts"), 1e9) or 1e9, _f(x.get("Tt"), 1e9) or 1e9) < T0C - 1.0]
    if sub:
        add("action", "存在低于环境温度的冷却需求（需制冷）",
            "、".join(f"{x.get('name')}（{min(_f(x.get('Ts'), 0), _f(x.get('Tt'), 0)):.1f} °C）" for x in sub[:5]) +
            f" 低于环境温度 T0 = {T0C:.1f} °C，需制冷公用工程；其能耗与㶲耗宜按制冷循环单独核算，"
            f"并评估提高冷却温度或余冷回收的可行性。")

    # ---- 9) 夹点计算自检 ----
    chk = pin.get("checks") or {}
    gap = _f(chk.get("composite_gap_residual_kW"), 0.0) or 0.0
    bal = _f(chk.get("global_balance_residual_kW"), 0.0) or 0.0
    if abs(gap) > 0.01 or abs(bal) > 0.05 or chk.get("cascade_nonnegative") is False:
        add("warn", "夹点计算自检未通过",
            f"复合曲线间距残差 {gap:.4f} kW、全局平衡残差 {bal:.4f} kW、级联非负 {chk.get('cascade_nonnegative')}；"
            f"请检查流股温度/热负荷输入。")

    # ---- 10) 部件㶲损为负（模型自洽性告警，超出数值容差的部分）----
    for ne in (out.get("negative_ed") or [])[:8]:
        nm, t, ed = ne.get("component"), ne.get("type"), _f(ne.get("E_D_kW"), 0.0) or 0.0
        pin = [x for x in (ne.get("p_in_bar") or []) if isinstance(x, (int, float)) and x > 0]
        pout = [x for x in (ne.get("p_out_bar") or []) if isinstance(x, (int, float)) and x > 0]
        if str(t) == "Mixer" and pin and pout and max(pout) > max(pin) * 1.02:
            add("warn", f"模型自洽性告警：{nm}（Mixer）㶲损为负（{ed:,.1f} kW）",
                f"出口压力 {max(pout):.2f} bar 高于入口最高压力 {max(pin):.2f} bar：Aspen Mixer 指定了出口压力，"
                f"但混合器不消耗压缩功，压力无代价升高 → 熵产/㶲损为负（违反第二定律）。"
                f"请在 Aspen 中把该 Mixer 出口压力改为入口压力，或在混合后加压缩机，然后重算。")
        else:
            add("warn", f"模型自洽性告警：{nm}（{t}）㶲损为负（{ed:,.1f} kW）",
                "该部件进出物流的焓/熵/压力/热负荷数据不满足第二定律（E_D = T0·S_gen < 0），属模型设定或数据问题，"
                "请核查其压力、温度、热负荷与相态设定。")

    out["diagnosis"] = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "items": items,
        "matches": matches,
        "reconcile": reconcile,
    }
    return out["diagnosis"]


def _stored_dtmin(job: Path, default: float = 10.0) -> float:
    try:
        d = json.loads((Path(job) / "dtmin.json").read_text(encoding="utf-8"))
        v = float(d.get("dtmin", default))
        return v if 0.0 < v <= 200.0 else default
    except Exception:
        return default


def build_energy_analysis(job: Path, ean, boundary: dict, dtmin: float | None = None) -> dict:
    """汇总能量分析数据：物流状态表、夹点分析（默认 ΔTmin=10 K）、ΔTmin 灵敏度、能耗指标与图。

    工艺热/冷流股采集口径（按优先级，避免重复计）：
    1) 单进单出的换热单元（SimpleHeatExchanger / HeatExchanger / HeatX）：由进出口物流的真实 T、h、m
       求 Ts/Tt/Q/CP（真实温位剖面）；
    2) energy_summary.terms 中未被 1) 覆盖的热负荷项（再沸器、冷凝器、无换热器建模的单元散热等）：
       按等温流股处理，温位取该项的 process_temperature_C（塔底/塔顶工艺温度，若 Aspen 输出可得），
       否则取记录温度 temperature_C（公用工程供汽温度等）。
    """
    job = Path(job)
    if dtmin is None:
        dtmin = _stored_dtmin(job, 10.0)
    conns = getattr(ean, "connections", {}) or {}
    comps = getattr(ean, "components", {}) or {}

    # ---- 能量汇总（先读，供热负荷项使用）----
    esum = {}
    try:
        esum = json.loads((job / "energy_summary.json").read_text(encoding="utf-8"))
    except Exception:
        esum = {}
    terms = esum.get("terms") or []

    # ---- 物流状态表 ----
    streams = []
    for nm, c in conns.items():
        if not isinstance(c, dict) or (c.get("kind") or "material") != "material":
            continue
        m = _f(c.get("m"), 0.0) or 0.0
        if m <= 0:
            continue
        T = _f(c.get("T"))
        h = _f(c.get("h"))
        s = _f(c.get("s"))
        p = _f(c.get("p"))
        streams.append({
            "name": nm,
            "m_kg_s": round(m, 5),
            "T_C": round(T - 273.15, 2) if T is not None else None,
            "p_bar": round(p / 1e5, 4) if p is not None else None,
            "h_kJkg": round(h / 1000.0, 2) if h is not None else None,
            "s_kJkgK": round(s / 1000.0, 4) if s is not None else None,
            "vapor": bool((_f(c.get("x"), 0.0) or 0.0) > 0.5),
        })

    # ---- 1) 换热器工艺流股（单进单出按物流；多进多出如 2 进 2 出的换热器按端口配对）----
    pinch_streams: list = []
    covered_blocks: set = set()

    def _pair_exchanger(ins: list, outs: list) -> list:
        """给一个换热单元配 (进, 出) 物流对。单进单出直接配对；多股流按端口号配对。"""
        if len(ins) == 1 and len(outs) == 1:
            return [(ins[0], outs[0])]
        pairs = []
        used = set()
        for ci in ins:
            tc = ci.get("target_connector")
            if tc is None:
                return []
            cand = [co for co in outs if co.get("source_connector") == tc and id(co) not in used]
            if len(cand) != 1:
                return []
            pairs.append((ci, cand[0]))
            used.add(id(cand[0]))
        return pairs if len(used) == len(outs) else []

    for cn, comp in comps.items():
        cname = type(comp).__name__
        if cname not in ("SimpleHeatExchanger", "HeatExchanger", "HeatX"):
            continue
        ins = [c for c in conns.values() if isinstance(c, dict) and (c.get("kind") or "material") == "material"
               and c.get("target_component") == cn and (_f(c.get("m"), 0.0) or 0.0) > 0]
        outs = [c for c in conns.values() if isinstance(c, dict) and (c.get("kind") or "material") == "material"
                and c.get("source_component") == cn and (_f(c.get("m"), 0.0) or 0.0) > 0]
        if not ins or not outs:
            continue
        pairs = _pair_exchanger(ins, outs)
        if not pairs:
            continue
        k = 0
        for ci, co in pairs:
            try:
                Ti = float(ci["T"]) - 273.15
                To = float(co["T"]) - 273.15
                m = float(ci["m"])
                dH_kW = m * (float(co["h"]) - float(ci["h"])) / 1000.0  # 物流吸热为正 → 放热为负
            except Exception:
                continue
            if abs(dH_kW) < 1e-6:
                continue
            iso = abs(To - Ti) < 0.05
            kind = "cold" if dH_kW > 0 else "hot"
            covered_blocks.add(cn)
            k += 1
            nm = cn if len(pairs) == 1 else f"{cn}#{k}"
            _ts = round((Ti + To) / 2.0, 2) if iso else round(Ti, 2)
            _tt = _ts if iso else round(To, 2)
            pinch_streams.append({
                "name": nm, "block": cn, "unit": cn, "kind": kind,
                "Ts": _ts, "Tt": _tt,
                "Q_kW": round(abs(dH_kW), 2),
                "CP_kW_K": (0.0 if iso else round(abs(dH_kW) / abs(To - Ti), 4)),
                "iso": iso, "source": "exchanger",
                "stream_in": ci.get("name"), "stream_out": co.get("name"),
                "utility": "", "mode": "exchanger",
            })

    # ---- 2) 其余热负荷项（等温流股）----
    for t in terms:
        if not isinstance(t, dict):
            continue
        blk = str(t.get("block") or "")
        if blk in covered_blocks:
            continue
        # 若该热负荷项对应的能流连接有一端是已由换热器物流表达的单元（如换热器吸收的反应热、
        # 换热器排出的热流），说明其热量已包含在物流焓差中，跳过以免重复计
        _c = conns.get(str(t.get("connection") or "")) or {}
        if isinstance(_c, dict) and ((_c.get("source_component") in covered_blocks) or
                                     (_c.get("target_component") in covered_blocks)):
            continue
        q = abs(_f(t.get("duty_kW"), 0.0) or 0.0)
        if q <= 1e-9:
            continue
        Tp = _f(t.get("process_temperature_C"))
        if Tp is None:
            Tp = _f(t.get("temperature_C"), 0.0) or 0.0
        direction = str(t.get("direction") or "").lower()
        kind = "cold" if direction == "in" else "hot"
        pinch_streams.append({
            "name": str(t.get("connection") or blk), "block": blk, "unit": blk, "kind": kind,
            "Ts": round(Tp, 2), "Tt": round(Tp, 2), "Q_kW": round(q, 2), "CP_kW_K": 0.0,
            "iso": True, "source": "term",
            "stream_in": None, "stream_out": None,
            "utility": str(t.get("utility") or ""), "mode": str(t.get("mode") or ""),
            "temp_basis": "process" if t.get("process_temperature_C") is not None else "term",
        })
    # 名称去重
    used: dict = {}
    for s in pinch_streams:
        nm = s["name"]
        if nm in used:
            used[nm] += 1
            s["name"] = f"{nm}#{used[nm]}"
        else:
            used[nm] = 0

    # ---- 夹点分析与灵敏度 ----
    pin_streams_for_calc = [{"name": s["name"], "kind": s["kind"], "Ts": s["Ts"], "Tt": s["Tt"], "Q": s["Q_kW"]}
                            for s in pinch_streams]
    pinch = compute_pinch(pin_streams_for_calc, dtmin)
    sweep = pinch_sweep(pin_streams_for_calc, dtmin_default=dtmin)

    # ---- 能量指标 ----
    b = boundary or {}
    prod_m = 0.0
    prod_names: list = []
    ep = b.get("E_P") if isinstance(b.get("E_P"), dict) else {}
    for sign, key in ((1.0, "inputs"), (-1.0, "outputs")):
        for nm in ep.get(key) or []:
            c = conns.get(nm) or {}
            if (c.get("kind") or "material") == "material":
                mm = _f(c.get("m"), 0.0) or 0.0
                prod_m += sign * mm
                if sign > 0:
                    prod_names.append(nm)
    prod_th = prod_m * 3.6  # kg/s → t/h
    hot = _f(esum.get("hot_utility_total_kW"), 0.0) or 0.0
    cold = _f(esum.get("cold_utility_total_kW"), 0.0) or 0.0
    ef = _f(getattr(ean, "E_F", None))
    epv = _f(getattr(ean, "E_P", None))
    edv = _f(getattr(ean, "E_D", None))
    sgen = _f(esum.get("entropy_generation_total_kW_K"))
    metrics = {
        "product_mass_t_per_h": round(prod_th, 4) if prod_th > 0 else None,
        "product_streams": prod_names,
        "hot_utility_kW": round(hot, 2),
        "cold_utility_kW": round(cold, 2),
        "net_heat_kW": round(hot - cold, 2),
        "internal_recovery_kW": round(_f(esum.get("internal_recovery_total_kW"), 0.0) or 0.0, 2),
        "hot_utility_kWh_per_t": round(hot / prod_th, 2) if prod_th > 0 else None,
        "cold_utility_kWh_per_t": round(cold / prod_th, 2) if prod_th > 0 else None,
        "net_heat_kWh_per_t": round((hot - cold) / prod_th, 2) if prod_th > 0 else None,
        "exergy_eff_pct": (round(100.0 * epv / ef, 2) if (ef and epv is not None and ef > 0) else None),
        "exergy_destruction_kW": round(edv / 1000.0, 2) if edv is not None else None,
        "entropy_generation_kW_K": sgen,
        "specific_entropy_generation_kJ_per_t_K": (round(sgen * 3600.0 / prod_th, 2)
                                                   if (sgen is not None and prod_th > 0) else None),
        "energy_closure_residual_kW": esum.get("closure_residual_kW"),
        "energy_closure_residual_rel": esum.get("closure_residual_rel"),
        "stream_enthalpy_change_kW": esum.get("stream_enthalpy_change_kW"),
        "work_in_total_kW": esum.get("work_in_total_kW"),
        "work_out_total_kW": esum.get("work_out_total_kW"),
        "net_work_in_kW": esum.get("net_work_in_kW"),
        "mechanical_loss_total_kW": esum.get("mechanical_loss_total_kW"),
    }
    try:
        _ed = _f(metrics.get("exergy_destruction_kW"))
        _eps = _f(metrics.get("exergy_eff_pct"))
        if _ed is not None and _eps is not None:
            metrics["improvement_potential_kW"] = round(max(0.0, _ed * (1.0 - _eps / 100.0)), 2)
        if _ed is not None and prod_th > 0:
            metrics["exergy_destruction_MJ_per_t"] = round(_ed * 3.6 / prod_th, 1)
    except Exception:
        pass
    _pinch_metrics(metrics, pinch)
    if prod_th > 0:
        metrics["pinch_target_hot_kWh_per_t"] = round((pinch.get("QH_min") or 0.0) / prod_th, 2)
        metrics["pinch_target_cold_kWh_per_t"] = round((pinch.get("QC_min") or 0.0) / prod_th, 2)

    # ---- 公用工程分项 ----
    _MODE_CN = {"reboiler": "再沸热负荷", "condenser": "冷凝热负荷", "heater": "加热热负荷",
                "cooler": "冷却热负荷", "unit heat": "单元散热/吸热", "Aspen 能量流": "Aspen 能量流"}
    util: dict = {}
    for t in terms:
        if not isinstance(t, dict):
            continue
        if str(t.get("direction") or "").lower() == "internal":
            continue  # 热回收对（内部换热）不计入公用工程汇总
        un_raw = str(t.get("utility") or "").strip()
        if un_raw:
            un = un_raw
        else:
            un = _MODE_CN.get(str(t.get("mode") or "").strip(), "热负荷项") + "·" + str(t.get("block") or "")
        _dir = "in" if t.get("direction") == "in" else "out"
        u = util.setdefault((un, _dir), {"utility": un, "duty_kW": 0.0, "exergy_kW": 0.0,
                                         "direction": _dir, "blocks": [], "temps": [], "internal_duty_kW": 0.0})
        u["duty_kW"] += _f(t.get("duty_kW"), 0.0) or 0.0
        u["exergy_kW"] += _f(t.get("exergy_kW"), 0.0) or 0.0
        _cc = conns.get(str(t.get("connection") or "")) or {}
        if isinstance(_cc, dict) and _cc.get("source_component") and _cc.get("target_component"):
            u["internal_duty_kW"] += _f(t.get("duty_kW"), 0.0) or 0.0
        if t.get("block") and t["block"] not in u["blocks"]:
            u["blocks"].append(str(t["block"]))
        tc = _f(t.get("temperature_C"))
        if tc is not None and all(abs(tc - x) > 0.05 for x in u["temps"]):
            u["temps"].append(round(tc, 2))
    utility_summary = []
    for u in util.values():
        u["duty_kW"] = round(u["duty_kW"], 2)
        u["exergy_kW"] = round(u["exergy_kW"], 2)
        u["internal_duty_kW"] = round(u.get("internal_duty_kW", 0.0), 2)
        u["internal"] = bool(u["duty_kW"] > 0 and u["internal_duty_kW"] >= 0.999 * u["duty_kW"] - 1e-6)
        u["exergy_factor"] = round(u["exergy_kW"] / u["duty_kW"], 4) if u["duty_kW"] > 0 else None
        utility_summary.append(u)

    try:
        _t0k = _f(getattr(ean, "Tamb", None))
        if _t0k is not None:
            metrics["T0_K"] = round(float(_t0k), 2)
    except Exception:
        pass
    # 部件 E_D 为负（超出数值容差：相对 E_F 1e-5，至少 0.05 kW）→ 模型自洽性问题，写入诊断
    negative_ed = []
    try:
        for nm, comp in (getattr(ean, "components", {}) or {}).items():
            try:
                ed = float(getattr(comp, "E_D", 0.0) or 0.0) / 1000.0
                efv = float(getattr(comp, "E_F", 0.0) or 0.0) / 1000.0
            except Exception:
                continue
            if ed < -max(0.05, 1e-5 * abs(efv)):
                pin = []
                pout = []
                for c in (getattr(comp, "inl", {}) or {}).values():
                    if isinstance(c, dict) and (c.get("kind") or "material") == "material" and c.get("p"):
                        pin.append(round(float(c["p"]) / 1e5, 3))
                for c in (getattr(comp, "outl", {}) or {}).values():
                    if isinstance(c, dict) and (c.get("kind") or "material") == "material" and c.get("p"):
                        pout.append(round(float(c["p"]) / 1e5, 3))
                negative_ed.append({"component": str(nm), "type": type(comp).__name__,
                                    "E_D_kW": round(ed, 2), "E_F_kW": round(efv, 2),
                                    "p_in_bar": pin, "p_out_bar": pout})
    except Exception:
        negative_ed = []
    try:
        _t0_for_pe = _f(metrics.get("T0_K")) or _f(getattr(ean, "Tamb", None)) or 298.15
        purpose_eff = _purpose_efficiency(conns, comps, terms, float(_t0_for_pe))
    except Exception:
        purpose_eff = []
    out = {
        "kind": "energy_analysis", "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dtmin_K": dtmin, "dtmin_default_K": dtmin,
        "method": {
            "pinch": "移位温位法（Kemp / Linnhoff）：热流股 −ΔTmin/2、冷流股 +ΔTmin/2；问题表热量级联；"
                     "QH_min=max(0,−min S)，QC_min=QH_min+S_last；夹点为级联热流为 0 的温位。",
            "streams": "换热器流股取进出口物流真实温度与焓差（单进单出直接取；2 进 2 出等多股流换热器按端口号配对）；其余热负荷项按等温流股记在工艺温位"
                       "（塔底/塔顶温度，不可得时取公用工程供温）。",
            "composite": "热复合曲线 x=QH_min+hot_above(T*)；冷复合曲线 x=cold_above(T*)；两曲线水平间距=级联热流，重叠=最大热回收。",
            "saving": "公用工程节约 = 当前公用工程负荷 − 夹点目标（理论上限，未计换热网络投资与可行性约束）。",
        },
        "streams": streams,
        "pinch_streams": pinch_streams,
        "process_streams": pinch_streams,
        "pinch": pinch,
        "sweep": sweep,
        "metrics": metrics,
        "utility_summary": utility_summary,
        "energy_summary": esum,
        "exergy_breakdown": getattr(ean, "_system_breakdown", None),
        "negative_ed": negative_ed,
        "purpose_efficiency": purpose_eff,
    }
    try:
        build_diagnosis(out)
    except Exception as e:
        out["diagnosis"] = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "items": [
            {"level": "warn", "title": "自动诊断生成失败", "detail": f"{type(e).__name__}: {e}"}],
            "matches": [], "reconcile": {}}
    (job / "energy_analysis.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    pngs = _pinch_pngs(job, pinch, sweep)
    out["pngs"] = pngs
    try:
        (job / "energy_analysis.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return out


def refresh_pinch(job: Path, dtmin: float) -> dict:
    """按新的 ΔTmin 从 energy_analysis.json 重算夹点（不重跑 Aspen），重绘 composite/gcc/sweep 图并回写。"""
    job = Path(job)
    p = job / "energy_analysis.json"
    try:
        (job / "dtmin.json").write_text(json.dumps({"dtmin": float(dtmin)}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    out = json.loads(p.read_text(encoding="utf-8"))
    streams = out.get("pinch_streams") or out.get("process_streams") or []
    calc_streams = [{"name": s.get("name"), "kind": s.get("kind"), "Ts": s.get("Ts"),
                     "Tt": s.get("Tt"), "Q": s.get("Q_kW") if s.get("Q_kW") is not None else s.get("Q")}
                    for s in streams]
    pin = compute_pinch(calc_streams, float(dtmin))
    sweep = pinch_sweep(calc_streams, dtmin_default=float(dtmin))
    out["dtmin_K"] = float(dtmin)
    out["pinch"] = pin
    out["sweep"] = sweep
    out.setdefault("metrics", {})
    _pinch_metrics(out["metrics"], pin)
    try:
        build_diagnosis(out)
    except Exception:
        pass
    pngs = _pinch_pngs(job, pin, sweep)
    if pngs:
        out["pngs"] = pngs
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out
