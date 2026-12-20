r"""放宽支持：ExerPy from_aspen 未注册的单元（RadFrac、Decanter、Flash2、Sep、…）一律按「黑箱部件」纳入㶲平衡。

黑箱约定（会写进报告「诊断与告警」）：
    E_F（进）= 所有入口物流㶲 + 再沸器/加热热㶲（若有）
    E_P（出）= 所有出口物流㶲 + 冷凝器/冷却热㶲（若有）
    E_D = E_F − E_P，epsilon = E_P / E_F
    热㶲 = |Q|·(1 − T0/T)，T 取 Aspen 输出的 TOP_TEMP / BOTTOM_TEMP；
    热负荷读 \Data\Blocks\<b>\Output\REB_DUTY / COND_DUTY（cal/sec → ×4.184 W）。
    塔内的传质/混合/级间不可逆全部包含在黑箱 E_D 里，不再细分到逐级（逐级剖面另用「高级分析」②）。
"""
from __future__ import annotations

import math

_installed = False
BLACKBOX_CLASS = None
LAST_HEAT_TERMS: list = []


def enrich_shaft_power(data: dict) -> list[str]:
    """为 ExerPy 内置的 Compressor / Pump / Turbine 补显式轴功连接（Aspen 未建轴功流时）。

    原因：ExerPy 的 Compressor/Pump 模型在缺 power 入口时用物流焓差隐式算 P，但系统边界
    （E_F/E_P/E_L 由外部连接求和）没有这笔功 → Σ部件 E_D 与系统 E_D 不闭合（差 = 轴功之和）。
    这里补一条外部 power 连接，使部件模型与边界同时计入轴功。

    - 方向按「物流焓差 ΔH = H_out − H_in」的符号判定（而不是 Aspen 的块类型名）：
      ΔH > 0 → 耗功机械（轴功入，计入 E_F）；ΔH < 0 → 做功机械（轴功出，计入 E_P）。
      Aspen 的 Compr 块把 MODEL_TYPE=COMPRESSOR 的块当膨胀机用时（出口压力低于进口、BRAKE_POWER 为负，
      例如 gatti 模型的 K2：60 bar→30 bar），仍会被解析成 Compressor —— 必须按 ΔH 判向，否则轴功符号相反。
    - 轴端功率优先取 Aspen 输出 BRAKE_POWER（解析结果 component["P"]，已含机械效率）：
      耗功机械 W = |BRAKE_POWER| ＞ |ΔH|（差值为机械损失，计入该部件 E_D）；
      做功机械 W = |BRAKE_POWER| ＜ |ΔH|（差值同样为机械损失）。无 BRAKE_POWER 数据时退回 |ΔH|（气体功率）。
      第一定律闭合校核时会把机械损失单独扣除（见 pipeline.write_energy_summary）。
    """
    notes: list[str] = []
    conns = data.get("connections") or {}
    comps = data.get("components") or {}
    if not isinstance(comps, dict):
        return notes
    has_in, has_out = set(), set()
    for c in conns.values():
        if isinstance(c, dict) and c.get("kind") == "power" and not c.get("_is_heat"):
            if c.get("target_component"):
                has_in.add(c["target_component"])
            if c.get("source_component"):
                has_out.add(c["source_component"])

    def _mh(name, side):
        tot = 0.0
        for c in conns.values():
            if not isinstance(c, dict) or c.get("kind") != "material":
                continue
            if c.get(side) != name:
                continue
            try:
                tot += float(c.get("m") or 0.0) * float(c.get("h") or 0.0)
            except Exception:
                pass
        return tot

    def _mp(name, side):
        """平均压力 [Pa]（按质量流量加权），无数据返回 None。"""
        ps, ms = 0.0, 0.0
        for c in conns.values():
            if not isinstance(c, dict) or c.get("kind") != "material":
                continue
            if c.get(side) != name:
                continue
            try:
                mm = float(c.get("m") or 0.0)
                pp = c.get("p")
                if mm > 0 and pp is not None:
                    ps += mm * float(pp)
                    ms += mm
            except Exception:
                pass
        return (ps / ms) if ms > 0 else None

    for ctype, insts in comps.items():
        if ctype not in ("Compressor", "Pump", "Turbine") or not isinstance(insts, dict):
            continue
        for name, comp in insts.items():
            if not isinstance(comp, dict):
                continue
            dH = _mh(name, "source_component") - _mh(name, "target_component")   # W：物流焓升为正
            try:
                p_asp = abs(float(comp.get("P"))) if comp.get("P") is not None else 0.0
            except Exception:
                p_asp = 0.0
            if abs(dH) <= 1.0 and p_asp <= 1.0:
                continue
            # 判向优先用压差（p_out > p_in → 压缩耗功；p_out < p_in → 膨胀做功），压力相同/缺失时退回 ΔH：
            # 带冷却/等温压缩的压缩机可能出现 H_out ≤ H_in，仅按 ΔH 判向会把耗功误判成做功输出
            p_in, p_out = _mp(name, "target_component"), _mp(name, "source_component")
            dp = (p_out - p_in) if (p_in and p_out and p_in > 0) else 0.0
            if dp > 1e-6:
                is_comp = True
            elif dp < -1e-6:
                is_comp = False
            else:
                is_comp = dH > 0
            gas = abs(dH)
            W = p_asp if p_asp > 1.0 else gas
            loss = abs(W - gas)
            nm = f"{name}_POWER"
            k = 1
            while nm in conns:
                k += 1
                nm = f"{name}_POWER{k}"
            extra = ""
            if is_comp:
                if name in has_in:
                    continue
                _set_power_conn(data, nm, src=None, tgt=name, sconn=None, tconn=1, E_W=W)
                kindtxt = "耗功（计入 E_F）"
                if ctype == "Turbine":
                    extra = "；Aspen 类型为透平但出口压力高于进口，实为耗功机械"
            else:
                if name in has_out:
                    continue
                # 已按类型名误判方向的输入 power 连接（合成或 Aspen 自带，source=None）→ 原位翻转方向
                flipped = False
                for cn, c in list(conns.items()):
                    if (isinstance(c, dict) and c.get("kind") == "power" and not c.get("_is_heat")
                            and c.get("target_component") == name and c.get("source_component") is None):
                        c.update({"source_component": name, "source_connector": 1,
                                  "target_component": None, "target_connector": None,
                                  "energy_flow": float(W), "E": float(W)})
                        notes.append(f"轴功连接 {cn} 方向修正：{name} 出口压力低于进口 / 物流焓差 ΔH={dH/1000:+.1f} kW（做功），"
                                     f"由输入改为输出（计入 E_P），轴端功率 {W/1000:.1f} kW")
                        flipped = True
                        break
                if flipped:
                    continue
                _set_power_conn(data, nm, src=name, tgt=None, sconn=1, tconn=None, E_W=W)
                kindtxt = "做功输出（计入 E_P）"
                if ctype in ("Compressor", "Pump"):
                    extra = "；Aspen 类型为压缩机/泵但出口压力低于进口（物流焓降为负），实为膨胀机"
            _loss_txt = (f"，机械损失 {loss/1000:.1f} kW（轴端−物流焓差，计入本部件 E_D）"
                         if (p_asp > 1.0 and loss > 0.002 * max(gas, 1.0)) else "")
            notes.append(f"补显式轴功连接 {nm}：{name}（{ctype}{extra}）轴端功率 {W/1000:.1f} kW"
                         f"（物流焓差 ΔH={dH/1000:+.1f} kW{_loss_txt}）→ {kindtxt}")
    return notes


def install():
    """安装黑箱：包装 exerpy.analyses._construct_components，给未注册类型挂 BlackBox。"""
    global _installed, BLACKBOX_CLASS
    if _installed:
        return BLACKBOX_CLASS
    import exerpy.analyses as _ea
    from exerpy.components.component import Component, component_registry

    class BlackBox(Component):
        """通用黑箱部件：E_F=所有入口㶲(+热入)，E_P=所有出口㶲(+热出)，E_D=差。"""

        def calc_exergy_balance(self, T0, p0, split_physical_exergy=True):
            def _e(c):
                try:
                    v = c.get("E")
                except Exception:
                    v = None
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    return 0.0
                if isinstance(v, float) and math.isnan(v):
                    return 0.0
                return float(v)

            E_in = sum(_e(c) for c in (getattr(self, "inl", {}) or {}).values())
            E_out = sum(_e(c) for c in (getattr(self, "outl", {}) or {}).values())
            E_in += float(getattr(self, "bb_heat_in_W", 0.0) or 0.0)
            E_out += float(getattr(self, "bb_heat_out_W", 0.0) or 0.0)
            self.E_F = E_in
            self.E_P = E_out
            self.E_D = E_in - E_out
            self.E_L = 0.0
            self.epsilon = (self.E_P / self.E_F) if self.E_F else float("nan")

    orig = _ea._construct_components

    def patched(component_data, connection_data, Tamb):
        unreg = []
        for ctype in list(component_data):
            if component_registry.items.get(ctype) is None:
                component_registry.items[ctype] = BlackBox
                unreg.append(ctype)
        if unreg:
            # 未注册单元的连接没有端口号（None）→ 在 inl/outl dict 里互相覆盖；这里给它们编唯一端口号
            names = set()
            for ctype in unreg:
                insts = component_data.get(ctype)
                if isinstance(insts, dict):
                    names.update(insts.keys())
            counters: dict = {}
            for conn in connection_data.values():
                if not isinstance(conn, dict):
                    continue
                src, tgt = conn.get("source_component"), conn.get("target_component")
                if src in names and conn.get("source_connector") is None:
                    k = counters.get(("s", src), 0)
                    counters[("s", src)] = k + 1
                    conn["source_connector"] = k
                if tgt in names and conn.get("target_connector") is None:
                    k = counters.get(("t", tgt), 0)
                    counters[("t", tgt)] = k + 1
                    conn["target_connector"] = k
        return orig(component_data, connection_data, Tamb)

    _ea._construct_components = patched
    BLACKBOX_CLASS = BlackBox
    _installed = True
    return BlackBox


