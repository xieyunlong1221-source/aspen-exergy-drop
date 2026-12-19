r"""ExerPy 未内置 Aspen 单元的原生部件模型（注册进 ExerPy component_registry）。

ExerPy 0.2.2 内置的 Aspen 单元只有 Heater / HeatX / Valve / Pump / Compr / Mixer / FSplit /
RStoic / Gen / Motor。本模块把常用但未内置的 Aspen 设备类型补成「原生单元类 + 逐单元㶲平衡式」，
不再一律当通用黑箱：

一、塔类（Aspen 类型 RadFrac / DSTWU / Distl / Extract，精馏塔模型）
    E_F = Σ 进料物流㶲 + Ė_Q,reb，其中 Ė_Q,reb = Q_reb·(1 − T0/T_reb)（再沸热㶲；Q_reb>0 为再沸吸热，
          T_reb 取 Aspen 塔底温度 BOTTOM_TEMP）
    E_P = Σ 出口物流㶲 + 热出㶲（若有冷凝热连接，按公用工程折算后作为出口连接计入 E_P）
    E_D = E_F − E_P；ε = E_P / E_F
    注：吸收/汽提塔没有再沸器时 Ė_Q,reb = 0；反应精馏塔的反应㶲损包含在 E_D 中（化学㶲已计入物流㶲）。

二、分离器类（Aspen 类型 Decanter / Flash2 / Flash3 / Sep / Sep2）
    E_F = Σ 入口物流㶲 + 热入㶲；E_P = Σ 出口物流㶲 + 热出㶲；E_D = E_F − E_P；ε = E_P / E_F
    液液分相（Decanter）、闪蒸（Flash2/Flash3）、组分分离（Sep/Sep2）均按此边界平衡；
    相分离/混合不可逆全部包含在 E_D 中。

三、反应器类（Aspen 类型 RCSTR / RPlug / RBatch / REquil / RGibbs / RYield / RStoic 同口径）
    E_F = Σ 入口物流㶲 + 热入㶲 + 功入；E_P = Σ 出口物流㶲 + 热出㶲 + 功出；E_D = E_F − E_P。
    （化学㶲 e_CH 按 Ahrendts 库自算写回物流；反应不可逆㶲损包含在 E_D 中。）

热项 bb_heat_in_W / bb_heat_out_W 由 blackbox.enrich_heat_terms 从 Aspen 输出（REB_DUTY / COND_DUTY /
TOP_TEMP / BOTTOM_TEMP）读出并折算为热㶲写入 component_data。

端口：Aspen 解析器对未映射的单元类型不分配 connector（None）→ 在 inl/outl 字典里会互相覆盖；
install() 包装 exerpy.analyses._construct_components，给本模块注册类型的无端口连接补唯一端口号。
"""
from __future__ import annotations

import math

_installed = False

EXT_TYPES = (
    "RadFrac", "DSTWU", "Distl", "Extract",
    "Decanter", "Flash2", "Flash3", "Sep", "Sep2",
    "RCSTR", "RPlug", "RBatch", "REquil", "RGibbs", "RYield",
)

