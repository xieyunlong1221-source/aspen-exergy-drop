"""高级分析模块（自写；现成开源库中没有可用的先进㶲 / 塔逐级 / 公用工程链实现）。

只做"用户给什么就算什么"的确定性计算，不编默认值：
- advanced_exergy(): 用户填各部件「不可避免㶲损 E_D^UN」「内生㶲损 E_D^EN」→ 算可避免/外生及汇总。
       E_D^AV = E_D − E_D^UN ; E_D^EX = E_D − E_D^EN
- utility_chain(): 公用工程链简化模型（燃料 㶲 → 锅炉 → 管网 → 用热；可选凝结水回热与电耗）。
- stage_profile(): 塔/设备逐级剖面（用户粘贴逐级数据表，计算逐级㶲损与累积曲线）。
"""
from __future__ import annotations

import math


def _num(v):
    if v is None or v == "":
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 1) 先进㶲分析（可避免/不可避免 + 内生/外生）
# --------------------------------------------------------------------------- #
def advanced_exergy(components: list[dict], un_map: dict, en_map: dict) -> dict:
    """components: [{"component": name, "E_D": float}], un_map/en_map: {name: float|None}。

    用户只填能拿到的量（通常来自理想化重算/文献极限）；留空 → 该项不计算。
    """
    rows = []
    tot_d = tot_un = tot_av = tot_en = tot_ex = 0.0
    have_av = have_ex = False
    notes = []
    for c in components:
        name = c.get("component")
        d = _num(c.get("E_D"))
        if not name or d is None:
            continue
        rec = {"component": name, "E_D": d}
        un = _num(un_map.get(name))
        en = _num(en_map.get(name))
        if un is not None:
            av = d - un
            rec["E_D_UN"] = un
            rec["E_D_AV"] = av
            tot_un += un
            tot_av += av
            have_av = True
            if av < -1e-6:
                rec["warn"] = "E_D^UN > E_D，可避免㶲损为负，请核对理想化结果"
        if en is not None:
            ex = d - en
            rec["E_D_EN"] = en
            rec["E_D_EX"] = ex
            tot_en += en
            tot_ex += ex
            have_ex = True
            if ex < -1e-6:
                rec["warn"] = (rec.get("warn", "") + "；E_D^EN > E_D，外生为负，请核对").strip("；")
        rows.append(rec)
        tot_d += d

    if not have_av:
        notes.append("未填任何部件的 E_D^UN（不可避免㶲损）→ 未计算可避免/不可避免分解。")
    if not have_ex:
        notes.append("未填任何部件的 E_D^EN（内生㶲损）→ 未计算内生/外生分解。")
    notes.append("说明：E_D^UN 与 E_D^EN 的数值来自你的理想化/极限化结果（如 η→1、ΔT→0 或行业最佳值），本工具不臆造。")
    notes.append("E_D^AV = E_D − E_D^UN，表示该部件理论上可减少的㶲损；E_D^EX = E_D − E_D^EN，表示由其它部件与系统结构造成的外生部分。")
    return {
        "kind": "advanced_exergy",
        "rows": rows,
        "totals": {
            "E_D": tot_d,
            "E_D_UN": tot_un if have_av else None,
            "E_D_AV": tot_av if have_av else None,
            "E_D_EN": tot_en if have_ex else None,
            "E_D_EX": tot_ex if have_ex else None,
        },
        "notes": notes,
    }