# --------------------------------------------------------------------------- #
# 读取 Aspen 输出：给黑箱部件（主要 RadFrac）补热㶲项
# --------------------------------------------------------------------------- #
def _to_K(v: float, unit: str) -> float:
    u = (unit or "").strip().lower()
    if u in ("c", "degc"):
        return v + 273.15
    if u in ("f", "degf"):
        return (v - 32.0) * 5.0 / 9.0 + 273.15
    if u in ("r", "degr", "rankine"):
        return v * 5.0 / 9.0
    return v


def _q_W(v: float, unit: str) -> float:
    """热负荷单位 → W（Aspen 输出常见单位：cal/sec、Btu/hr、MMBtu/hr、W、kW、MW、kcal/hr、GJ/hr 等）。"""
    u = (unit or "").strip().lower().replace(" ", "")
    if u in ("w", "j/s", "j/sec", ""):
        return v
    if u in ("kw", "kj/s", "kj/sec"):
        return v * 1000.0
    if u in ("mw", "mj/s", "mj/sec"):
        return v * 1e6
    if u in ("gw", "gj/s", "gj/sec"):
        return v * 1e9
    if u in ("kj/hr", "kj/h"):
        return v * 1000.0 / 3600.0
    if u in ("mj/hr", "mj/h"):
        return v * 1e6 / 3600.0
    if u in ("gj/hr", "gj/h"):
        return v * 1e9 / 3600.0
    if u in ("cal/sec", "cal/s"):
        return v * 4.184
    if u in ("kcal/sec", "kcal/s"):
        return v * 4184.0
    if u in ("cal/hr", "cal/h"):
        return v * 4.184 / 3600.0
    if u in ("kcal/hr", "kcal/h"):
        return v * 4184.0 / 3600.0
    if u in ("mkcal/hr", "mkcal/h"):
        return v * 4.184e6 / 3600.0
    if u in ("mmkcal/hr", "mmkcal/h", "gcal/hr", "gcal/h"):
        return v * 4.184e9 / 3600.0
    if u in ("mmbtu/hr", "mmbtu/h"):
        return v * 1055.056e6 / 3600.0
    if u in ("mmbtu/sec", "mmbtu/s"):
        return v * 1055.056e6
    if u in ("mbtu/hr", "mbtu/h"):
        return v * 1055.056e3 / 3600.0
    if "btu" in u:
        if "/s" in u:
            return v * 1055.056
        return v * 1055.056 / 3600.0
    if "cal" in u:
        return v * 4.184
    return v


# --------------------------------------------------------------------------- #
# 化学㶲（Model II 标准化学㶲 + NRTL 活度系数 @ T0）
# --------------------------------------------------------------------------- #
def _norm_key(s: str) -> str:
    return "".join(ch for ch in str(s).upper() if ch.isalnum())


_ATOMIC = {"H": 1.008, "HE": 4.003, "LI": 6.94, "B": 10.81, "C": 12.011, "N": 14.007, "O": 15.999,
           "F": 18.998, "NE": 20.18, "NA": 22.99, "MG": 24.305, "AL": 26.982, "SI": 28.085,
           "P": 30.974, "S": 32.06, "CL": 35.45, "AR": 39.948, "K": 39.098, "CA": 40.078,
           "TI": 47.867, "V": 50.94, "CR": 52.0, "MN": 54.938, "FE": 55.845, "CO": 58.93,
           "NI": 58.69, "CU": 63.546, "ZN": 65.38, "GA": 69.72, "GE": 72.63, "AS": 74.92,
           "SE": 78.97, "BR": 79.904, "KR": 83.798, "RB": 85.47, "SR": 87.62, "ZR": 91.22,
           "MO": 95.95, "RU": 101.07, "RH": 102.91, "PD": 106.42, "AG": 107.87, "CD": 112.41,
           "IN": 114.82, "SN": 118.71, "SB": 121.76, "I": 126.904, "XE": 131.293, "CS": 132.91,
           "BA": 137.327, "HF": 178.49, "TA": 180.95, "W": 183.84, "PT": 195.08, "AU": 196.97,
           "HG": 200.59, "TL": 204.38, "PB": 207.2, "BI": 208.98, "U": 238.03}


def _formula_mass(formula: str):
    """从 Aspen ANAME（如 C2H4O2-1 / H2O / Ca(OH)2 / SIO2）解析式量 kg/mol；失败 None。"""
    at = _formula_atoms(formula)
    if not at:
        return None
    tot = 0.0
    for el, n in at.items():
        w = _ATOMIC.get(el)
        if w is None:
            return None
        tot += w * n
    return tot / 1000.0 if tot > 0 else None


def _thermo_atoms_mw(name):
    """用 thermo 数据库取 (原子字典, 式量 kg/mol)：对全大写 / 带括号的 Aspen ANAME（SIO2、Ca(OH)2、CO2）更可靠。
    注意 thermo 会把两字母全大写元素名（PB、SN）误认成化合物（B+P、N+S）→ 两字母全大写直接按单质元素处理。"""
    import re as _re
    nm = str(name or "").strip()
    if not nm:
        return None, None
    letters = _re.sub(r"[^A-Za-z]", "", nm)
    # 两字母全大写元素名：thermo 对 PB/SN/SI 会误认成化合物（B+P、N+S、H+I+S）、对 NA/CA/AL 直接失败
    if (letters.isupper() and len(letters) == 2 and _ATOMIC.get(letters) is not None
            and not any(ch.isdigit() for ch in nm)
            and letters in {"PB", "SN", "SI", "NA", "CA", "AL", "MG", "ZN", "MN", "CR",
                            "AG", "AU", "PT", "HG", "TI", "BA", "SR", "LI",
                            "HE", "NE", "AR", "KR", "XE"}):
        return {letters: 1}, _ATOMIC[letters] / 1000.0
    try:
        from thermo.chemical import Chemical
        c = Chemical(nm)
        at = {str(k).upper(): int(v) for k, v in dict(c.atoms).items()}
        return (at or None), (float(c.MW) / 1000.0)   # thermo 的 MW 为 g/mol → kg/mol
    except Exception:
        return None, None


# Model II 参考环境标准化学㶲（kJ/mol，液态，298.15 K）
_STD_ECH_KJ_MOL = {
    "WATER": 0.90, "H2O": 0.90,
    "ETHANOL": 1355.8, "ETOH": 1355.8,
    "ACETICACID": 906.7, "HAC": 906.7,
    "ETHYLACETATE": 2256.9, "ETAC": 2256.9,
}
_MW_KG_MOL = {"WATER": 0.01801528, "H2O": 0.01801528, "ETHANOL": 0.04606844, "ETOH": 0.04606844,
              "ACETICACID": 0.060052, "HAC": 0.060052, "ETHYLACETATE": 0.088106, "ETAC": 0.088106}


def _parse_nrtl_params(bkp_path):
    """从 .bkp 文本解析 NRTL-1 的用户二元参数（aij, aji, bij, bji, alpha_c）。引用数据库的行跳过。"""
    import re

    if not bkp_path:
        return {}
    try:
        text = open(bkp_path, "rb").read().decode("latin-1")
    except Exception:
        return {}
    flat = re.sub(r"\s+", " ", text)
    out = {}
    pos = 0
    while True:
        i = flat.find("PARAMNAME2 = NRTL", pos)
        if i < 0:
            break
        seg = flat[i:i + 900]
        m = re.match(r"PARAMNAME2 = NRTL CID1 = ([A-Za-z0-9\-]+) CID2 = ([A-Za-z0-9\-]+)", seg)
        if m:
            vals = {}
            for k in range(1, 6):
                mm = re.search(rf"UVAL{k} = ([-+0-9.eE]+)", seg[:700])
                if mm:
                    try:
                        vals[k] = float(mm.group(1))
                    except Exception:
                        pass
            if len(vals) == 5:
                out[(m.group(1), m.group(2))] = (vals[1], vals[2], vals[3], vals[4], vals[5])
        nxt = flat.find("PARAMNAME2 = NRTL", i + 10)
        if nxt < 0:
            break
        pos = nxt
    return out