_UNIT_FORMULA = {
    "RadFrac": "精馏塔模型 E_F=Σ进料㶲+再沸热㶲[Q_reb(1−T0/T_蒸汽)]（蒸汽温度取 Aspen 公用工程 TIN），E_P=Σ出口物流㶲（含冷凝热连接，若有），E_D=E_F−E_P",
    "DSTWU": "简捷精馏塔，同 RadFrac 精馏塔模型",
    "Distl": "简捷精馏塔，同 RadFrac 精馏塔模型",
    "Extract": "萃取塔，同塔类模型（E_F=Σ进料㶲+热入㶲，E_P=Σ出口㶲）",
    "Decanter": "液液分相器 E_F=Σ入口㶲，E_P=Σ出口㶲，E_D=E_F−E_P",
    "Flash2": "两相闪蒸罐 E_F=Σ入口㶲+热入㶲，E_P=Σ出口(汽+液)㶲+热出㶲，E_D=E_F−E_P",
    "Flash3": "三相闪蒸罐 E_F=Σ入口㶲+热入㶲，E_P=Σ出口㶲+热出㶲，E_D=E_F−E_P",
    "Sep": "组分分离器 E_F=Σ入口㶲，E_P=Σ出口㶲，E_D=E_F−E_P",
    "Sep2": "组分分离器 E_F=Σ入口㶲，E_P=Σ出口㶲，E_D=E_F−E_P",
    "RCSTR": "全混釜反应器 E_F=Σ入口㶲+热入㶲+功入，E_P=Σ出口㶲+热出㶲+功出，E_D=E_F−E_P",
    "RPlug": "平推流反应器，同反应器模型",
    "RBatch": "间歇釜反应器，同反应器模型",
    "REquil": "平衡反应器，同反应器模型",
    "RGibbs": "吉布斯反应器，同反应器模型",
    "RYield": "收率反应器，同反应器模型",
}

def _stream_E(conn):
    if not isinstance(conn, dict):
        return 0.0
    v = conn.get("E")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0.0
    try:
        f = float(v)
    except Exception:
        return 0.0
    return 0.0 if math.isnan(f) else f


def _sum_E(streams):
    return sum(_stream_E(c) for c in (streams or {}).values())