# --------------------------------------------------------------------------- #
# 2) 公用工程链（简化模型：燃料 → 锅炉 → 蒸汽管网 → 用热；可含凝结水回热与电耗）
# --------------------------------------------------------------------------- #
def utility_chain(p: dict) -> dict:
    """输入（用户填）：Q_proc_kW, T_proc_C, T0_C, eta_boiler_pct, phi_fuel,
    pipe_loss_pct(可空=0), Q_ret_kW(凝结水回热，可空), T_ret_C(可空), elec_kW(可空=0)。
    公式：
      Q_need = Q_proc / (1 − pipe_loss)
      Q_boiler = max(Q_need − Q_ret, 0)
      Q_fuel = Q_boiler / eta_boiler
      E_F = phi_fuel·Q_fuel + elec_kW          （电按 100% 㶲）
      E_P = Q_proc·(1 − T0/T_proc)              （Carnot 热㶲）
      E_D,chain = E_F − E_P
      ε_chain = E_P / E_F
    """
    Q_proc = _num(p.get("Q_proc_kW"))
    T_proc_C = _num(p.get("T_proc_C"))
    T0_C = _num(p.get("T0_C"))
    eta = _num(p.get("eta_boiler_pct"))
    phi = _num(p.get("phi_fuel"))
    errs = []
    if Q_proc is None or Q_proc <= 0:
        errs.append("工艺用热量 Q_proc（kW）必须填写且为正")
    if T_proc_C is None:
        errs.append("用热温度 T_proc（°C）必须填写")
    if T0_C is None:
        errs.append("环境温度 T0（°C）必须填写")
    if eta is None or not (0 < eta <= 100):
        errs.append("锅炉热效率 η_boiler（%）必须填写且在 (0,100]")
    if phi is None or phi <= 0:
        errs.append("燃料㶲/能量比 φ_fuel 必须填写且为正（如天然气约 1.03~1.06，按你的燃料取值）")
    if errs:
        return {"kind": "utility_chain", "ok": False, "errors": errs}

    pipe = _num(p.get("pipe_loss_pct")) or 0.0
    Q_ret = _num(p.get("Q_ret_kW")) or 0.0
    elec = _num(p.get("elec_kW")) or 0.0
    T_ret_C = _num(p.get("T_ret_C"))

    T_proc = T_proc_C + 273.15
    T0 = T0_C + 273.15
    if T_proc <= T0:
        return {"kind": "utility_chain", "ok": False,
                "errors": [f"用热温度必须高于环境温度（T_proc={T_proc_C}°C, T0={T0_C}°C）"]}
    if pipe >= 100:
        return {"kind": "utility_chain", "ok": False, "errors": ["管网损失率必须小于 100%"]}

    Q_need = Q_proc / (1.0 - pipe / 100.0)
    Q_boiler = max(Q_need - Q_ret, 0.0)
    Q_fuel = Q_boiler / (eta / 100.0)
    E_F_fuel = phi * Q_fuel
    E_F = E_F_fuel + elec
    E_P = Q_proc * (1.0 - T0 / T_proc)
    E_D = E_F - E_P
    eps = (E_P / E_F * 100.0) if E_F else None

    steps = [
        {"step": "工艺用热（产品侧）", "energy_kW": Q_proc, "exergy_kW": E_P},
        {"step": "管网输送（热损补偿后）", "energy_kW": Q_need, "exergy_kW": None},
        {"step": "凝结水回热抵扣", "energy_kW": Q_ret, "exergy_kW": None},
    ]
    if T_ret_C is not None:
        T_ret = T_ret_C + 273.15
        steps[2]["exergy_kW"] = (Q_ret * (1.0 - T0 / T_ret)) if T_ret > T0 > 0 else None
    steps += [
        {"step": "锅炉燃料（LHV 热量）", "energy_kW": Q_fuel, "exergy_kW": E_F_fuel},
        {"step": "电力（泵/风机）", "energy_kW": elec, "exergy_kW": elec},
    ]

    return {
        "kind": "utility_chain", "ok": True,
        "inputs": {"Q_proc_kW": Q_proc, "T_proc_C": T_proc_C, "T0_C": T0_C, "eta_boiler_pct": eta,
                   "phi_fuel": phi, "pipe_loss_pct": pipe, "Q_ret_kW": Q_ret,
                   "T_ret_C": T_ret_C, "elec_kW": elec},
        "results": {
            "Q_need_kW": Q_need, "Q_boiler_kW": Q_boiler, "Q_fuel_kW": Q_fuel,
            "E_F_fuel_kW": E_F_fuel, "E_F_total_kW": E_F, "E_P_kW": E_P,
            "E_D_chain_kW": E_D, "eta_chain_pct": eps,
            "E_th_factor": 1.0 - T0 / T_proc,
        },
        "steps": steps,
        "notes": [
            "简化链模型：只含燃料→锅炉→管网→用热，电按 100% 㶲；E_D,chain = E_F − E_P。",
            "Q_need = Q_proc/(1−管损%)；Q_boiler = max(Q_need − Q_ret, 0)；Q_fuel = Q_boiler/η_boiler；"
            "E_F = φ_fuel·Q_fuel + 电耗；E_P = Q_proc·(1 − T0/T_proc)。",
            "公式透明可手算复核；未计入锅炉散热/烟气详细项（可并入 η_boiler 或用 Q_ret 项调整）。",
        ],
    }


# --------------------------------------------------------------------------- #
# 3) 逐级剖面（塔/设备内部）
# --------------------------------------------------------------------------- #
def stage_profile(rows: list[dict]) -> dict:
    """用户逐级数据：每行至少 {stage, E_in_kW, E_out_kW}（或填焓熵由用户换算后的㶲）。

    逐级㶲损 E_D,stage = E_in − E_out；输出累积剖面与最大㶲损级。
    """
    recs = []
    errs = []
    for i, r in enumerate(rows, 1):
        st = r.get("stage")
        ein = _num(r.get("E_in_kW"))
        eout = _num(r.get("E_out_kW"))
        try:
            st = int(float(st))
        except Exception:
            errs.append(f"第 {i} 行：级号 stage 非数字")
            continue
        if ein is None or eout is None:
            errs.append(f"第 {i} 行（级 {st}）：E_in / E_out 必须填写")
            continue
        recs.append({"stage": st, "E_in_kW": ein, "E_out_kW": eout, "E_D_kW": ein - eout})
    if errs:
        return {"kind": "stage_profile", "ok": False, "errors": errs[:20]}
    recs.sort(key=lambda x: x["stage"])
    cum = 0.0
    for r in recs:
        cum += r["E_D_kW"]
        r["cum_E_D_kW"] = cum
    tot = sum(r["E_D_kW"] for r in recs)
    worst = max(recs, key=lambda x: x["E_D_kW"]) if recs else None
    return {
        "kind": "stage_profile", "ok": True, "rows": recs,
        "summary": {"stages": len(recs), "E_D_total_kW": tot,
                    "worst_stage": worst["stage"] if worst else None,
                    "worst_E_D_kW": worst["E_D_kW"] if worst else None},
        "notes": [
            "逐级㶲损 E_D,stage = 进入该级各物流㶲 − 离开该级各物流㶲（E_in/E_out 单位 kW）。",
            "E_in / E_out 由你按该级气液两相流量、焓、熵与参考态算出后填入（或从你的逐级㶲表导入）。",
        ],
    }