def _nrtl_gammas(x: dict, comps: list, params: dict, T: float) -> dict:
    """NRTL 活度系数（Aspen 式：τij = aij + bij/T，T 为 K；αij = αji = cij；缺参数的二元对按 0 相互作用）。"""
    import math

    n = len(comps)
    idx = {c: i for i, c in enumerate(comps)}
    tau = [[0.0] * n for _ in range(n)]
    alp = [[0.0] * n for _ in range(n)]
    for (c1, c2), (a12, a21, b12, b21, cc) in params.items():
        if c1 in idx and c2 in idx:
            i, j = idx[c1], idx[c2]
            tau[i][j] = a12 + b12 / T
            tau[j][i] = a21 + b21 / T
            alp[i][j] = alp[j][i] = cc
    G = [[(math.exp(-alp[i][j] * tau[i][j]) if i != j else 1.0) for j in range(n)] for i in range(n)]
    xv = [float(x.get(c, 0.0)) for c in comps]
    gam = {}
    for i in range(n):
        d1 = sum(xv[k] * G[k][i] for k in range(n))
        t1 = (sum(xv[j] * tau[j][i] * G[j][i] for j in range(n)) / d1) if d1 else 0.0
        t2 = 0.0
        for j in range(n):
            if j == i:
                continue
            den = sum(xv[k] * G[k][j] for k in range(n))
            if den == 0 or xv[j] == 0.0:
                continue
            sub = sum(xv[m] * tau[m][j] * G[m][j] for m in range(n)) / den
            t2 += xv[j] * G[i][j] / den * (tau[i][j] - sub)
        gam[comps[i]] = math.exp(t1 + t2)
    return gam


# 元素标准化学㶲 b_e（kJ/mol 原子，Szargut 参考环境；C/H/O/N/S 与 Model II 表一致：
# C 410.26、H 118.05（H2 236.1）、O 1.985（O2 3.97）、N 0.36（N2 0.72）、S 609.6（S 菱形））
_ELEMENT_B_E = {
    "C": 410.26, "H": 118.05, "O": 1.985, "N": 0.36, "S": 609.6,
    "F": 233.15, "CL": 61.8, "BR": 50.6, "I": 87.35,
    "LI": 393.0, "NA": 336.6, "K": 366.6, "RB": 388.6, "CS": 404.4,
    "MG": 633.8, "CA": 712.4, "BA": 747.4,
    "AL": 888.4, "SI": 854.6, "B": 628.8, "P": 863.6,
    "TI": 906.9, "V": 721.1, "CR": 544.3, "MN": 482.3, "FE": 376.4,
    "CO": 265.0, "NI": 232.7, "CU": 134.2, "ZN": 339.2, "AG": 70.2,
    "CD": 293.2, "SN": 544.8, "SB": 435.8, "AS": 494.6, "SE": 346.5,
    "MO": 730.3, "W": 827.5, "PB": 232.8, "BI": 274.5, "HG": 115.9,
    "AU": 15.4, "U": 1190.7,
    "HE": 30.37, "NE": 27.19, "AR": 11.69, "KR": 34.36, "XE": 40.33,
}
# 标准态单质摩尔熵（J/(mol·K)，按原子计；用于生成吉布斯能法估算纯组分 e°，仅作诊断核对/回退用）
_S0_EL = {
    "C": 5.740, "H": 130.680 / 2.0, "O": 205.152 / 2.0, "N": 191.609 / 2.0, "S": 32.056,
    "F": 202.79 / 2.0, "CL": 223.081 / 2.0, "BR": 152.21 / 2.0, "I": 116.14 / 2.0,
    "LI": 29.12, "NA": 51.30, "K": 64.68, "RB": 76.78, "CS": 85.23,
    "MG": 32.68, "CA": 41.59, "BA": 62.42, "AL": 28.30, "SI": 18.82, "B": 5.9, "P": 22.8,
    "TI": 30.63, "V": 28.9, "CR": 23.77, "MN": 32.01, "FE": 27.28, "CO": 30.04, "NI": 29.87,
    "CU": 33.15, "ZN": 41.63, "AG": 42.55, "CD": 51.76, "SN": 51.55, "SB": 45.69, "AS": 35.1,
    "SE": 42.44, "MO": 28.61, "W": 32.64, "PB": 64.80, "BI": 56.74, "HG": 76.02, "AU": 47.40,
    "U": 50.20, "HE": 126.15, "NE": 146.33, "AR": 154.84, "KR": 164.08, "XE": 169.68,
}
_thermo_cache: dict = {}


def _thermo_formula(cands):
    """用 thermo 数据库把组分名/式解析成化学式（给元素化学㶲法提供原子组成）；失败 None。"""
    for name in cands:
        if not name:
            continue
        nm = str(name).strip()
        if not nm:
            continue
        try:
            from thermo.chemical import Chemical
            f = str(Chemical(nm).formula)
            if _formula_atoms(f):
                return f
        except Exception:
            continue
    return None


def _thermo_ech_kj_mol(cands):
    """用 thermo 数据库的生成焓与绝对熵按生成吉布斯能法算 e°ch（kJ/mol）：
    e°ch = ΔG_f° + Σ ν_e b_e；ΔG_f° = ΔH_f° − T0·[S°(i) − Σ ν_e S°(元素标准态)]。
    覆盖 _ELEMENT_B_E / _S0_EL 中有数据的元素（C/H/O/N/S/卤素/常见金属）。"""
    import re

    for name in cands:
        if not name:
            continue
        nm = str(name).strip()
        if not nm:
            continue
        try:
            from thermo.chemical import Chemical
            c = Chemical(nm)
        except Exception:
            continue
        try:
            formula = str(c.formula)
            comp = {el: int(n) if n else 1 for el, n in re.findall(r"([A-Z][a-z]?)(\d*)", formula)}
            if not comp or any(el.upper() not in _ELEMENT_B_E for el in comp):
                continue
            mw = float(c.MW) / 1000.0
            hf = float(c.Hf) * mw / 1000.0            # kJ/mol
            s0 = float(c.S0) * mw                     # J/(mol·K)
            dS = s0 - sum(n * _S0_EL[el.upper()] for el, n in comp.items())
            dGf = hf - 298.15 * dS / 1000.0           # kJ/mol
            ech = dGf + sum(n * _ELEMENT_B_E[el.upper()] for el, n in comp.items())
            return ech, formula
        except Exception:
            continue
    return None, None


def _element_exergy_W(n_total: float, x: dict, atoms: dict):
    """Σ_e N_e·b_e（W）：n_total 为总摩尔流量 mol/s，x 为摩尔分数，atoms 为 {组分: {元素: 原子数}}。"""
    tot = 0.0
    for k, xi in x.items():
        at = atoms.get(k)
        if not at:
            return None
        for el, cnt in at.items():
            be = _ELEMENT_B_E.get(el)
            if be is None:
                return None
            tot += n_total * xi * cnt * be
    return tot * 1000.0


def exergy_ph_at_ref(app, T_ref: float = 298.15) -> dict:
    """模型参考温度 ≠ 298.15 K 时用：临时把 Aspen 的 REF_TEMP 设为 T_ref 并重跑，读出各物流的
    EXERGYMS（物理㶲，J/kg，参考态 T_ref/pamb），用于把化学㶲统一到标准参考温度 298.15 K：
        e_CH = e_tot(298.15) − e_PH(298.15)，e_tot(298.15) = (h − 298.15·s) + Σ N_e b_e / m。
    返回 {物流名: e_PH(J/kg)}；结束后恢复树上的 REF_TEMP 原值（不保存模型）。"""
    out: dict = {}
    tree = getattr(app, "Tree", None)
    if tree is None:
        return out
    nt = tree.FindNode(r"\Data\Setup\Sim-Options\Input\REF_TEMP")
    if nt is None:
        return out
    try:
        t_old = nt.Value
    except Exception:
        t_old = None
    try:
        unit_t = ""
        try:
            unit_t = nt.UnitString or ""
        except Exception:
            unit_t = ""
        try:
            from exerpy.units import convert as _cv
            nt.Value = float(_cv(float(T_ref), "K", unit_t)) if unit_t else float(T_ref)
        except Exception:
            nt.Value = float(T_ref)
        # 修改 REF_TEMP 后仅 Run2 不会刷新 EXERGYMS，需要 Reinit() 再 Run2()
        try:
            app.Reinit()
        except Exception:
            pass
        app.Engine.Run2()
        from exerpy.units import convert_to_SI
        streams = tree.FindNode(r"\Data\Streams")
        if streams is not None and streams.Elements is not None:
            for e in streams.Elements:
                nm = e.Name
                try:
                    nd = tree.FindNode(rf"\Data\Streams\{nm}\Output\STRM_UPP\EXERGYMS\MIXED\TOTAL")
                    if nd is None or nd.Value is None:
                        continue
                    out[nm] = float(convert_to_SI("e_PH", nd.Value, nd.UnitString))
                except Exception:
                    continue
    except Exception:
        out = {}
    finally:
        try:
            if t_old is not None:
                nt.Value = t_old
        except Exception:
            pass
    return out