def _register_classes():
    """定义并注册原生单元类（仅在 import 时执行一次）。"""
    from exerpy.components.component import Component, component_registry

    class _ExtBase(Component):
        """扩展单元基类：边界㶲平衡 E_F = Σ入 + 热入；E_P = Σ出 + 热出(按开关)；E_D 差。"""

        DEFAULT_HEAT_OUT_AS_PRODUCT = True

        def __init__(self, **kwargs):
            self.heat_out_as_product = bool(
                kwargs.pop("heat_out_as_product", self.DEFAULT_HEAT_OUT_AS_PRODUCT))
            super().__init__(**kwargs)

        def calc_exergy_balance(self, T0, p0, split_physical_exergy=True):
            e_in = _sum_E(getattr(self, "inl", {}))
            e_out = _sum_E(getattr(self, "outl", {}))
            e_in += float(getattr(self, "bb_heat_in_W", 0.0) or 0.0)
            h_out = float(getattr(self, "bb_heat_out_W", 0.0) or 0.0)
            if h_out and self.heat_out_as_product:
                e_out += h_out
            self.E_F = e_in
            self.E_P = e_out
            self.E_D = e_in - e_out
            self.E_L = 0.0
            self.epsilon = (e_out / e_in) if e_in else float("nan")

        def exergoeconomic_balance(self, T0, chemical_exergy_enabled=False, split_physical_exergy=True):
            """通用成本平衡（与边界㶲平衡同口径）：C_F = Σ入口成本，C_P = Σ出口成本。"""
            import math as _m

            def cc(c):
                if not isinstance(c, dict):
                    return 0.0
                v = 0.0
                if c.get("kind") in ("heat", "power"):
                    v = c.get("C_TOT", c.get("C_out", 0.0)) or 0.0
                else:
                    v = (c.get("C_PH", 0.0) or 0.0)
                    if chemical_exergy_enabled:
                        v += (c.get("C_CH", 0.0) or 0.0)
                try:
                    v = float(v)
                    return 0.0 if _m.isnan(v) else v
                except Exception:
                    return 0.0

            self.C_F = sum(cc(c) for c in (getattr(self, "inl", {}) or {}).values())
            self.C_P = sum(cc(c) for c in (getattr(self, "outl", {}) or {}).values())
            self.c_F = (self.C_F / self.E_F) if self.E_F else float("nan")
            self.c_P = (self.C_P / self.E_P) if self.E_P else float("nan")
            self.C_D = self.c_F * self.E_D if self.c_F == self.c_F else float("nan")
            self.r = ((self.c_P - self.c_F) / self.c_F) if self.c_F else float("nan")
            z = float(getattr(self, "Z_costs", 0.0) or 0.0)
            self.f = z / (z + self.C_D) if (z + self.C_D) else float("nan")

        def aux_eqs(self, A, b, counter, T0, equations, chemical_exergy_enabled, split_physical_exergy=True):
            """通用辅助方程（SPECO 等比成本规则），与 ExerPy 的变量/方程计数匹配：
            - 零㶲出口（E≈0）→ 成本 = 0；其余物料出口：物理份额等比成本（T/M 拆分时 M 另按入口穿透）；
            - 化学㶲：按首个物料入口（E_CH>0）比成本穿透到各物料出口；入口无化学㶲则置 0；
            - 热/功出口：比成本 = 首个物料出口的物理比成本（E≈0 置 0）；
            - 电力输入：ExerPy 的 aux_power_eq 已把所有电力入口比成本拉平，只需系统内第一个有电力入口的单元
              再加一条「电力入口比成本 = 出口物理比成本」定出水平（由 pipeline 在 _ext_tie_power_in 标记）。
            """
            import math as _m

            inl = [c for c in (getattr(self, "inl", {}) or {}).values() if isinstance(c, dict)]
            outl = [c for c in (getattr(self, "outl", {}) or {}).values() if isinstance(c, dict)]
            mat_out = [c for c in outl if (c.get("kind") or "material") == "material"]
            mat_in = [c for c in inl if (c.get("kind") or "material") == "material" and c.get("m", 0)]
            pow_out = [c for c in outl if (c.get("kind") or "material") in ("heat", "power")]
            pow_in = [c for c in inl if (c.get("kind") or "material") in ("heat", "power")]
            if not mat_out:
                return A, b, counter, equations

            def _ev(c, label):
                try:
                    if label == "exergy":
                        return float(c.get("E", 0.0) or 0.0)
                    return float(c.get("m", 0.0) or 0.0) * float(c.get(f"e_{label}", 0.0) or 0.0)
                except Exception:
                    return 0.0

            def _zero_eq(c, label):
                nonlocal counter
                if "CostVar_index" not in c or label not in c["CostVar_index"]:
                    return
                A[counter, c["CostVar_index"][label]] += 1.0
                b[counter] = 0.0
                equations[counter] = {"kind": "aux_zero", "objects": [self.name, c.get("name")], "property": f"c_{label}"}
                counter += 1

            def _eq_specific(ca, la, cb, lb, kind="aux_p_rule"):
                nonlocal counter
                if "CostVar_index" not in ca or "CostVar_index" not in cb:
                    return
                try:
                    ia = ca["CostVar_index"][la]
                    ib = cb["CostVar_index"][lb]
                except Exception:
                    return
                Ea, Eb = _ev(ca, la), _ev(cb, lb)
                A[counter, ia] += (1.0 / Ea) if Ea > 0 else 1.0
                A[counter, ib] += (-1.0 / Eb) if Eb > 0 else -1.0
                b[counter] = 0.0
                equations[counter] = {"kind": kind, "objects": [self.name, ca.get("name"), cb.get("name")],
                                      "property": f"c_{lb}"}
                counter += 1

            labels_phys = ("T", "M") if split_physical_exergy else ("PH",)
            # 1) 零㶲物料出口 → 成本 0
            nz = [c for c in mat_out if _ev(c, "PH") <= 1e-12]
            pos = [c for c in mat_out if _ev(c, "PH") > 1e-12]
            for c in nz:
                for lab in (*labels_phys, *(["CH"] if chemical_exergy_enabled else [])):
                    _zero_eq(c, lab)
            if not pos:
                return A, b, counter, equations
            # 2) 物料出口物理份额等比成本 + M 穿透
            for lab in labels_phys:
                for j in range(1, len(pos)):
                    _eq_specific(pos[0], lab, pos[j], lab)
            if split_physical_exergy and mat_in:
                for c in pos:
                    _eq_specific(mat_in[0], "M", c, "M", kind="aux_f_rule")
            # 3) 化学㶲：首个有化学㶲的入口穿透到各物料出口（无则置 0）
            if chemical_exergy_enabled:
                # 取化学㶲流量最大的物料入口作为穿透基准（避免在回流圈里形成冗余等式）
                ch_in = max(mat_in, key=lambda c: _ev(c, "CH"), default=None)
                if ch_in is not None and _ev(ch_in, "CH") <= 1e-12:
                    ch_in = None
                for c in pos:
                    if ch_in is not None:
                        _eq_specific(ch_in, "CH", c, "CH", kind="aux_f_rule")
                    else:
                        _zero_eq(c, "CH")
            # 4) 热/功出口：与首个物料出口的物理比成本相同（E≈0 置 0）
            anchor_label = "T" if split_physical_exergy else "PH"
            for c in pow_out:
                if _ev(c, "exergy") > 1e-12:
                    _eq_specific(pos[0], anchor_label, c, "exergy")
                else:
                    _zero_eq(c, "exergy")
            return A, b, counter, equations

    class _Column(_ExtBase):
        """塔类（精馏/吸收/汽提/反应精馏）：统一边界㶲平衡（热流由显式连接计入 E_F / E_P）。"""

        DEFAULT_HEAT_OUT_AS_PRODUCT = True

    def _mk(name, base, doc):
        cls = type(name, (base,), {"__doc__": doc, "__module__": __name__})
        component_registry.items[name] = cls
        return cls

    _mk("RadFrac", _Column,
        "精馏/吸收/汽提/反应精馏塔（Aspen RadFrac）：E_F=Σ进料㶲+再沸热㶲；E_P=Σ出口产品㶲；E_D=差。")
    _mk("DSTWU", _Column, "简捷精馏塔（Aspen DSTWU）：同 RadFrac 精馏塔模型。")
    _mk("Distl", _Column, "简捷精馏塔（Aspen Distl）：同 RadFrac 精馏塔模型。")
    _mk("Extract", _Column, "液液萃取塔（Aspen Extract）：E_F=Σ进料㶲+热入㶲；E_P=Σ出口㶲；E_D=差。")
    _mk("Decanter", _ExtBase, "液液分相器（Aspen Decanter）：E_F=Σ入口㶲；E_P=Σ出口㶲；E_D=差。")
    _mk("Flash2", _ExtBase, "两相闪蒸罐（Aspen Flash2）：E_F=Σ入口㶲+热入㶲；E_P=Σ出口㶲+热出㶲；E_D=差。")
    _mk("Flash3", _ExtBase, "三相闪蒸罐（Aspen Flash3）：E_F=Σ入口㶲+热入㶲；E_P=Σ出口㶲+热出㶲；E_D=差。")
    _mk("Sep", _ExtBase, "组分分离器（Aspen Sep）：E_F=Σ入口㶲；E_P=Σ出口㶲；E_D=差。")
    _mk("Sep2", _ExtBase, "组分分离器（Aspen Sep2）：E_F=Σ入口㶲；E_P=Σ出口㶲；E_D=差。")
    for nm, doc in (("RCSTR", "全混釜反应器"), ("RPlug", "平推流反应器"), ("RBatch", "间歇釜反应器"),
                    ("REquil", "平衡反应器"), ("RGibbs", "吉布斯反应器"), ("RYield", "收率反应器")):
        _mk(nm, _ExtBase, f"{doc}（Aspen {nm}）：E_F=Σ入口㶲+热入㶲+功入；E_P=Σ出口㶲+热出㶲+功出；E_D=差。")
    # 覆盖 ExerPy 内置的同名类：继承原类（保留 isinstance / aux_eqs 等判断），仅把㶲平衡换成统一的边界平衡
    def _override(name, doc):
        orig = component_registry.items.get(name)
        if orig is None or orig is _ExtBase:
            return _mk(name, _ExtBase, doc)

        def calc_exergy_balance(self, T0, p0, split_physical_exergy=True):
            e_in = _sum_E(getattr(self, "inl", {}))
            e_out = _sum_E(getattr(self, "outl", {}))
            self.E_F = e_in
            self.E_P = e_out
            self.E_D = e_in - e_out
            self.E_L = 0.0
            self.epsilon = (e_out / e_in) if e_in else float("nan")

        attrs = {"__doc__": doc, "__module__": __name__, "calc_exergy_balance": calc_exergy_balance}
        if name != "Splitter":
            attrs["exergoeconomic_balance"] = _ExtBase.exergoeconomic_balance
            attrs["aux_eqs"] = _ExtBase.aux_eqs
        cls = type(name, (orig,), attrs)
        component_registry.items[name] = cls
        return cls

    _override("SimpleHeatExchanger",
              "加热器/冷却器（单股物流+公用工程热流连接）：E_F=Σ入口㶲+热入㶲；E_P=Σ出口㶲+热出㶲；E_D=差。")
    # 注意：Splitter 不能继承 ExerPy 的 Splitter（否则 ExerPy 把它当零成本分流器、不写成本平衡行，
    # ExerPy 的分流等比成本 aux 会与其 E_D≠0 冲突）；改为独立类，作为普通生产性部件建成本平衡行。
    _mk("Splitter", _ExtBase, "分流器（FSplit）：E_F=Σ入口㶲；E_P=Σ出口㶲；E_D=E_F−E_P。")
    _override("Mixer", "混合器（各入口绝热混合）：E_F=Σ入口㶲；E_P=Σ出口㶲；E_D=E_F−E_P（混合不可逆）。")
    # 透平机械也统一为边界㶲平衡（ExerPy 原模型在出口温度低于进口/环境时会给出 NaN 或 E_F 只算轴功，
    # 与「E_F=Σ入口物流㶲+功入」口径及系统边界不一致）：
    _override("Compressor", "压缩机/膨胀机（Aspen Compr，按物流焓差判向）：耗功时 E_F=Σ入口物流㶲+轴功入㶲、E_P=Σ出口物流㶲；"
                           "做功时 E_F=Σ入口物流㶲、E_P=Σ出口物流㶲+轴功出㶲；E_D=E_F−E_P。")
    _override("Pump", "泵（按物流焓差判向）：耗功时 E_F=Σ入口物流㶲+轴功入㶲、E_P=Σ出口物流㶲；"
                      "做功时 E_F=Σ入口物流㶲、E_P=Σ出口物流㶲+轴功出㶲；E_D=E_F−E_P。")
    _override("Turbine", "透平（按物流焓差判向）：做功时 E_F=Σ入口物流㶲、E_P=Σ出口物流㶲+轴功出㶲；"
                         "耗功时 E_F=Σ入口物流㶲+轴功入㶲、E_P=Σ出口物流㶲；E_D=E_F−E_P。")

    # ExerPy 把 RStoic 一律当燃烧室（要求 ≥2 进料 + 1 出口）；单股进料的 RStoic 反应器会抛错 →
    # 包一层：原燃烧室模型可用时用原模型，抛错则退回通用边界㶲平衡。
    orig_cc = component_registry.items.get("CombustionChamber")
    if orig_cc is not None and not getattr(orig_cc, "_ext_wrapped", False):
        class _CombustionChamber(orig_cc):
            _ext_wrapped = True

            def calc_exergy_balance(self, T0, p0, split_physical_exergy=True):
                try:
                    return orig_cc.calc_exergy_balance(self, T0, p0, split_physical_exergy)
                except Exception:
                    e_in = _sum_E(getattr(self, "inl", {}))
                    e_out = _sum_E(getattr(self, "outl", {}))
                    self.E_F = e_in
                    self.E_P = e_out
                    self.E_D = e_in - e_out
                    self.E_L = 0.0
                    self.epsilon = (e_out / e_in) if e_in else float("nan")

        _CombustionChamber.__name__ = "CombustionChamber"
        _CombustionChamber.__qualname__ = "CombustionChamber"
        component_registry.items["CombustionChamber"] = _CombustionChamber