def enrich_chemical_exergy(data: dict, tree, Tamb: float, pamb: float,
                           chemExLib: str = "Ahrendts", bkp_path: str | None = None,
                           eph_ref: dict | None = None) -> list[str]:
    """物流总㶲与化学㶲（元素化学㶲法，严格口径）：

        e_tot = (h − T0·s) + Σ_e N_e·b_e / m        （h、s 为 Aspen 物流焓/熵，元素基准：298.15 K、1 atm 元素 h=s=0）
        e_CH  = e_tot − e_PH(Aspen EXERGYMS)

    - 该式对任意相态（含汽液两相）、非理想混合、相变与反应均严格成立：混合项与过量项在 e_PH + e_CH 中自动抵消
      （g_mix + g^E 项 = RTΣx ln(xγ)），不再依赖 NRTL 活度系数近似；两相物流按两相平衡态计，相分离处化学㶲自动守恒。
    - b_e 为元素标准化学㶲（kJ/mol 原子，Szargut 参考环境，覆盖 C/H/O/N/S 及 F/Cl/Br/I/Na/K/Ca/Mg/Al/Si/Fe… 等 47 种元素）。
    - 若某物流含未知元素或缺少 h/s/e_PH，则回退到单相活度系数法 e_CH = [Σ x e° + R T0 Σ x ln(x γ)]/M，
      其中 e° 取 Model II 表 → 生成吉布斯能法（ΔG_f°+Σν·b_e）→ ExerPy Ahrendts 库，γ 用 .bkp 的 NRTL-1 参数（T0）。
    - e° 列表仍写入诊断说明，作为纯组分标准化学㶲的核对值。
    """
    import json as _json
    import math as _math
    from pathlib import Path as _Path

    notes: list[str] = []
    if tree is None or not isinstance(data, dict):
        return notes
    conns = data.get("connections") or {}

    def _str(path):
        nd = tree.FindNode(path)
        if nd is None:
            return None
        try:
            return None if nd.Value is None else str(nd.Value)
        except Exception:
            return None

    chem_data = {}
    try:
        import exerpy as _ex
        chem_file = _Path(_ex.__file__).resolve().parent / "data" / f"{chemExLib}.json"
        chem_data = _json.loads(chem_file.read_text(encoding="utf-8"))
    except Exception:
        chem_data = {}

    comp_ids = set()
    for c in conns.values():
        if isinstance(c, dict) and c.get("kind") == "material":
            comp_ids.update((c.get("molar_composition") or {}).keys())
    info = {}
    for cid in comp_ids:
        base = r"\Data\Components\Specifications\Input"
        dbn = _str(base + rf"\DBNAME\{cid}")
        aname = _str(base + rf"\ANAME\{cid}")
        key = _norm_key(dbn) if dbn else _norm_key(cid)
        e0 = _STD_ECH_KJ_MOL.get(key)
        src = "ModelII" if e0 is not None else None
        formula = None
        if e0 is None:
            # 2) 通用：生成吉布斯能法（元素在 _ELEMENT_B_E/_S0_EL 中有数据的组分）
            if key in _thermo_cache:
                e0, formula = _thermo_cache[key]
            else:
                cands = [dbn.replace("-", " ") if dbn else None, aname, cid]
                e0, formula = _thermo_ech_kj_mol([x for x in cands if x])
                _thermo_cache[key] = (e0, formula)
            if e0 is not None:
                src = "EstimG"
        if e0 is None:
            # 3) ExerPy Ahrendts 库（J/mol → kJ/mol，取液相列）
            ent = chem_data.get(key)
            if ent:
                try:
                    v2 = ent[2] if ent[2] not in ("NaN", None) else ent[3]
                    if v2 not in ("NaN", None):
                        e0 = float(v2) / 1000.0
                        src = "Ahrendts"
                except Exception:
                    e0 = None
        cands_f = [dbn.replace("-", " ") if dbn else None, aname, cid]
        atoms = mw_t = None
        for _nm in (aname, dbn, cid):
            if not _nm:
                continue
            _a, _m = _thermo_atoms_mw(_nm)
            if _a:
                atoms = atoms or _a
                mw_t = mw_t or _m
        atoms = (atoms or _formula_atoms(formula) or _formula_atoms(aname) or _formula_atoms(cid)
                 or _formula_atoms(_thermo_formula([x for x in cands_f if x])))
        if formula is None and atoms:
            formula = _thermo_formula([x for x in cands_f if x])
        mw = _MW_KG_MOL.get(key) or mw_t or _formula_mass(formula) or _formula_mass(aname) or _formula_mass(cid)
        info[cid] = {"key": key, "e0": e0, "src": src, "mw": mw, "formula": formula, "atoms": atoms}

    params = _parse_nrtl_params(bkp_path)
    comps = list(info)
    std = sorted({info[c]["key"] for c in comps if info[c]["src"] == "ModelII"})
    est = sorted({f'{info[c]["key"]}({info[c].get("formula")})' for c in comps if info[c]["src"] == "EstimG"})
    ah = sorted({info[c]["key"] for c in comps if info[c]["src"] == "Ahrendts"})
    miss = sorted({info[c]["key"] for c in comps if info[c]["e0"] is None})
    if std:
        notes.append("化学㶲 e°（Model II 表）：" + ", ".join(f"{k}={_STD_ECH_KJ_MOL[k]}" for k in std) + " kJ/mol")
    if est:
        notes.append("化学㶲 e°（生成吉布斯能法估算，ΔG_f°+Σν·b_e）：" + ", ".join(est) + " kJ/mol")
    if ah:
        notes.append("化学㶲 e°（Ahrendts 库回退）：" + ", ".join(ah) + " kJ/mol")
    if miss:
        notes.append("化学㶲 e° 核对值缺失（元素法已按元素组成直接计算、不受影响；仅回退路径按 0 计）：" + ", ".join(miss))

    R = 8.314e-3  # kJ/(mol·K)
    n_elem = n_fb = 0
    for cn, c in conns.items():
        if not isinstance(c, dict) or c.get("kind") != "material":
            continue
        m = float(c.get("m") or 0.0)
        if m <= 0:
            continue
        x_raw = c.get("molar_composition") or {}
        x = {k: float(v) for k, v in x_raw.items() if isinstance(v, (int, float)) and v > 0}
        if not x:
            continue
        tot = sum(x.values())
        x = {k: v / tot for k, v in x.items()}
        mm = sum(x[k] * (info.get(k, {}).get("mw") or 0.0) for k in x)
        if mm <= 0:
            continue
        n_tot = c.get("n")
        # m [kg/s] ÷ mm [kg/mol] = mol/s（与 n 的 SI 单位 mol/s 一致，不要再 ×1000）
        try:
            n_tot = float(n_tot) if n_tot is not None else m / mm
        except Exception:
            n_tot = m / mm
        if n_tot <= 0:
            n_tot = m / mm
        h, s, e_ph = c.get("h"), c.get("s"), c.get("e_PH")
        atoms = {k: info.get(k, {}).get("atoms") for k in x}
        elemW = _element_exergy_W(n_tot, x, atoms) if all(atoms.values()) else None
        e_ph_ref = (eph_ref or {}).get(cn)
        if elemW is not None and h is not None and s is not None and e_ph is not None:
            if e_ph_ref is not None and abs(float(Tamb) - 298.15) > 0.5:
                # 模型参考温度 ≠ 298.15 K：化学㶲统一到标准参考温度 298.15 K
                e_tot = (m * (float(h) - 298.15 * float(s)) + elemW) / m   # J/kg
                c["e_CH"] = e_tot - float(e_ph_ref)
                c["e_tot"] = float(e_ph) + c["e_CH"]
            else:
                e_tot = (m * (float(h) - Tamb * float(s)) + elemW) / m   # J/kg
                c["e_CH"] = e_tot - float(e_ph)
                c["e_tot"] = e_tot
            c["e_tot_unit"] = "J / kg"
            c["e_CH_unit"] = "J / kg"
            n_elem += 1
        else:
            # 回退：单相理想/活度系数混合化学㶲
            gam = _nrtl_gammas(x, comps, params, Tamb) if params else {k: 1.0 for k in x}
            e_mol = sum(x[k] * (info.get(k, {}).get("e0") or 0.0) for k in x)
            e_mol += R * Tamb * sum(x[k] * _math.log(x[k] * max(gam.get(k, 1.0), 1e-12)) for k in x)
            c["e_CH"] = max(0.0, e_mol) / mm * 1000.0  # kJ/mol ÷ kg/mol → J/kg
            c["e_CH_unit"] = "J / kg"
            n_fb += 1

    if n_elem:
        notes.append("总㶲口径（元素化学㶲法，严格式）：e_tot = (h − T0·s) + Σ_e N_e·b_e，化学㶲 e_CH = e_tot − e_PH(Aspen EXERGYMS)。"
                     f"共 {n_elem} 股物流按此式计算；对汽液两相、非理想混合、相变与反应均严格成立（混合项/过量项在 e_PH+e_CH 中自动抵消，"
                     "不依赖活度系数近似，相分离处化学㶲自动守恒）。")
        notes.append("元素标准化学㶲 b_e（kJ/mol 原子，Szargut 参考环境）：" +
                     "、".join(f"{k} {v}" for k, v in list(_ELEMENT_B_E.items())[:13]) +
                     f" 等 {len(_ELEMENT_B_E)} 种元素；C 410.26、H 118.05、O 1.985、N 0.36、S 609.6（与 Model II 标准值一致）。")
        if eph_ref and abs(float(Tamb) - 298.15) > 0.5:
            notes.append(f"模型参考温度 Tamb = {float(Tamb):.2f} K ≠ 298.15 K：化学㶲统一按标准参考温度 298.15 K 计算"
                         f"（e_CH = e_tot(298.15) − e_PH(298.15)，e_PH(298.15) 由 Aspen 临时设 REF_TEMP=298.15 重跑读出），"
                         f"物理㶲按模型环境温度 {float(Tamb):.2f} K；化学㶲为组成函数，各部件 E_D 与边界闭合不受影响。")
    if n_fb:
        notes.append(f"化学㶲回退：{n_fb} 股物流因元素/焓熵/物理㶲数据不全，按单相活度系数法计算"
                     + ("（NRTL-1 参数取自 .bkp，T0 下 γ）" if params else "（γ=1）") + "。")
    # 物性方法基准提示：主物性方法为蒸汽表 / REFPROP / 电解质类时，h、s 的基准可能不是「298.15 K、1 atm 单质 h=s=0」，
    # 元素化学㶲式 e_tot=(h−T0·s)+ΣN_e·b_e 对水/离子组分可能偏差，提醒复核（不改结果，只提示）
    try:
        if bkp_path and _Path(bkp_path).is_file():
            import re as _re
            _txt = _Path(bkp_path).read_bytes().decode("latin-1")
            _ops = sorted(set(_re.findall(r'OPSETNAME\s*=\s*"?([A-Za-z0-9_\-]+)', _txt)))
            _bad = [m for m in _ops if _re.search(r"STEAM|REFPROP|IAPWS|ELEC|ENRTL", m, _re.I)]
            if _bad:
                notes.append("物性方法基准提示：模型主物性方法为 " + "、".join(_bad) +
                             "（蒸汽表 / REFPROP / 电解质类）。这类方法的焓熵基准可能不是「298.15 K、1 atm 单质 h=s=0」，"
                             "元素化学㶲式 e_tot=(h−T0·s)+ΣN_e·b_e 对水/离子组分的化学㶲可能失真，请用标准化学㶲表对照复核。")
    except Exception:
        pass
    return notes


# --------------------------------------------------------------------------- #
# 公用工程热项 → 显式能流连接（power，E 即热㶲）
# --------------------------------------------------------------------------- #
def _ublk_conns(data):
    """返回 (by-name 连接字典, 名称列表)"""
    conns = data.get("connections") or {}
    return conns


def _next_port(data, comp, side):
    """给 comp 的下一个未用端口号（side='s' 输出口 / 't' 输入口）。"""
    used = []
    for c in (data.get("connections") or {}).values():
        if not isinstance(c, dict):
            continue
        if side == "s" and c.get("source_component") == comp:
            k = c.get("source_connector")
            if isinstance(k, int):
                used.append(k)
        if side == "t" and c.get("target_component") == comp:
            k = c.get("target_connector")
            if isinstance(k, int):
                used.append(k)
    return (max(used) + 1) if used else 0


def _set_power_conn(data, name, *, src, tgt, sconn, tconn, E_W):
    conns = data.setdefault("connections", {})
    c = conns.get(name) or {"name": name}
    c.update({
        "name": name, "kind": "power",
        "source_component": src, "source_connector": sconn,
        "target_component": tgt, "target_connector": tconn,
        "energy_flow": float(E_W), "energy_flow_unit": "W",
        "E": float(E_W), "E_unit": "W",
    })
    conns[name] = c
    return c


def _ext_port_or_none(data, comp, ctype, side):
    """扩展单元类型（RadFrac/Decanter/…）的连接端口留给 units_ext._assign_ext_ports 统一顺序编号
    （避免与尚未编号的物料连接冲突）；其它类型返回下一个空闲端口号。"""
    try:
        import units_ext
        if ctype in units_ext.EXT_TYPES:
            return None
    except Exception:
        pass
    return _next_port(data, comp, side)


def _block_T(data, name, T0):
    """单元温度 K：取其出口物料流平均温度（无则取入口），再退回 T0。"""
    ts = []
    for cc in (data.get("connections") or {}).values():
        if isinstance(cc, dict) and cc.get("kind") == "material" and cc.get("source_component") == name:
            try:
                if cc.get("T") is not None and (cc.get("m") or 0) > 0:
                    ts.append(float(cc["T"]))
            except Exception:
                pass
    if not ts:
        for cc in (data.get("connections") or {}).values():
            if isinstance(cc, dict) and cc.get("kind") == "material" and cc.get("target_component") == name:
                try:
                    if cc.get("T") is not None and (cc.get("m") or 0) > 0:
                        ts.append(float(cc["T"]))
                except Exception:
                    pass
    return (sum(ts) / len(ts)) if ts else T0


def _formula_atoms(formula):
    """化学式 → {元素: 原子数}。支持括号（Ca(OH)2、Al2(SO4)3）与 Aspen 全大写 ANAME（SIO2、AL2O3）；
    解析不了返回 None（不再静默截断括号或把 CU/SIO2 误拆成 C+U / S+I+O）。"""
    import re

    s = str(formula or "").strip().replace(" ", "")
    # 仅允许整串为合法化学式，或附带 Aspen 异构体编号后缀（如 C2H4O2-1、C4H8-D1）；
    # 避免对 N-BUTANE / O-XYLENE / P-XYLENE / C_FEED 等带连字符/下划线的名称静默截断成单原子 N/O/P/C
    m0 = re.fullmatch(r"([A-Za-z0-9()]+)(?:-(?:\d+|[A-Za-z]\d+))?", s)
    if not m0:
        return None
    if "-" in s and len(m0.group(1)) < 2:
        return None
    s = m0.group(1)
    # 括号展开（支持嵌套）：把最内层 (group)n 反复替换为 group 重复 n 次
    for _ in range(30):
        m = re.search(r"\(([^()]+)\)(\d*)", s)
        if not m:
            break
        grp = m.group(1)
        cnt = int(m.group(2)) if m.group(2) else 1
        s = s[:m.start()] + grp * cnt + s[m.end():]
    if "(" in s or ")" in s:
        return None
    letters = re.sub(r"[0-9]", "", s)
    if not letters:
        return None
    toks = []
    _TWO_PREF = {"SI", "AL", "CA", "NA", "CL", "MG", "FE", "CU", "NI", "ZN", "MN", "CR",
                 "PB", "SN", "AG", "AU", "PT", "HG", "TI", "BA", "SR", "LI", "BR",
                 "HE", "NE", "AR", "KR", "XE"}
    if letters.isupper() and len(letters) > 1:
        # 全大写（Aspen ANAME）：
        #   · 无数字的两字母且在白名单里（PB/SN/CU/NI/AR/HE…）→ 直接按元素（CO/HF/NO 等化合物不在白名单，不误判为 Co/Hf）
        #   · 其余按白名单贪心匹配两位元素（SIO2→Si+O2、AL2O3→Al2+O3；CO2/CS2/SO2 不在白名单 → C+O2/C+S2/S+O2）
        if len(letters) == 2 and letters in _TWO_PREF and not re.search(r"\d", s):
            toks = [(letters, "")]
        if not toks:
            i = 0
            while i < len(s):
                if s[i].isdigit():
                    j = i
                    while j < len(s) and s[j].isdigit():
                        j += 1
                    if not toks:
                        return None
                    toks[-1] = (toks[-1][0], s[i:j])
                    i = j
                    continue
                if (i + 1 < len(s) and s[i + 1].isalpha()
                        and s[i:i + 2].upper() in _TWO_PREF):
                    toks.append((s[i:i + 2].upper(), ""))
                    i += 2
                else:
                    toks.append((s[i].upper(), ""))
                    i += 1
    else:
        i = 0
        while i < len(s):
            m = re.match(r"([A-Za-z][a-z]?)(\d*)", s[i:])
            if not m:
                return None
            toks.append((m.group(1).upper(), m.group(2)))
            i += m.end()
    if not toks:
        return None
    d = {}
    for el, cnt in toks:
        if _ATOMIC.get(el) is None:
            return None
        d[el] = d.get(el, 0) + (int(cnt) if cnt else 1)
    return d or None