def _assign_ext_ports(component_data, connection_data):
    """统一整理连接端口号：

    1) 扩展单元类型（RadFrac/Decanter/…）与 Aspen 解析器未映射类型的连接 connector 为 None → 按出现顺序补唯一端口；
    2) 任何部件出现多条连接占用同一端口（如 Aspen Heater 多股进料都映射到 F(IN)=0）→ 保留第一条，
       其余改派到空闲端口（否则 ExerPy 的 inl/outl 字典会互相覆盖、丢失流股）。
    """
    used_all: dict = {}
    for conn in (connection_data or {}).values():
        if not isinstance(conn, dict):
            continue
        for ck, pk in (("source_component", "source_connector"), ("target_component", "target_connector")):
            comp = conn.get(ck)
            if comp is None:
                continue
            key = ("s" if ck.startswith("source") else "t", comp)
            port = conn.get(pk)
            if isinstance(port, int):
                used_all.setdefault(key, set()).add(port)
    nextp = {k: (max(v) + 1 if v else 0) for k, v in used_all.items()}
    seen: dict = {}
    for conn in (connection_data or {}).values():
        if not isinstance(conn, dict):
            continue
        for ck, pk in (("source_component", "source_connector"), ("target_component", "target_connector")):
            comp = conn.get(ck)
            if comp is None:
                continue
            key = ("s" if ck.startswith("source") else "t", comp)
            seen.setdefault(key, set())
            port = conn.get(pk)
            if isinstance(port, int) and port not in seen[key]:
                seen[key].add(port)
                continue
            np_ = nextp.get(key, 0)
            nextp[key] = np_ + 1
            seen[key].add(np_)
            conn[pk] = np_