def audit_mass_element_balance(data: dict, tree, tol: float = 1e-3) -> list[str]:
    """质量守恒 + 元素守恒自检（借鉴 aspen-energy-exergy 的 balance/element check）：
    每个部件 Σ进 m 与 Σ出 m、各元素（C/H/O/N/S…）摩尔流量相对偏差应 ≤ tol（默认 0.1%）。
    反应器允许物种变化，但元素与总质量必须守恒。返回诊断说明列表。"""
    notes: list[str] = []
    try:
        conns = data.get("connections") or {}
        comps = data.get("components") or {}
        if not conns or not comps:
            return notes
        ids = set()
        for c in conns.values():
            if isinstance(c, dict) and c.get("kind") == "material":
                ids.update((c.get("molar_composition") or {}).keys())
        atoms: dict = {}
        mws: dict = {}
        for cid in ids:
            formula = None
            try:
                nd = tree.FindNode(rf"\Data\Components\Specifications\Input\ANAME\{cid}") if tree is not None else None
                if nd is not None and nd.Value is not None:
                    formula = str(nd.Value)
            except Exception:
                formula = None
            _a = _m = None
            for _nm in (formula, cid):
                if _nm:
                    _a, _m = _thermo_atoms_mw(_nm)
                    if _a:
                        break
            atoms[cid] = _a or _formula_atoms(formula) or _formula_atoms(cid)
            mws[cid] = _m or _formula_mass(formula) or _formula_mass(cid)
        m_in: dict = {}
        m_out: dict = {}
        el_in: dict = {}
        el_out: dict = {}
        for c in conns.values():
            if not isinstance(c, dict) or (c.get("kind") or "material") != "material":
                continue
            try:
                m = float(c.get("m") or 0.0)
            except Exception:
                m = 0.0
            if m <= 0:
                continue
            src, tgt = c.get("source_component"), c.get("target_component")
            x = c.get("molar_composition") or {}
            sx = sum(v for v in x.values() if isinstance(v, (int, float)))
            if sx <= 0:
                continue
            x = {k: float(v) / sx for k, v in x.items() if isinstance(v, (int, float))}
            mm = sum(x[k] * (mws.get(k) or 0.0) for k in x)
            if mm <= 0:
                continue
            nmol = m / mm
            if tgt is not None:
                m_in[tgt] = m_in.get(tgt, 0.0) + m
            if src is not None:
                m_out[src] = m_out.get(src, 0.0) + m
            for k, xi in x.items():
                a = atoms.get(k)
                if not a:
                    continue
                for el, cnt in a.items():
                    v = nmol * xi * cnt
                    if tgt is not None:
                        el_in.setdefault(tgt, {})
                        el_in[tgt][el] = el_in[tgt].get(el, 0.0) + v
                    if src is not None:
                        el_out.setdefault(src, {})
                        el_out[src][el] = el_out[src].get(el, 0.0) + v
        bad = 0
        checked = 0
        for comp in sorted(set(m_in) | set(m_out)):
            mi, mo = m_in.get(comp, 0.0), m_out.get(comp, 0.0)
            if max(mi, mo) > 1e-9:
                checked += 1
                rel = abs(mi - mo) / max(mi, mo)
                if rel > tol:
                    bad += 1
                    notes.append(f"质量守恒告警：{comp} 进 {mi:.4f} vs 出 {mo:.4f} kg/s（相对偏差 {100 * rel:.2f}%）")
            for el in sorted(set(el_in.get(comp, {})) | set(el_out.get(comp, {}))):
                a = el_in.get(comp, {}).get(el, 0.0)
                b = el_out.get(comp, {}).get(el, 0.0)
                if max(a, b) > 1e-9:
                    rel = abs(a - b) / max(a, b)
                    if rel > tol:
                        bad += 1
                        notes.append(f"元素守恒告警：{comp} 的 {el} 进 {a:.5g} vs 出 {b:.5g} mol/s（相对偏差 {100 * rel:.2f}%）")
        if bad == 0:
            notes.append(f"质量/元素守恒自检通过：{checked} 个单元的质量与各元素摩尔流量进出一致（相对偏差 ≤ {100 * tol:.1f}%）。")
        else:
            notes.append(f"质量/元素守恒自检：{checked} 个单元中发现 {bad} 条偏差 > {100 * tol:.1f}% 的告警（见上），"
                         "请核查 Aspen 模型是否未收敛或流股缺失。")
    except Exception as e:
        notes.append(f"质量/元素守恒自检失败：{e}")
    return notes


def enrich_heat_terms(data: dict, app, T0: float) -> list[str]:
    """公用工程与 Aspen 能量流 → 显式能流连接（kind=power，energy_flow=E=热㶲，W）。

    口径（按优先级）：
    1) 既有 Aspen 能量流（kind=heat，非解析器合成的 {blk}_HEAT）：真实的多重换热连接（不是重复），
       E = |Q|·(1 − T0/T_源单元)；源为外部时用目标单元温度。零负荷合成连接直接移除。
       同一单元若已挂真实能量流（进/出），不再按 QNET 另建连接（避免重复计）。
    2) 塔类（RadFrac/DSTWU/Distl/Extract）：REB_DUTY>0 → 再沸热入连接（有公用工程时名 <塔>_STEAM，否则 <塔>_REB；
       E=Q_reb·(1−T0/TIN)（指定公用工程）或 Q_reb·(1−T0/T_塔底)；COND_DUTY≠0 → <塔>_COND 输出连接
       （指定公用工程按公用工程温位；否则塔顶温度）。
    3) 加热器/冷却器（SimpleHeatExchanger）：
       - 指定公用工程 UTILITY_ID：WATER → T_lm=(TOUT−TIN)/ln(TOUT/TIN)，E=|Q|·(1−T0/T_lm)；STEAM/其它 → TIN；
       - 未指定公用工程：按工艺物流对数平均温位（T_em = ΔH/ΔS）折算热㶲，E_Q = 物流热㶲变化
         （e_T 有拆分时用 m·Δe_T，否则 m·[(h_out−h_in) − T0(s_out−s_in)]；跨环境温度时可正可负）。
         物理含义：换热沿物流温位可逆进行（热㶲 = 热流股放出的热㶲 / 冷流股吸收的热㶲），
         单元自身仅剩压降㶲损；与公用工程间的传热温差㶲损需在 Aspen 中指定 UTILITY_ID 后才计入。
       负荷 Q 取 QNET，QNET 为 0/缺失时取 QNET2 或 QCALC（Aspen 对 CONST-DUTY 的 Heater 有时 QNET 输出 0，
       真实负荷在 QCALC，例如 gatti 模型的 CHX：QNET=0、QCALC=−28,477.6 kW）。
    4) 其他单元（无能量流连接）自身 QNET/QNET2/QCALC 吸放热：
       Flash2/Flash3/Decanter 等温设备按单元出口物流温度折算（热负荷在鼓内/分相温度下移出或加入）；其余单元同按单元温度。
    5) 热回收对识别：两个未指定公用工程的 SimpleHeatExchanger（一冷一热），负荷差 ≤ 2%、且逆流温位可行
       （T_热,进 ≥ T_冷,出 且 T_热,出 ≥ T_冷,进）→ 识别为同一换热器的冷/热两侧，建立内部热回收连接
       REC_<冷侧>_<热侧>（热㶲取热流股热㶲降），不计入外部公用工程，传热温差㶲损全部记在冷侧加热器。
    所有热项的 temperature_C 一律由 (duty_kW, exergy_kW) 反算 T = T0/(1 − E/Q)，保证温位与热㶲严格一致。
    """
    notes: list[str] = []
    tree = getattr(app, "Tree", None)
    comps = data.get("components") if isinstance(data, dict) else None
    if tree is None or not isinstance(comps, dict):
        return notes
    conns = data.setdefault("connections", {})
    terms: list = []

    def _t_from_eq(duty_kW, exergy_kW, fallback_C):
        """由 E/Q 反算等效温位（K→°C）：E = Q(1 − T0/T) ⇒ T = T0/(1 − E/Q)。"""
        try:
            if abs(float(duty_kW)) > 1e-9:
                r = float(exergy_kW) / float(duty_kW)
                if r < 0.999999:
                    tk = float(T0) / (1.0 - r)
                    if 20.0 < tk < 5000.0:
                        return tk - 273.15
        except Exception:
            pass
        return float(fallback_C)

    def _add_term(conn, block, ctype, direction, duty_kW, temp_C, exergy_kW, utility=None, mode="",
                  process_temp_C=None, note=""):
        # temperature_C 为热㶲折算温位（与 exergy_kW 严格一致，由 E/Q 反算）；
        # process_temperature_C 为工艺侧温位（塔底/塔顶温度，夹点分析用；不可得时为 None）。
        t_use = _t_from_eq(duty_kW, exergy_kW, temp_C)
        d = {"connection": conn, "block": block, "type": ctype, "direction": direction,
             "duty_kW": round(float(duty_kW), 4), "temperature_C": round(float(t_use), 2),
             "exergy_kW": round(float(exergy_kW), 4), "utility": utility or "", "mode": mode,
             "process_temperature_C": (round(float(process_temp_C), 2) if process_temp_C is not None else None)}
        if note:
            d["note"] = note
        terms.append(d)

    def gv(path):
        nd = tree.FindNode(path)
        if nd is None:
            return None, ""
        try:
            v = nd.Value
        except Exception:
            return None, ""
        try:
            u = nd.UnitString or ""
        except Exception:
            u = ""
        if v is None:
            return None, u
        try:
            return float(v), u
        except Exception:
            return None, u

    def gs(path):
        nd = tree.FindNode(path)
        if nd is None:
            return None
        try:
            v = nd.Value
        except Exception:
            return None
        if v is None:
            return None
        s = str(v).strip()
        return s or None

    utils = {}
    un = tree.FindNode(r"\Data\Utilities")
    if un is not None and un.Elements is not None:
        for e in un.Elements:
            if e is None:
                continue
            b = rf"\Data\Utilities\{e.Name}\Input"
            tin, tu = gv(b + r"\TIN")
            tout, uo = gv(b + r"\TOUT")
            utype = gs(b + r"\UTILITY_TYPE") or ""
            utils[e.Name] = {"tin": _to_K(tin, tu) if tin is not None else None,
                             "tout": _to_K(tout, uo) if tout is not None else None,
                             "type": utype.upper()}

    def ufactor(uname):
        u = utils.get(uname) if uname else None
        if not u:
            return None, None
        if u["type"] == "WATER":
            t1, t2 = u["tin"], u["tout"]
            if not t1 or not t2:
                return None, None
            tlm = t1 if abs(t2 - t1) < 1e-9 else (t2 - t1) / math.log(t2 / t1)
            return (1.0 - T0 / tlm), f"冷却水 {uname} {t1-273.15:.0f}→{t2-273.15:.0f} °C（对数平均 {tlm-273.15:.2f} °C）"
        t1 = u["tin"]
        if not t1:
            return None, None
        ut = (u["type"] or "").upper()
        t2 = u["tout"]
        if t2 and abs(t2 - t1) > 1e-6 and "STEAM" not in ut:
            # 变温显热介质（导热油、空冷、烟气、盐水等）按进出口对数平均温度折㶲；
            # 蒸汽（凝结放热）仍用 TIN（饱和温度），避免把凝结水出口温度当成传热温度
            tlm = (t2 - t1) / math.log(t2 / t1)
            return (1.0 - T0 / tlm), f"{uname}（{ut or '热介质'}，{t1-273.15:.1f}→{t2-273.15:.1f} °C，对数平均 {tlm-273.15:.2f} °C）"
        return (1.0 - T0 / t1), f"{uname}（{ut or '热介质'}，{t1-273.15:.1f} °C）"

    def duty_W(outp, fld):
        v, u = gv(outp + "\\" + fld)
        if v is None:
            return None
        return _q_W(float(v), u)

    def _mat_of(name, side):
        out = []
        for c in conns.values():
            if isinstance(c, dict) and c.get("kind") == "material" and c.get(side) == name:
                try:
                    if float(c.get("m") or 0.0) > 0:
                        out.append(c)
                except Exception:
                    pass
        return out

    def _stream_thermal_change(name):
        """工艺物流穿越该单元的热㶲变化 ΔE = Σ_out m·e_T − Σ_in m·e_T（W）与对数平均温位 T_em = ΔH/ΔS（°C）。
        无 e_T 拆分时用 ΔH − T0·ΔS（= ΔE_PH，含压降）。数据不全返回 None。"""
        ins, outs = _mat_of(name, "target_component"), _mat_of(name, "source_component")
        if not ins or not outs:
            return None
        try:
            dH = sum(float(c["m"]) * float(c["h"]) for c in outs) - sum(float(c["m"]) * float(c["h"]) for c in ins)
            dS = sum(float(c["m"]) * float(c["s"]) for c in outs) - sum(float(c["m"]) * float(c["s"]) for c in ins)
        except Exception:
            return None
        use_eT = all(isinstance(c.get("e_T"), (int, float)) for c in ins + outs)
        if use_eT:
            dE = sum(float(c["m"]) * float(c["e_T"]) for c in outs) - sum(float(c["m"]) * float(c["e_T"]) for c in ins)
            basis = "e_T"
        else:
            dE = dH - float(T0) * dS
            basis = "PH"
        tem_C = None
        if abs(dS) > 1e-9:
            tem = dH / dS
            if 20.0 < tem < 5000.0:
                tem_C = tem - 273.15
        return {"dE": dE, "dH": dH, "dS": dS, "Tem_C": tem_C, "basis": basis,
                "T_in": [float(c.get("T") or 0.0) - 273.15 for c in ins],
                "T_out": [float(c.get("T") or 0.0) - 273.15 for c in outs],
                "n_in": len(ins), "n_out": len(outs)}

    # ---- 1) Aspen 能量流连接（kind=heat，非解析器合成的 {blk}_HEAT）→ power 热㶲 ----
    genuine: dict = {}
    for cname, c in list(conns.items()):
        if not isinstance(c, dict) or c.get("kind") != "heat":
            continue
        try:
            q = float(c.get("energy_flow") or 0.0)
        except Exception:
            q = 0.0
        src, tgt = c.get("source_component"), c.get("target_component")
        blk = src or tgt
        synth = (blk is not None and cname == f"{blk}_HEAT")
        if q <= 1e-6:
            conns.pop(cname, None)
            notes.append(f"移除零负荷热连接 {cname}")
            continue
        if synth:
            continue  # 由下面按 QNET + 公用工程统一折算
        ref = src if src is not None else tgt
        Tb = _block_T(data, ref, T0)
        f = (1.0 - T0 / Tb) if Tb > 0 else 0.0  # 低于环境温度时为负（冷量㶲）
        E = q * f
        c.update({"kind": "power", "energy_flow": float(E), "energy_flow_unit": "W",
                  "E": float(E), "E_unit": "W"})
        for b in {src, tgt}:
            if b:
                genuine.setdefault(b, []).append(cname)
        notes.append(f"能流 {cname}：{src or '外部'} → {tgt or '外部'}，热负荷 {q/1000:.1f} kW "
                     f"@ {Tb-273.15:.1f} °C → 热㶲 {E/1000:.2f} kW")
        _add_term(cname, blk or "", "EnergyStream", "in" if tgt is not None and src is None else "out",
                  q / 1000.0, Tb - 273.15, E / 1000.0, None, "Aspen 能量流")

    col_types = {"RadFrac", "DSTWU", "Distl", "Extract"}

    for ctype, insts in comps.items():
        if not isinstance(insts, dict):
            continue
        for name, c in insts.items():
            if not isinstance(c, dict):
                continue
            c["bb_heat_in_W"] = 0.0
            c["bb_heat_out_W"] = 0.0
            # 该单元已有真实 Aspen 能量流（进或出）→ 热负荷已在能流连接里表达，跳过 QNET 另行折算
            if genuine.get(name):
                conns.pop(f"{name}_HEAT", None)
                continue
            inp = rf"\Data\Blocks\{name}\Input"
            outp = rf"\Data\Blocks\{name}\Output"
            qreb = duty_W(outp, "REB_DUTY")
            qcond = duty_W(outp, "COND_DUTY")
            qnet = duty_W(outp, "QNET")
            qnet2 = duty_W(outp, "QNET2")
            if qnet2 is None:
                qnet2 = duty_W(outp, "QCALC")
            reb_util = gs(inp + r"\REB_UTIL")
            cond_util = gs(inp + r"\COND_UTIL")
            util_id = gs(inp + r"\UTILITY_ID")

            if ctype in col_types or (reb_util and (qreb or 0) > 0):
                if qreb and qreb > 0:
                    tb, tbu = gv(outp + r"\BOTTOM_TEMP")
                    tp_C = (_to_K(tb, tbu) - 273.15) if tb is not None else None
                    f, desc = ufactor(reb_util)
                    if f is None:
                        tb_k = _to_K(tb, tbu) if tb is not None else _block_T(data, name, T0)
                        f = (1.0 - T0 / tb_k) if tb_k > 0 else 0.0
                        desc = f"未指定公用工程，按塔底温度 {tb_k-273.15:.1f} °C 折㶲"
                    t_fb = _block_T(data, name, T0) - 273.15
                    E = qreb * f
                    cname = f"{name}_STEAM" if reb_util else f"{name}_REB"
                    _set_power_conn(data, cname, src=None, tgt=name,
                                    sconn=None, tconn=_ext_port_or_none(data, name, ctype, "t"), E_W=E)
                    notes.append(f"公用工程热项 {cname}：再沸 {qreb/1000:.1f} kW，{desc} → 热㶲 {E/1000:.2f} kW（计入 E_F）")
                    _add_term(cname, name, ctype, "in", qreb / 1000.0, t_fb, E / 1000.0,
                              reb_util or "", "reboiler", process_temp_C=tp_C)
                if qcond and abs(qcond) > 1e-6:
                    tt, ttu = gv(outp + r"\TOP_TEMP")
                    tp_C = (_to_K(tt, ttu) - 273.15) if tt is not None else None
                    f, desc = ufactor(cond_util)
                    if f is None:
                        tt_k = _to_K(tt, ttu) if tt is not None else T0
                        f = (1.0 - T0 / tt_k) if tt_k > 0 else 0.0
                        desc = f"未指定公用工程，按塔顶温度 {tt_k-273.15:.1f} °C 折㶲"
                    E = abs(qcond) * f
                    _set_power_conn(data, f"{name}_COND", src=name, tgt=None,
                                    sconn=_ext_port_or_none(data, name, ctype, "s"), tconn=None, E_W=E)
                    notes.append(f"公用工程热项 {name}_COND：冷凝 {abs(qcond)/1000:.1f} kW，{desc} → 热㶲 {E/1000:.2f} kW")
                    t_fb = ((_to_K(tt, ttu) - 273.15) if tt is not None else T0 - 273.15)
                    _add_term(f"{name}_COND", name, ctype, "out", abs(qcond) / 1000.0, t_fb, E / 1000.0,
                              cond_util or "", "condenser", process_temp_C=tp_C)
                continue

            if ctype == "SimpleHeatExchanger":
                q = qnet if (qnet is not None and abs(qnet) > 1e-6) else qnet2
                if q is None or abs(q) < 1e-6:
                    continue
                qq = abs(q)
                heat_in = q > 0
                f, desc = ufactor(util_id) if util_id else (None, None)
                if f is not None:
                    E = qq * f
                    utype = str(utils.get(util_id, {}).get("type", "")) if util_id else ""
                else:
                    tc = _stream_thermal_change(name)
                    if tc is not None:
                        E = tc["dE"] if heat_in else -tc["dE"]
                        t_em = tc["Tem_C"] if tc["Tem_C"] is not None else (_block_T(data, name, T0) - 273.15)
                        desc = (f"未指定公用工程，按工艺物流对数平均温位 {t_em:.1f} °C 折算热㶲"
                                f"（可逆换热：热㶲 = 物流{'吸热' if heat_in else '放热'}热㶲变化）")
                        utype = ""
                    else:
                        tk = _block_T(data, name, T0)
                        f = (1.0 - T0 / tk) if tk > 0 else 0.0
                        E = qq * f
                        desc = f"未指定公用工程，按单元物流温度 {tk-273.15:.1f} °C 折㶲"
                        utype = ""
                old = f"{name}_HEAT"
                oldc = conns.pop(old, None)
                cno = oldc.get("source_connector") if isinstance(oldc, dict) else None
                t_fb = _block_T(data, name, T0) - 273.15
                if heat_in:
                    cname = f"{name}_HEAT"
                    if not isinstance(cno, int):
                        cno = 1
                    _set_power_conn(data, cname, src=None, tgt=name, sconn=None, tconn=cno, E_W=E)
                    notes.append(f"公用工程热项 {cname}：{name} 加热 {qq/1000:.1f} kW，{desc} → 热㶲 {E/1000:.2f} kW（计入 E_F）")
                    _add_term(cname, name, ctype, "in", qq / 1000.0, t_fb, E / 1000.0, util_id or "", "heater")
                else:
                    cname = f"{name}_CW" if utype == "WATER" else f"{name}_HEAT"
                    if cno is None:
                        cno = _next_port(data, name, "s")
                    _set_power_conn(data, cname, src=name, tgt=None, sconn=cno, tconn=None, E_W=E)
                    notes.append(f"公用工程热项 {cname}：{name} 冷却 {qq/1000:.1f} kW，{desc} → 热㶲 {E/1000:.2f} kW（热出）")
                    _add_term(cname, name, ctype, "out", qq / 1000.0, t_fb, E / 1000.0, util_id or "", "cooler")
                continue

            q = qnet if (qnet is not None and abs(qnet) > 1e-6) else qnet2
            if q is None or abs(q) < 1e-6:
                continue
            qq = abs(q)
            # 闪蒸罐/分相器按「单元温度（出口物流温度）」折算：Aspen 的 Flash2/Decanter 是等温设备，
            # 热负荷在鼓内温度下移出/加入（如 F4 在 −32.1 °C 移热），不按进出口对数平均温位。
            tb_k = _block_T(data, name, T0)
            f = (1.0 - T0 / tb_k) if tb_k > 0 else 0.0
            E = qq * f
            desc = f"按单元温度 {tb_k-273.15:.1f} °C 折㶲"
            cname = f"{name}_HEAT"
            if q < 0:
                _set_power_conn(data, cname, src=name, tgt=None,
                                sconn=_ext_port_or_none(data, name, ctype, "s"), tconn=None, E_W=E)
            else:
                _set_power_conn(data, cname, src=None, tgt=name,
                                sconn=None, tconn=_ext_port_or_none(data, name, ctype, "t"), E_W=E)
            notes.append(f"公用工程热项 {cname}：{name}（{ctype}）{'吸热' if q > 0 else '散热'} {qq/1000:.2f} kW "
                         f"@ {(_block_T(data, name, T0) - 273.15):.1f} °C，{desc} → 热㶲 {E/1000:.3f} kW")
            _add_term(cname, name, ctype, "out" if q < 0 else "in", qq / 1000.0, _block_T(data, name, T0) - 273.15,
                      E / 1000.0, None, "unit heat")

    # ---- 5) 热回收对识别（未指定公用工程的一冷一热 SimpleHeatExchanger，负荷匹配 + 逆流温位可行）----
    try:
        cand_h = [t for t in terms if t.get("type") == "SimpleHeatExchanger" and t.get("mode") == "heater"
                  and not t.get("utility")]
        cand_c = [t for t in terms if t.get("type") == "SimpleHeatExchanger" and t.get("mode") == "cooler"
                  and not t.get("utility")]
        pairs = []
        for th in cand_h:
            tch = _stream_thermal_change(th["block"])
            if not tch:
                continue
            for tc_ in cand_c:
                tcc = _stream_thermal_change(tc_["block"])
                if not tcc:
                    continue
                qh, qc = float(th["duty_kW"]), float(tc_["duty_kW"])
                rel = abs(qh - qc) / max(qh, qc)
                if rel > 0.02:
                    continue
                # 逆流可行性：热侧进 ≥ 冷侧出，热侧出 ≥ 冷侧进（tcc 为热侧冷却器，tch 为冷侧加热器）
                if min(tcc["T_in"]) < max(tch["T_out"]) or min(tcc["T_out"]) < max(tch["T_in"]):
                    continue
                pairs.append((rel, th, tc_, tch, tcc))
        pairs.sort(key=lambda x: x[0])
        # 唯一候选才配对：同一加热器或冷却器若存在多个满足条件的候选，无法确定配对关系 → 不自动合并
        cnt_h, cnt_c = {}, {}
        for rel, th, tc_, tch, tcc in pairs:
            cnt_h[th["connection"]] = cnt_h.get(th["connection"], 0) + 1
            cnt_c[tc_["connection"]] = cnt_c.get(tc_["connection"], 0) + 1
        amb = [p for p in pairs if cnt_h[p[1]["connection"]] > 1 or cnt_c[p[2]["connection"]] > 1]
        if amb:
            notes.append("热回收对识别：以下设备存在多个负荷/温位匹配的候选，配对不唯一，未自动合并（按独立换热器处理）：" +
                         "、".join(sorted({p[1]["block"] + "↔" + p[2]["block"] for p in amb})))
        pairs = [p for p in pairs if cnt_h[p[1]["connection"]] == 1 and cnt_c[p[2]["connection"]] == 1]
        used_h, used_c = set(), set()
        for rel, th, tc_, tch, tcc in pairs:
            if th["connection"] in used_h or tc_["connection"] in used_c:
                continue
            used_h.add(th["connection"])
            used_c.add(tc_["connection"])
            cooler, heater = tc_["block"], th["block"]
            qc, qh = float(tc_["duty_kW"]), float(th["duty_kW"])
            E_Q = -tcc["dE"]          # 热流股放出的热㶲（W）：E_Q = Σ_in m·e_T − Σ_out m·e_T
            nm = f"REC_{cooler}_{heater}"
            k = 1
            while nm in conns:
                k += 1
                nm = f"REC_{cooler}_{heater}{k}"
            conns.pop(tc_["connection"], None)
            conns.pop(th["connection"], None)
            terms[:] = [t for t in terms if t.get("connection") not in (tc_["connection"], th["connection"])]
            _set_power_conn(data, nm, src=cooler, tgt=heater,
                            sconn=_next_port(data, cooler, "s"), tconn=_next_port(data, heater, "t"), E_W=E_Q)
            _add_term(nm, f"{cooler}→{heater}", "HeatRecovery", "internal", qh, 0.0, E_Q / 1000.0, None,
                      "heat recovery", note=f"{cooler}（热侧）↔ {heater}（冷侧）")
            notes.append(
                f"热回收对：{cooler}（热侧冷却 {qc:,.1f} kW，{min(tcc['T_in']):.1f}→{max(tcc['T_out']):.1f} °C）↔ "
                f"{heater}（冷侧加热 {qh:,.1f} kW，{min(tch['T_in']):.1f}→{max(tch['T_out']):.1f} °C），"
                f"负荷差 {abs(qc-qh):,.1f} kW（{100*rel:.2f}%），逆流温位可行 → 建立内部热回收连接 {nm}"
                f"（热㶲取热流股热㶲降 {E_Q/1000:.2f} kW；不计入外部公用工程，传热温差㶲损记在冷侧 {heater}）。")
    except Exception as e:
        notes.append(f"热回收对识别失败（忽略，按独立换热器处理）：{e}")

    # 标记热项连接（供 auto_boundary 区分「热输出→E_L」与「轴功输出→E_P」）
    try:
        _cn = data.get('connections') or {}
        for _t in terms:
            _c = _cn.get(str(_t.get('connection') or ''))
            if isinstance(_c, dict):
                _c['_is_heat'] = True
    except Exception:
        pass
    global LAST_HEAT_TERMS
    LAST_HEAT_TERMS = terms
    return notes