def install():
    """注册扩展单元类并包装 _construct_components（幂等）。"""
    global _installed
    if _installed:
        return True
    _register_classes()
    import exerpy.analyses as _ea

    orig = _ea._construct_components

    def patched(component_data, connection_data, Tamb):
        _assign_ext_ports(component_data, connection_data)
        return orig(component_data, connection_data, Tamb)

    _ea._construct_components = patched
    _installed = True
    return True


def classify(component_data):
    """返回 (ext, blackbox)：本模块已建模的类型 {type: [names]} 与仍未识别（走通用黑箱）的类型。"""
    from exerpy.components.component import component_registry
    ext, bb = {}, {}
    for ctype, insts in (component_data or {}).items():
        if not isinstance(insts, dict) or not insts:
            continue
        names = [str(k) for k in insts.keys()]
        if ctype in EXT_TYPES:
            ext[ctype] = names
        elif component_registry.items.get(ctype) is None and ctype != "BlackBox":
            bb[ctype] = names
    return ext, bb


def describe_units(ext: dict) -> str:
    """把 {type: [names]} 汇总为一句中文说明（含各类型模型式要点）。"""
    parts = []
    for ctype, names in ext.items():
        parts.append(f"{ctype}（{', '.join(names)}）")
    head = "已扩展 ExerPy 未内置单元（按单元类型建模）：" + "；".join(parts) + "。"
    formulas = []
    for ctype in ext:
        f = _UNIT_FORMULA.get(ctype)
        if f and f not in formulas:
            formulas.append(f"{ctype}：{f}")
    return head + ("模型：" + "；".join(formulas) + "。" if formulas else "")
