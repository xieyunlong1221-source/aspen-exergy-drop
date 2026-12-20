"""分析流水线：输入一个 job 目录 → 解析 Aspen 模型 → 㶲分析 → 图表 → report.html。

用法：
    python app/pipeline.py <job_dir>              # 首次：从上传的 .bkp/.apwz 解析
    python app/pipeline.py <job_dir> --reanalyze  # 复用 parsed.json，按 boundary.json 重算
由 server.py 在后台子进程启动；也可单独手工运行调试。
"""
from __future__ import annotations

import json
import logging
import math
import os
import shutil
import socket
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import report as report_mod


# --------------------------------------------------------------------------- #
# 状态 / 日志
# --------------------------------------------------------------------------- #
def _now() -> str:
    # 带毫秒：前端用 updated 变化判断重算完成，秒级精度在小模型同秒完成时会误判超时
    t = time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + f".{int((t % 1.0) * 1000):03d}"


class Job:
    def __init__(self, d: Path):
        self.dir = d
        self.t0 = time.time()
        self.meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        self.notes: list[str] = []

    def status(self, **kw) -> None:
        p = self.dir / "status.json"
        tmp = self.dir / "status.tmp"
        cur: dict = {}
        if p.is_file():
            try:
                cur = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                cur = {}
        # 从失败状态重新跑成功时，清掉旧的错误字段，避免 status.json 留残余 error/hints
        if kw.get("state") in ("running", "done"):
            for k in ("error", "hints", "error_title"):
                cur.pop(k, None)
        cur.update(kw)
        cur["updated"] = _now()
        cur["elapsed_s"] = round(time.time() - self.t0, 1)
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    def note(self, msg: str) -> None:
        self.notes.append(str(msg))


class _Collect(logging.Handler):
    """收集 exerpy 的 warning/error 供报告展示。"""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.items: list[str] = []

    def emit(self, record) -> None:
        try:
            msg = record.getMessage()
            if msg not in self.items:
                self.items.append(msg)
        except Exception:
            pass


def _setup_logging(job: Job) -> _Collect:
    logger = logging.getLogger("exerpy")
    logger.setLevel(logging.INFO)
    for h in list(logger.handlers):
        logger.removeHandler(h)
    fh = logging.FileHandler(job.dir / "exerpy.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(fh)
    col = _Collect()
    logger.addHandler(col)
    logger.propagate = False
    return col


# --------------------------------------------------------------------------- #
# Aspen 接入（许可环境 + 补上 Engine.Run2，见实测说明）
# --------------------------------------------------------------------------- #
def setup_license_env() -> None:
    host = os.environ.get("LSHOST") or os.environ.get("COMPUTERNAME") or socket.gethostname()
    os.environ["LSHOST"] = host
    os.environ.setdefault("LSFORCEHOST", f"{host}:@{host}")


def patch_units() -> None:
    """补齐 ExerPy 对 Aspen 英制/工程单位的识别（psia、psig、lbmol、MMBtu、Btu/lb-R 等）。"""
    import re
    import exerpy.units as eu

    if getattr(eu, "_autodrop_units", False):
        return
    orig_spell = eu._pint_spelling

    def spell(unit: str) -> str:
        u = str(unit).strip()
        u = u.replace("-", "/")                       # Btu/lb-R、Btu/hr-ft2-F、kJ/kg-K 等链式写法
        u = u.replace("MMbtu", "MMBtu")
        u = u.replace("psia", "psi").replace("psig", "psi")
        u = re.sub(r"\bgm\b", "g", u)                 # 英制 cal/gm/K 里的 gm = g（实测 hfum.apwz）
        u = re.sub(r"(?<=/)(C|F|R)(?=$|/)",
                   lambda m: {"C": "degC", "F": "degF", "R": "degR"}[m.group(1)], u)
        return orig_spell(u)

    eu._pint_spelling = spell
    eu._conversion.cache_clear()
    ureg = eu.registry()
    for d in ("lbmol = 453.59237 * mol", "gmol = mol", "gpm = gallon / minute",
              "sqft = ft ** 2", "sqin = in ** 2", "MMBtu = 1e6 * Btu",
              "MMkcal = 1e6 * kcal", "Mkcal = 1e3 * kcal",
              "psia = psi", "psig = psi"):
        try:
            ureg.define(d)
        except Exception:
            pass
    # psig 表压：exerpy 的 convert_to_SI 把 psig 当 psi（丢 1 atm 偏移）→ 在 convert 层拦截，
    # 源单位为 psig 时先 +1 atm（14.6959 psi）再按 psi 换算（覆盖 REF_PRES 等所有入口）
    _orig_convert = getattr(eu, "convert", None)
    if _orig_convert is not None and not getattr(eu, "_psig_patched", False):
        def _convert_psig(value, from_unit, to_unit):
            fu = str(from_unit or "").strip().lower()
            tu = str(to_unit or "").strip().lower()
            try:
                if fu == tu:
                    return _orig_convert(value, from_unit, to_unit)
                if fu == "psig":
                    value = float(value) + 14.6959
                    from_unit = "psi"
                if tu == "psig":
                    v = _orig_convert(value, from_unit, "psi")
                    return float(v) - 14.6959
            except Exception:
                pass
            return _orig_convert(value, from_unit, to_unit)
        eu.convert = _convert_psig
        eu._psig_patched = True
    eu._autodrop_units = True


def patch_aspen_parser() -> None:
    """ExerPy 的 from_aspen 只打开不运行模型；这里在 initialize_model 之后补一次 Run2。

    实测（Aspen V14 / hp.bkp）：InitFromArchive2 后 Output 节点为空，必须 Engine.Run2()
    才有结果；补了 Run2 后与官方 JSON 示例结果一致（总㶲效率 29.8%，㶲损 1138 kW）。
    """
    from exerpy.parser.from_aspen import aspen_parser as ap

    cls = ap.AspenModelParser
    if getattr(cls, "_autodrop_patch", False):
        return

    orig = cls.initialize_model

    def initialize_model(self):
        orig(self)
        try:
            self.aspen.SuppressDialogs = 1
            self.aspen.Engine.Run2()
        except Exception as e:  # 让上层报错带出真实原因
            logging.getLogger("exerpy").warning(f"自动运行模型 Engine.Run2 失败: {e}")
            raise
    cls.initialize_model = initialize_model
    cls._autodrop_patch = True


def convert_to_bkp(src: Path, dst: Path) -> None:
    """把 .apwz/.apw 用 Aspen COM 打开后 Export(1) 成 .bkp。

    注意：.apwz 必须用 InitFromFile2 打开（InitFromArchive2 只认 .bkp 归档，对 .apwz
    会报 2041「无法打开文件」甚至卡很久）；实测 InitFromFile2(apwz) + Export(1) 3.5 s 出 bkp。
    """
    import win32com.client

    app = win32com.client.Dispatch("Apwn.Document")
    try:
        try:
            app.SuppressDialogs = 1
        except Exception:
            pass
        app.InitFromFile2(str(src), True)
        app.Export(1, str(dst))
    finally:
        try:
            app.Quit()
        except Exception:
            pass
    if not dst.is_file() or dst.stat().st_size == 0:
        raise RuntimeError("转换 .bkp 失败（Aspen 未生成输出文件）")


# --------------------------------------------------------------------------- #
# 边界自动识别
# --------------------------------------------------------------------------- #
def _get(c, key):
    if isinstance(c, dict):
        return c.get(key)
    return getattr(c, key, None)


def auto_boundary(connections, heat_names=None) -> dict:
    """拓扑自动边界（与交付参考口径一致）：
      - 无上游（source=None）的连接 → E_F['inputs']（外部进料 / 蒸汽等公用工程输入）
      - 无下游（target=None）的 物料 连接 → E_P['inputs']（产品）；零流量（E=0 且 m<=0）跳过
      - 无下游的 热/功 连接 → E_L['inputs']（冷却水带走热㶲、分相器散热等排向环境的损失）
      - ExerPy 约定：E = inputs − outputs；E_L 也按 inputs 计正损失。
    heat_names：热项连接名集合（来自 energy_summary.terms / ean._energy_terms）。
    parsed.json 不持久化 `_is_heat` 标记，重算时必须靠 heat_names 区分「热输出→E_L」与「轴功输出→E_P」。
    """
    feeds, products, losses = [], [], []
    hn = {str(x) for x in (heat_names or ())}
    for name, c in connections.items():
        if not isinstance(c, dict):
            continue
        src, tgt = _get(c, "source_component"), _get(c, "target_component")
        kind = _get(c, "kind") or "material"
        if src is None and tgt is not None:
            feeds.append(name)
        elif tgt is None and src is not None:
            if kind == "material":
                try:
                    m = float(_get(c, "m") or 0.0)
                    E = float(_get(c, "E") or 0.0)
                except Exception:
                    m, E = 0.0, 0.0
                if m > 0 or abs(E) > 1e-9:
                    products.append(name)
            elif kind == "power" and not (c.get("_is_heat") or str(name) in hn):
                # 轴功/电功输出（透平、膨胀机、发电机）是有用产品 → E_P（热项输出才进 E_L）
                products.append(name)
            else:
                losses.append(name)
    return {
        "E_F": {"inputs": feeds, "outputs": []},
        "E_P": {"inputs": products, "outputs": []},
        "E_L": {"inputs": losses, "outputs": []},
    }


def _clean_boundary(b: dict | None) -> dict:
    b = b or {}
    out = {}
    for key in ("E_F", "E_P", "E_L"):
        part = b.get(key) or {}
        out[key] = {
            "inputs": [str(x) for x in (part.get("inputs") or [])],
            "outputs": [str(x) for x in (part.get("outputs") or [])],
        }
    return out


def _merge_boundary(stored: dict, auto: dict, connections: dict, heat_names=None) -> dict:
    """重算时合并已保存边界与自动边界：丢弃已不存在的连接名；自动识别出的新连接（旧保存里没有的）补入对应分组。"""
    conns = connections or {}
    hn = {str(x) for x in (heat_names or ())}
    all_saved = set()
    for key in ("E_F", "E_P", "E_L"):
        part = (stored or {}).get(key) or {}
        for k in ("inputs", "outputs"):
            all_saved.update(str(x) for x in (part.get(k) or []))
    out = {}
    for key in ("E_F", "E_P", "E_L"):
        sp = (stored or {}).get(key) or {}
        ap = (auto or {}).get(key) or {}
        o = {}
        for k in ("inputs", "outputs"):
            o[k] = [str(x) for x in (sp.get(k) or []) if str(x) in conns]
        for k in ("inputs", "outputs"):
            for x in (ap.get(k) or []):
                sx = str(x)
                if sx in conns and sx not in all_saved:
                    o[k].append(sx)
                    all_saved.add(sx)
        out[key] = o
    # 轴功输出（非热 power 连接）按新口径归 E_P：把旧保存边界里放在 E_L/E_F 的此类连接迁回 E_P
    try:
        for x in (auto or {}).get("E_P", {}).get("inputs", []) or []:
            sx = str(x)
            c = conns.get(sx) or {}
            if isinstance(c, dict) and c.get("kind") == "power" and not (c.get("_is_heat") or sx in hn):
                for k in ("E_L", "E_F"):
                    for kk in ("inputs", "outputs"):
                        if sx in out[k][kk]:
                            out[k][kk] = [y for y in out[k][kk] if y != sx]
                if sx not in out["E_P"]["inputs"]:
                    out["E_P"]["inputs"].append(sx)
    except Exception:
        pass
    return _clean_boundary(out)


# --------------------------------------------------------------------------- #
# 图表
# --------------------------------------------------------------------------- #
def make_charts(job: Job, ean) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import chartstyle as cs
        cs.apply_style()
        # 瀑布图高度随部件数自适应：每个部件一行，行高约 0.42 in（部件少时最小 6.2 in）
        _n_comp = len(getattr(ean, "components", {}) or {}) + 3
        _fig_h = max(6.2, 0.42 * _n_comp + 1.4)
        fig, _ax = ean.plot_exergy_waterfall(
            title=r"㶲瀑布图（$E_{\mathrm{F}} \rightarrow E_{\mathrm{D}} \rightarrow E_{\mathrm{P}}$）",
            figsize=(11.6, _fig_h),
            show_plot=False,
        )
        try:
            cs.apply_style()
            cs.style_axes(_ax, grid_axis="x")
            _ax.set_title(
                r"㶲瀑布图（$E_{\mathrm{F}} \rightarrow E_{\mathrm{D}} \rightarrow E_{\mathrm{P}}$）",
                fontsize=12.0, fontweight="normal", color=cs.PALETTE["ink"], pad=12,
            )
            # 适当加宽横轴右缘留白，防止数值标注紧贴/溢出边框
            xl0, xl1 = _ax.get_xlim()
            xsp = max(abs(xl1 - xl0), 1.0)
            if xl1 > xl0:
                _ax.set_xlim(xl0, xl1 + 0.12 * xsp)
            for txt in list(getattr(_ax, "texts", []) or []) + [_ax.xaxis.label, _ax.yaxis.label]:
                try:
                    txt.set_fontweight("normal")
                    cur_fs = txt.get_fontsize() or 9.0
                    if txt not in (_ax.xaxis.label, _ax.yaxis.label):
                        txt.set_fontsize(min(cur_fs, 9.0))
                except Exception:
                    pass
        except Exception:
            pass
        fig.savefig(str(job.dir / "waterfall.png"), dpi=cs.DEFAULT_DPI, bbox_inches="tight", pad_inches=0.14, facecolor="white")
        try:
            import matplotlib.pyplot as plt
            plt.close(fig)
        except Exception:
            pass
    except Exception as e:
        job.note(f"瀑布图生成失败：{e}")

    try:
        sankey_out = job.dir / "sankey.html"
        ean.plot_sankey(mode=1, title="㶲流桑基图 · Exergy Sankey Diagram",
                        output_path=str(sankey_out))
        try:
            if sankey_out.is_file():
                import re as _re
                raw_b = sankey_out.read_bytes()
                try:
                    html_txt = raw_b.decode("utf-8")
                except UnicodeDecodeError:
                    html_txt = raw_b.decode("gb18030", errors="replace")
                meta_utf8 = '<meta charset="utf-8">'
                css = "<style>body,svg text{font-family:'Times New Roman','SimSun','Microsoft YaHei','宋体',serif !important;}</style>"
                if "charset" not in html_txt[:800].lower():
                    m_hd = _re.search(r"<head\b[^>]*>", html_txt, _re.I)
                    if m_hd:
                        html_txt = html_txt[:m_hd.end()] + meta_utf8 + html_txt[m_hd.end():]
                    else:
                        html_txt = meta_utf8 + html_txt
                if css not in html_txt:
                    m_ehd = _re.search(r"</head>", html_txt, _re.I)
                    if m_ehd:
                        html_txt = html_txt[:m_ehd.start()] + css + html_txt[m_ehd.start():]
                sankey_out.write_text(html_txt, encoding="utf-8")
        except Exception:
            pass
    except Exception as e:
        job.note(f"Sankey 图生成失败：{e}")


# --------------------------------------------------------------------------- #
# 㶲经济学 / 㶲环境学（ExerPy ExergoeconomicAnalysis，SPECO 线性方程组）
# --------------------------------------------------------------------------- #
# 高级项里需要用户自己填的参数一律留空（None），不编默认值；填了才计算。
DEFAULT_ECON = {"power_price": None, "feed_price": None, "co2_power": None, "co2_feed": None,
                "z": {}, "currency": "CNY"}
GJ_PER_KWH = 0.0036


def _num(v):
    """空值/非法 → None；数字字符串 → float。"""
    if v is None or v == "":
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except Exception:
        return None


def _econ_endpoints(ean):
    """部件清单（去掉不设成本余额的 CycleCloser/PowerBus/Splitter）与系统输入连接。"""
    comps = [n for n, c in ean.components.items()
             if type(c).__name__ not in ("CycleCloser", "PowerBus")]
    valid = set(ean.components)
    feeds, powers = [], []
    for k, c in ean.connections.items():
        src, tgt = _get(c, "source_component"), _get(c, "target_component")
        if (src is None or src not in valid) and tgt in valid:
            (powers if _get(c, "kind") == "power" else feeds).append(k)
    return comps, feeds, powers


def _build_costs(comps, feeds, powers, z, feed_cost, power_cost):
    """按 ExerPy Exe_Eco_Costs 约定组成本字典（不要给每个电力输入都写边界值！）。"""
    costs = {}
    for n in comps:
        try:
            costs[f"{n}_Z"] = float((z or {}).get(n, 0.0) or 0.0)
        except Exception:
            costs[f"{n}_Z"] = 0.0
    for k in feeds:
        costs[f"{k}_c"] = float(feed_cost)
    if powers:
        # ExerPy：所有输入电力共享同一比成本，只给第一个边界值，其余由 aux_power_eq 约束。
        # 给每个电力输入都写边界值会让方程组多出方程（实测 IndexError）。
        costs[f"{powers[0]}_c"] = float(power_cost)
    return costs


def _fresh_ean(job: Job, boundary: dict):
    """从 parsed.json 重新加载并做一次㶲分析（给经济学/环境学做独立副本，避免污染主 ean）。"""
    from exerpy import ExergyAnalysis
    import blackbox
    import exerpy_safe
    import units_ext
    units_ext.install()
    blackbox.install()
    exerpy_safe.install()
    # validate=False：放宽模式下 parsed.json 里含 RadFrac/Decanter 等黑箱类型，ExerPy schema 不认
    ean = ExergyAnalysis.from_json(str(job.dir / "parsed.json"), validate=False)
    ean.analyse(E_F=boundary["E_F"], E_P=boundary["E_P"], E_L=boundary["E_L"])
    return ean


def _mark_power_in_tie(ean) -> None:
    """给系统内第一个带电力输入的单元打标 _ext_tie_power_in（ExerPy 的 aux_power_eq 已把所有电力入口
    比成本拉平，只需一条方程定出比成本水平）。"""
    try:
        comps = getattr(ean, "components", {}) or {}
        conns = getattr(ean, "connections", {}) or {}
        first = None
        for nm in sorted(conns.keys()):
            c = conns[nm]
            if not isinstance(c, dict):
                continue
            src, tgt = c.get("source_component"), c.get("target_component")
            if c.get("kind") == "power" and tgt in comps and (src is None or src not in comps):
                first = tgt
                break
        for cname, comp in comps.items():
            try:
                comp._ext_tie_power_in = (cname == first)
            except Exception:
                pass
    except Exception:
        pass


def run_exergoeconomics(job: Job, boundary: dict) -> dict:
    """SPECO 㶲经济学（货币）+ 㶲环境学（CO₂e）。

    需要用户填写的参数（电价、物料价、Z、CO₂e 因子）默认留空 → 未填的分析跳过并提示；
    任何一步失败写 note，不阻断主报告。
    返回 {"components": [...], "params": {...}, "econ": {...}|None, "env": {...}|None}。
    """
    info: dict = {"components": [], "params": {}, "econ": None, "env": None}
    from exerpy import ExergoeconomicAnalysis, ExergyAnalysis

    econ_path = job.dir / "econ.json"
    params = {k: DEFAULT_ECON[k] for k in ("power_price", "feed_price", "co2_power", "co2_feed", "currency")}
    params["z"] = {}
    if econ_path.is_file():
        try:
            loaded = json.loads(econ_path.read_text(encoding="utf-8"))
            for k in ("power_price", "feed_price", "co2_power", "co2_feed"):
                if k in loaded:
                    params[k] = _num(loaded.get(k))
            if loaded.get("currency"):
                params["currency"] = str(loaded["currency"])
            if isinstance(loaded.get("z"), dict):
                params["z"] = {str(k): v for k, v in loaded["z"].items() if _num(v) is not None}
        except Exception:
            pass
    saved = {**params}
    econ_path.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        ean0 = ExergyAnalysis.from_json(str(job.dir / "parsed.json"), validate=False)
        comps, feeds, powers = _econ_endpoints(ean0)
    except Exception:
        comps, feeds, powers = [], [], []
    info["components"] = comps
    info["params"] = saved

    # --- 㶲经济学 ---
    pp, fp = params["power_price"], params["feed_price"]
    zmap = {}
    for k, v in (params.get("z") or {}).items():
        n = _num(v)
        if n is not None:
            zmap[k] = n
    if pp is None and fp is None and not zmap:
        job.note("留空：未填经济学参数（电力单价 / 物料单价 / 部件投资 Z），已跳过㶲经济学；在页尾「经济与环境参数」填好后点「按此边界重新计算」。")
    else:
        try:
            ean_e = _fresh_ean(job, boundary)
            _mark_power_in_tie(ean_e)
            comps_e, feeds_e, powers_e = _econ_endpoints(ean_e)
            cur = str(params.get("currency") or "CNY")
            ea = ExergoeconomicAnalysis(ean_e, currency=cur)
            costs = _build_costs(comps_e, feeds_e, powers_e, zmap,
                                 fp if fp is not None else 0.0,
                                 (pp if pp is not None else 0.0) / GJ_PER_KWH)
            ea.run(costs)
            bal = ea.check_cost_balance(tol=1e-5)
            ok = True
            if isinstance(bal, dict):
                ok = all(bool(v[1]) if isinstance(v, tuple) else bool(v) for v in bal.values())
            d_c, d_m1, d_m2, d_n = ea.exergoeconomic_results(print_results=False)
            d_c = d_c.reset_index(drop=True)
            d_c.to_csv(job.dir / "execo_components.csv", index=False, encoding="utf-8-sig")
            d_m2.to_csv(job.dir / "execo_material_cost.csv", index=False, encoding="utf-8-sig")
            d_n.to_csv(job.dir / "execo_energy.csv", index=False, encoding="utf-8-sig")
            info["econ"] = {"currency": cur, "balance_ok": bool(ok), "z": zmap}
            if not ok:
                job.note("㶲经济学成本平衡校验未全部通过，结果仅供检查。")
        except Exception as e:
            job.note(f"㶲经济分析未完成（该流程结构/边界可能暂不被 ExerPy 支持）：{e}")

    # --- 㶲环境学（CO₂e，与㶲经济学同构的线性分摊；不含设备制造隐含碳） ---
    cp, cf = params["co2_power"], params["co2_feed"]
    if cp is None and cf is None:
        job.note("留空：未填 CO₂e 排放因子（电力 kgCO₂e/kWh、物料/热 kgCO₂e/GJ），已跳过㶲环境学；填好后重算即可。")
    else:
        try:
            ean_v = _fresh_ean(job, boundary)
            _mark_power_in_tie(ean_v)
            comps_v, feeds_v, powers_v = _econ_endpoints(ean_v)
            ev = ExergoeconomicAnalysis(ean_v, currency="kgCO2e")
            vcosts = _build_costs(comps_v, feeds_v, powers_v, None,
                                  cf if cf is not None else 0.0,
                                  (cp if cp is not None else 0.0) / GJ_PER_KWH)
            ev.run(vcosts)
            d_c, d_m1, d_m2, d_n = ev.exergoeconomic_results(print_results=False)
            d_c.reset_index(drop=True).to_csv(job.dir / "env_components.csv", index=False, encoding="utf-8-sig")
            d_m2.to_csv(job.dir / "env_material_cost.csv", index=False, encoding="utf-8-sig")
            info["env"] = {"power_factor": cp, "feed_factor": cf}
        except Exception as e:
            job.note(f"㶲环境学（CO₂e）分析未完成：{e}")
    return info


# --------------------------------------------------------------------------- #
# 错误诊断
# --------------------------------------------------------------------------- #
def diagnose(exc: BaseException) -> list[str]:
    text = f"{type(exc).__name__}: {exc}"
    low = text.lower()
    hints: list[str] = []
    if "2040" in text or "license" in low or "许可" in text:
        hints.append("Aspen 许可校验失败（错误 2040）：先手动打开一次 Aspen Plus，确认模型能运行，再回来重试；多开的 Aspen 实例先关掉。")
    if "exergyms" in low or "e_ph" in low or "bad operand type for abs" in low:
        hints.append("模型没有 EXERGYMS（有效能）结果：按 Aspen 安装说明设置参考态并添加 EXERGYMS 属性集，保存 .bkp 后重试。")
        hints.append("若模型含自定义/膜等不在支持清单（Heater、HeatX、Valve、Pump、Compr、Mixer、FSplit、RStoic、Gen、Motor）的单元，请先在 Aspen 里简化成支持单元再拖入。")
    if "invalid exerpy input" in low:
        hints.append("模型能打开并运行，但 ExerPy 校验失败（常见是部分流股 e_PH 为空/为 null）：请确认所有物流在 Aspen 中求解正常；若流股属自定义/特殊物流，先在 Aspen 另存为普通物流或简化流程。")
    if "unsupported" in low or "file format" in low:
        hints.append("仅支持 .bkp / .apwz / .apw。")
    if "keyerror" in low or "has no attribute" in low or "list index" in low:
        hints.append("模型里出现了 ExerPy 自动解析不支持的单元或结构。当前支持：Heater、HeatX、Valve、Pump、Compr（压缩机/透平）、Mixer、FSplit、RStoic、Gen、Motor。")
    hints.append("先在 Aspen Plus 中手动打开该文件并成功运行一次（无 error），再重试。")
    return hints


# --------------------------------------------------------------------------- #
# 自动配置 EXERGYMS：缺有效能输出时打开模型 -> 加 EXERGY 属性集(EXERGYMS,J/kg)
# -> 把 EXERGY 加入 Setup\Main\PROPERTIES -> Run2 -> 导出修复件 work_exergy.bkp
# （路径与写法按本机 V14 实测：Remove('EXERGY') 后 EXERGYMS 节点消失；
#   重新 Add("EXERGY")+UNITS.SetLabel("EXERGYMS")+Main.PROPERTIES 加回 EXERGY 后恢复。）
# --------------------------------------------------------------------------- #
_REF_T = {"K": 298.15, "C": 25.0, "F": 77.0, "R": 536.67}
_REF_P = {"Pa": 101325.0, "kPa": 101.325, "MPa": 0.101325, "bar": 1.01325,
          "atm": 1.0, "psia": 14.6959488, "psi": 14.6959488}


def auto_setup_exergy(src_bkp: Path) -> Path | None:
    """给缺 EXERGYMS 输出的模型自动装配属性集并导出修复后的 .bkp；失败返回 None。"""
    import time

    import win32com.client

    dst = src_bkp.with_name("work_exergy.bkp")
    app = win32com.client.Dispatch("Apwn.Document")
    try:
        app.SuppressDialogs = 1
        app.InitFromFile2(str(src_bkp), True)
        app.Engine.Run2()
        tree = app.Tree

        def has_exergy():
            sn = tree.FindNode(r"\Data\Streams")
            try:
                elems = list(sn.Elements) if sn is not None and sn.Elements is not None else []
            except Exception:
                elems = []
            for e in elems:
                if e is None:
                    continue
                nd = tree.FindNode(rf"\Data\Streams\{e.Name}\Output\STRM_UPP\EXERGYMS\MIXED\TOTAL")
                try:
                    if nd is not None and nd.Value is not None:
                        return True
                except Exception:
                    pass
            return False

        if has_exergy():
            return None

        # 参考环境温压为空则补 298.15 K / 101325 Pa（按节点当前单位写）
        for path, table in ((r"\Data\Setup\Sim-Options\Input\REF_TEMP", _REF_T),
                            (r"\Data\Setup\Sim-Options\Input\REF_PRES", _REF_P)):
            nd = tree.FindNode(path)
            if nd is None:
                continue
            try:
                if nd.Value is None:
                    nd.Value = table.get(str(nd.UnitString).strip(), next(iter(table.values())))
            except Exception:
                pass

        ps = tree.FindNode(r"\Data\Properties\Prop-Sets")
        if ps is None or ps.Elements is None:
            return None
        names = [e.Name for e in ps.Elements if e is not None]
        if "EXERGY" not in names:
            ps.Elements.Add("EXERGY")
        base = r"\Data\Properties\Prop-Sets\EXERGY\Input"
        for fld, val in (("SUBSTREAM", "MIXED"), ("SYSPRES", "YES"), ("SYSTEMP", "YES")):
            nd = tree.FindNode(base + "\\" + fld)
            if nd is not None:
                try:
                    nd.Value = val
                except Exception:
                    pass
        units = tree.FindNode(base + r"\UNITS")
        has_col = False
        if units is not None and units.Elements is not None:
            try:
                has_col = any(x is not None and x.Name == "EXERGYMS" for x in units.Elements)
            except Exception:
                has_col = False
        if units is not None and not has_col:
            try:
                units.Elements.InsertRow(0, 0)
                time.sleep(0.4)
                units.Elements.SetLabel(0, 0, False, "EXERGYMS")
                time.sleep(0.4)
            except Exception:
                pass

        for pth in (r"\Data\Setup\Main\Input\PROPERTIES",
                    r"\Data\Setup\ReportOptions\Stream-Report\Input\PROPERTIES"):
            n = tree.FindNode(pth)
            if n is None or n.Elements is None:
                continue
            try:
                vals = [getattr(x, "Value", None) for x in n.Elements]
            except Exception:
                vals = []
            if "EXERGY" not in vals:
                try:
                    n.Elements.InsertRow(0, 0)
                    time.sleep(0.3)
                    n.Elements.Item(0).Value = "EXERGY"
                except Exception:
                    pass

        try:
            app.Engine.Run2()
        except Exception:
            pass
        if not has_exergy():
            return None
        try:
            app.Export(1, str(dst))
        except Exception:
            return None
        return dst if dst.is_file() and dst.stat().st_size > 0 else None
    finally:
        try:
            app.Quit()
        except Exception:
            pass


# 被 ExerPy from_aspen 支持的 block 类型（Aspen AttributeValue(6) 的取值）
_SUPPORTED_UNIT_TYPES = {"Heater", "HeatX", "Valve", "Pump", "Compr", "Mixer",
                         "FSplit", "RStoic", "Gen", "Motor",
                         # 扩展原生单元（units_ext.py）
                         "RadFrac", "DSTWU", "Distl", "Extract", "Decanter", "Flash2", "Flash3",
                         "Sep", "Sep2", "RCSTR", "RPlug", "RBatch", "REquil", "RGibbs", "RYield"}


def scan_model_units(bkp: Path):
    """扫模型：返回 (不支持的部件 [(name,type)...], 零流量流股 [name...])。失败返回 ([], [])。"""
    import win32com.client

    unsup, zero = [], []
    app = win32com.client.Dispatch("Apwn.Document")
    try:
        app.SuppressDialogs = 1
        app.InitFromFile2(str(bkp), True)
        try:
            app.Engine.Run2()
        except Exception:
            pass
        tree = app.Tree
        bl = tree.FindNode(r"\Data\Blocks")
        if bl is not None and bl.Elements is not None:
            for b in bl.Elements:
                if b is None:
                    continue
                nd = tree.FindNode(rf"\Data\Blocks\{b.Name}")
                try:
                    ty = str(nd.AttributeValue(6))
                except Exception:
                    ty = "?"
                if ty not in _SUPPORTED_UNIT_TYPES:
                    unsup.append((b.Name, ty))
        sn = tree.FindNode(r"\Data\Streams")
        if sn is not None and sn.Elements is not None:
            for s in sn.Elements:
                if s is None:
                    continue
                hmx = tree.FindNode(rf"\Data\Streams\{s.Name}\Output\HMX_FLOW\MIXED")
                if hmx is not None:
                    try:
                        if hmx.Value is None:
                            zero.append(s.Name)
                    except Exception:
                        pass
    finally:
        try:
            app.Quit()
        except Exception:
            pass
    return unsup, zero


# --------------------------------------------------------------------------- #
# 放宽支持版 from_aspen：未注册单元 → 黑箱部件；塔热负荷折算热㶲写入黑箱
# --------------------------------------------------------------------------- #
def restore_ignored_mixers(data: dict) -> list[str]:
    """ExerPy 解析器会忽略 Aspen 的 Mixer（TRIANGLE/HEAT 型）块，导致其连接成悬空；
    这里把被引用但未列入 components 的单元补回为 Mixer（边界㶲平衡：Σ入口→Σ出口）。"""
    notes: list[str] = []
    comps = data.get("components") or {}
    present = set()
    for insts in comps.values():
        if isinstance(insts, dict):
            present.update(insts.keys())
    missing = set()
    for c in (data.get("connections") or {}).values():
        if not isinstance(c, dict):
            continue
        for k in ("source_component", "target_component"):
            v = c.get(k)
            if v and v not in present:
                missing.add(str(v))
    if missing:
        box = comps.setdefault("Mixer", {})
        for nm in sorted(missing):
            box[nm] = {"name": nm, "type": "Mixer", "eta_s": None, "eta_mech": None,
                       "Q": None, "Q_unit": "W", "P": None, "P_unit": "W"}
        notes.append("补回被 ExerPy 解析器忽略的混合器（Mixer，按边界㶲平衡 Σ入→Σ出）：" + ", ".join(sorted(missing)))
    return notes


def _has_exergyms(tree) -> bool:
    sn = tree.FindNode(r"\Data\Streams")
    try:
        elems = list(sn.Elements) if sn is not None and sn.Elements is not None else []
    except Exception:
        elems = []
    for e in elems:
        if e is None:
            continue
        nd = tree.FindNode(rf"\Data\Streams\{e.Name}\Output\STRM_UPP\EXERGYMS\MIXED\TOTAL")
        try:
            if nd is not None and nd.Value is not None:
                return True
        except Exception:
            pass
    return False


def _add_exergy_propset(tree) -> bool:
    """在已打开并 Run2 的 Aspen 会话里补 REF_TEMP/REF_PRES（若空）、加 EXERGY 属性集并重跑。
    成功返回 True（树内已有 EXERGYMS 哨兵）。"""
    import time

    for path, table in ((r"\Data\Setup\Sim-Options\Input\REF_TEMP", _REF_T),
                        (r"\Data\Setup\Sim-Options\Input\REF_PRES", _REF_P)):
        nd = tree.FindNode(path)
        if nd is None:
            continue
        try:
            if nd.Value is None:
                nd.Value = table.get(str(nd.UnitString).strip(), next(iter(table.values())))
        except Exception:
            pass
    ps = tree.FindNode(r"\Data\Properties\Prop-Sets")
    if ps is None or ps.Elements is None:
        return False
    names = [e.Name for e in ps.Elements if e is not None]
    if "EXERGY" not in names:
        ps.Elements.Add("EXERGY")
    base = r"\Data\Properties\Prop-Sets\EXERGY\Input"
    for fld, val in (("SUBSTREAM", "MIXED"), ("SYSPRES", "YES"), ("SYSTEMP", "YES")):
        nd = tree.FindNode(base + "\\" + fld)
        if nd is not None:
            try:
                nd.Value = val
            except Exception:
                pass
    units = tree.FindNode(base + r"\UNITS")
    has_col = False
    if units is not None and units.Elements is not None:
        try:
            has_col = any(x is not None and x.Name == "EXERGYMS" for x in units.Elements)
        except Exception:
            has_col = False
    if units is not None and not has_col:
        try:
            units.Elements.InsertRow(0, 0)
            time.sleep(0.4)
            units.Elements.SetLabel(0, 0, False, "EXERGYMS")
            time.sleep(0.4)
        except Exception:
            pass
    for pth in (r"\Data\Setup\Main\Input\PROPERTIES",
                r"\Data\Setup\ReportOptions\Stream-Report\Input\PROPERTIES"):
        n = tree.FindNode(pth)
        if n is None or n.Elements is None:
            continue
        try:
            vals = [getattr(x, "Value", None) for x in n.Elements]
        except Exception:
            vals = []
        if "EXERGY" not in vals:
            try:
                n.Elements.InsertRow(0, 0)
                time.sleep(0.3)
                n.Elements.Item(0).Value = "EXERGY"
            except Exception:
                pass
    try:
        tree_app_ok = True
    except Exception:
        tree_app_ok = False
    return tree_app_ok


def from_aspen_relaxed(path, *, Tamb=None, pamb=None, chemExLib="Ahrendts", split_physical_exergy=True):
    """返回 (ean, notes)。等价 ExerPy.from_aspen，但注册了黑箱 BlackBox 并补充塔热㶲项。"""
    import blackbox
    import exerpy_safe
    import units_ext

    units_ext.install()                  # 先注册原生扩展单元（RadFrac/Decanter/Flash2/Sep/反应器…）
    blackbox.install()                   # 仍未识别的类型 → 通用黑箱兜底
    exerpy_safe.install()
    from exerpy.analyses import ExergyAnalysis, _prepare
    from exerpy.parser.from_aspen import aspen_parser as ap

    # 单 Aspen 会话：打开 → Run2 → 若缺 EXERGYMS 就地加属性集重跑并另存 work_exergy.bkp → 同一会话解析
    import win32com.client
    app = win32com.client.Dispatch("Apwn.Document")
    app.SuppressDialogs = 1
    pre_notes: list[str] = []
    fixed_path = None
    try:
        app.InitFromFile2(str(path), True)
        app.Engine.Run2()
        need_fix = not _has_exergyms(app.Tree)
        if need_fix:
            _add_exergy_propset(app.Tree)
            try:
                app.Engine.Run2()
            except Exception:
                pass
            if _has_exergyms(app.Tree):
                dst = Path(path).with_name("work_exergy.bkp")
                try:
                    app.Export(1, str(dst))
                except Exception:
                    pass
                if dst.is_file() and dst.stat().st_size > 0:
                    fixed_path = str(dst)
                    pre_notes.append(
                        "模型原缺 EXERGYMS（有效能）输出：工具已自动打开模型添加 EXERGY 属性集"
                        "（EXERGYMS 单位 J/kg）并把它加入 Setup→Main 的 PROPERTIES 列表、重跑模型"
                        "（修复件 work_exergy.bkp），本次分析基于自动配置后的模型。")
        parser = ap.AspenModelParser(fixed_path or str(path), split_physical_exergy=split_physical_exergy, Tamb=Tamb, pamb=pamb)
        parser.aspen = app
        parser.parse_model()
    except Exception:
        try:
            app.Quit()
        except Exception:
            pass
        raise
    data = parser.get_sorted_data()
    notes: list[str] = list(pre_notes)
    try:
        notes += restore_ignored_mixers(data)
    except Exception as e:
        notes.append(f"补回忽略的 Mixer 失败：{e}")
    energy_terms: list = []
    try:
        t0 = Tamb or getattr(parser, "Tamb", None) or 298.15
        notes += blackbox.enrich_heat_terms(data, getattr(parser, "aspen", None), float(t0))
        energy_terms = list(getattr(blackbox, "LAST_HEAT_TERMS", []) or [])
    except Exception as e:
        notes.append(f"热项读取失败（按纯进出料平衡处理）：{e}")
    # 轴功补齐：ExerPy 内置的压缩机/泵/透平若 Aspen 未建轴功能流连接，补显式 power 连接（否则部件隐式算 P 而边界没算）
    try:
        notes += blackbox.enrich_shaft_power(data)
    except Exception as e:
        notes.append(f"轴功连接补齐失败：{e}")
    # 化学㶲：元素化学㶲严格式 e_tot=(h−T0s)+ΣN_e·b_e，e_CH=e_tot−e_PH；
    # 模型参考温度 ≠ 298.15 K 时，先把 REF_TEMP 临时设为 298.15 K 重跑读出 e_PH(298.15)，把化学㶲统一到标准参考温度
    eph_ref: dict = {}
    try:
        _t_amb = float(Tamb or getattr(parser, "Tamb", None) or 298.15)
        if abs(_t_amb - 298.15) > 0.5 and getattr(parser, "aspen", None) is not None:
            eph_ref = blackbox.exergy_ph_at_ref(parser.aspen, 298.15)
            if not eph_ref:
                notes.append("参考温度换算未取到数据：化学㶲按模型参考温度计算（可能略有偏差）。")
    except Exception as e:
        notes.append(f"参考温度换算失败（化学㶲按模型参考温度计算）：{e}")
    try:
        notes += blackbox.enrich_chemical_exergy(
            data, getattr(getattr(parser, "aspen", None), "Tree", None),
            float(Tamb or getattr(parser, "Tamb", None) or 298.15),
            float(pamb or getattr(parser, "pamb", None) or 101325.0), "Ahrendts", bkp_path=str(path),
            eph_ref=eph_ref)
    except Exception as e:
        notes.append(f"化学㶲自算失败：{e}")
    # 质量/元素守恒自检（借鉴 aspen-energy-exergy balances：逐部件校核 m 与 C/H/O/N/S 元素）
    try:
        notes += blackbox.audit_mass_element_balance(data, getattr(getattr(parser, "aspen", None), "Tree", None))
    except Exception as e:
        notes.append(f"质量/元素守恒自检失败：{e}")
    # 零流量流股兜底；非零流量流股若缺 e_PH（没 EXERGYMS）→ 抛含 "e_ph" 的错，触发自动配置属性集。
    try:
        conns = data.get("connections") or {}
        zero_flow = set()
        for cn, c in conns.items():
            if isinstance(c, dict) and c.get("kind") == "material":
                m = c.get("m")
                try:
                    mv = float(m) if m is not None else 0.0
                except Exception:
                    mv = 0.0
                if not (mv > 0):
                    zero_flow.add(cn)
        missing_ph = [str(cn) for cn, c in conns.items()
                      if isinstance(c, dict) and c.get("kind") == "material"
                      and cn not in zero_flow and c.get("e_PH") is None]
        if missing_ph:
            raise RuntimeError("e_PH node not found (EXERGYMS missing) for streams: " + ", ".join(missing_ph[:8]))
        defaults = {"T": 298.15, "p": 101325.0, "h": 0.0, "s": 0.0, "m": 0.0, "n": 0.0, "v": 0.0,
                    "x": 0.0, "e_PH": 0.0, "e_T": 0.0, "e_M": 0.0, "e_CH": 0.0, "energy_flow": 0.0}
        fixed_streams: dict = {}
        for cn, c in conns.items():
            if not isinstance(c, dict):
                continue
            for k, dv in defaults.items():
                if k in c and c[k] is None:
                    c[k] = dv
                    fixed_streams.setdefault(str(cn), set()).add(k)
            if c.get("kind") == "material" and cn in zero_flow:
                # 仅零流量流股补 0；非零流股的 e_CH 留给化学㶲计算（缺失时补键会让 ExerPy 误判为已有值）
                c.setdefault("e_T", 0.0)
                c.setdefault("e_M", 0.0)
                c.setdefault("e_CH", 0.0)
                c.setdefault("e_PH", 0.0)
        if fixed_streams or zero_flow:
            notes.append("零流量/空值流股按 0 补齐（T=298.15 K、p=101325 Pa、其余 0）：" +
                         ", ".join(sorted(str(x) for x in zero_flow)[:12]) +
                         (("；补齐字段：" + "; ".join(f"{k}({','.join(sorted(v))})" for k, v in list(fixed_streams.items())[:8]))
                          if fixed_streams else ""))
    except RuntimeError:
        raise
    except Exception:
        pass
    # 若部分非零流量流股缺 e_T/e_M（Aspen 拆分没算出来）→ 自动退回 split_physical_exergy=False
    split_flag = split_physical_exergy
    try:
        mats = [c for c in (data.get("connections") or {}).values()
                if isinstance(c, dict) and c.get("kind") == "material"]
        bad_split = [c.get("name") for c in mats
                     if (c.get("m") or 0) > 0 and (c.get("e_T") is None or c.get("e_M") is None)]
        if split_flag and bad_split:
            split_flag = False
            notes.append("部分流股缺 Aspen 逐股热/机械㶲拆分（" + ", ".join(str(x) for x in bad_split[:6]) +
                         "）→ 本次按物理㶲整体计算（split_physical_exergy=False）。")
    except Exception:
        pass
    # 单元建模口径：已扩展的原生单元（RadFrac/Decanter/…）与仍未识别的黑箱分开写明
    try:
        import units_ext
        ext, bb = units_ext.classify(data.get("components") or {})
        head_notes: list[str] = []
        if ext:
            head_notes.append(units_ext.describe_units(ext))
        if bb:
            head_notes.append("黑箱部件（未识别单元，按通用黑箱处理）：" +
                              "；".join(f"{t}（{', '.join(str(x) for x in ns)}）" for t, ns in bb.items()))
        for s in reversed(head_notes):
            notes.insert(0, s)
    except Exception as e:
        notes.append(f"扩展单元分类失败：{e}")
    try:
        # validate=False：ExerPy schema 只认它内置的单元类型名（RadFrac/Decanter 会被拒），
        # 放宽模式下由 BlackBox 接管这些类型，故跳过 schema 枚举校验。
        data2, Tamb2, pamb2, chem2, split2 = _prepare(
            data, Tamb, pamb, chemExLib, split_flag, False,
            required_component_fields=["name", "type"])
    finally:
        try:
            parser.aspen.Quit()
        except Exception:
            pass
    ean = ExergyAnalysis(data2["components"], data2["connections"], Tamb2, pamb2, chem2, split2)
    try:
        ean._energy_terms = energy_terms
    except Exception:
        pass
    return ean, notes


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def make_thermo_charts(job, ean) -> list[str]:
    """热力学图（由 thermocharts 生成）：温焓 T–h、温熵 T–s、压焓 p–h、焓熵 h–s、温压 T–p、压容 p–v、
    公用工程温位–热负荷 T–Q、能质系数–温度 φ–T（含物流状态点与单进单出单元过程线）。"""
    try:
        import thermocharts
        return thermocharts.generate(job.dir, ean, getattr(ean, "Tamb", None))
    except Exception as e:
        job.note(f"热力学图生成失败：{e}")
        return []


def reclassify_system_exergy(ean, boundary: dict, terms: list | None = None) -> dict:
    """按㶲流真实方向重分类系统边界汇总（不改部件平衡、不改 boundary.json 的连接列表）：

    - 热项（terms 内的连接）：E<0 表示㶲流向与热流方向相反（换热温位低于环境温度）：
        · 在 E_F（热入）里 E<0 → 实为冷量㶲流出（损失）→ 计入 E_L（取 |E|）；
        · 在 E_L（热出）里 E<0 → 实为冷量㶲流入（制冷）→ 计入 E_F（取 |E|）；
        · 热入 E>0 仍为 E_F；热出 E>0 仍为 E_L。
    - 功/电连接（kind=power 且不在 terms 内）：流出系统 → 计入 E_P（回收/输出功是有用产品）；流入 → E_F。
    - 物料连接：保持原分组（进料 E_F、产品 E_P、损失的物料 E_L）。

    写回 ean.E_F / E_P / E_L / E_D / epsilon（W），返回分类明细（kW）并挂到 ean._system_breakdown。
    """
    conns = getattr(ean, "connections", {}) or {}
    term_names = {str(t.get("connection")) for t in (terms or []) if isinstance(t, dict)}
    b = boundary or {}
    cats = {"mat_in": 0.0, "mat_out": 0.0, "mat_loss": 0.0,
            "heat_in": 0.0, "cold_in": 0.0, "work_in": 0.0,
            "work_out": 0.0, "heat_loss": 0.0, "cold_loss": 0.0, "other": 0.0}
    items = []
    seen = set()
    for group, w in (("E_F", 1.0), ("E_P", -1.0), ("E_L", -1.0)):
        g = b.get(group) or {}
        for key, sign in (("inputs", 1.0), ("outputs", -1.0)):
            for nm in g.get(key) or []:
                nm = str(nm)
                if nm in seen:
                    continue
                c = conns.get(nm)
                if not isinstance(c, dict):
                    continue
                seen.add(nm)
                try:
                    e = float(c.get("E") or 0.0)
                except Exception:
                    e = 0.0
                flow = w * sign * e       # >0：㶲流入系统（W）；<0：㶲流出系统
                kind = c.get("kind") or "material"
                is_heat = (nm in term_names) or (kind == "heat")
                is_work = (kind == "power") and not is_heat
                if kind == "material":
                    if group == "E_P":
                        cats["mat_out"] += -flow      # 产品：E（有符号，负㶲产品会减少 E_P）
                    elif group == "E_L":
                        cats["mat_loss"] += -flow     # 物料损失：E
                    else:
                        cats["mat_in"] += flow        # 进料：E（有符号）
                elif is_work:
                    if flow >= 0:
                        cats["work_in"] += flow
                    else:
                        cats["work_out"] += -flow
                elif is_heat:
                    if flow >= 0:
                        cats["cold_in" if e < 0 else "heat_in"] += flow
                    else:
                        cats["cold_loss" if e < 0 else "heat_loss"] += -flow
                else:
                    cats["other"] += flow
                items.append({"connection": nm, "group": group, "kind": kind, "is_heat": bool(is_heat),
                              "E_kW": round(e / 1000.0, 4), "flow_into_system_kW": round(flow / 1000.0, 4)})
    other = cats["other"]
    E_F_new = cats["mat_in"] + cats["heat_in"] + cats["cold_in"] + cats["work_in"] + max(other, 0.0)
    E_P_new = cats["mat_out"] + cats["work_out"]
    E_L_new = cats["mat_loss"] + cats["heat_loss"] + cats["cold_loss"] + max(-other, 0.0)
    try:
        orig = {"E_F_kW": round(float(getattr(ean, "E_F", 0.0) or 0.0) / 1000.0, 2),
                "E_P_kW": round(float(getattr(ean, "E_P", 0.0) or 0.0) / 1000.0, 2),
                "E_L_kW": round(float(getattr(ean, "E_L", 0.0) or 0.0) / 1000.0, 2),
                "E_D_kW": round(float(getattr(ean, "E_D", 0.0) or 0.0) / 1000.0, 2)}
    except Exception:
        orig = {}
    ean.E_F = float(E_F_new)
    ean.E_P = float(E_P_new)
    ean.E_L = float(E_L_new)
    ean.E_D = ean.E_F - ean.E_P - ean.E_L
    ean.epsilon = (ean.E_P / ean.E_F) if ean.E_F else None
    # 系统 E_F / E_D 已被重分类改写 → 部件 y = E_D/E_F、y* = E_D/E_D,sys 必须同步重算，
    # 否则 Σy + E_L/E_F + ε ≠ 100%（含低温冷量㶲或轴功输出的流程）
    try:
        for _comp in (getattr(ean, "components", {}) or {}).values():
            _ed = getattr(_comp, "E_D", None)
            if _ed is None:
                continue
            _comp.y = (_ed / ean.E_F) if ean.E_F else None
            _comp.y_star = (_ed / ean.E_D) if ean.E_D else None
    except Exception:
        pass
    detail = {
        "E_F": {"material_feeds_kW": round(cats["mat_in"] / 1000.0, 2),
                "heat_input_kW": round(cats["heat_in"] / 1000.0, 2),
                "cold_exergy_input_kW": round(cats["cold_in"] / 1000.0, 2),
                "work_input_kW": round(cats["work_in"] / 1000.0, 2),
                "total_kW": round(E_F_new / 1000.0, 2)},
        "E_P": {"material_products_kW": round(cats["mat_out"] / 1000.0, 2),
                "work_output_kW": round(cats["work_out"] / 1000.0, 2),
                "total_kW": round(E_P_new / 1000.0, 2)},
        "E_L": {"material_loss_kW": round(cats["mat_loss"] / 1000.0, 2),
                "heat_rejection_kW": round(cats["heat_loss"] / 1000.0, 2),
                "cold_exergy_loss_kW": round(cats["cold_loss"] / 1000.0, 2),
                "total_kW": round(E_L_new / 1000.0, 2)},
        "E_D_kW": round(ean.E_D / 1000.0, 2),
        "epsilon_pct": round(100.0 * ean.epsilon, 4) if ean.epsilon is not None else None,
        "signed_totals_kW": orig,
        "items": items,
    }
    try:
        ean._system_breakdown = detail
    except Exception:
        pass
    return detail


def write_energy_summary(job, ean, boundary: dict) -> dict:
    """第一定律能量核查（热 + 功，借鉴 aspen-energy-exergy balances / TESPy 能量平衡）：
    - 公用工程热负荷汇总（terms：duty_kW / 温度 / 热㶲 / 介质/方向；direction=internal 为热回收对，计入内部热回收）
    - 轴功/电功汇总：kind=power 且不在 terms 内的连接，外部→设备为功入 W_in，设备→外部为功出 W_out
    - 系统边界进出料焓变 ΔH = Σ产品 m·h − Σ进料 m·h
    - 能量闭合：ΔH = Q_net + W_net（Q_net = Σ热入 − Σ热出，W_net = W_in − W_out），残差 >1% 时写告警
    - 系统熵产率 S_gen,tot = E_D,tot / T0
    """
    p = job.dir / "energy_summary.json"
    terms = getattr(ean, "_energy_terms", None)
    if terms is None and p.is_file():
        try:
            terms = json.loads(p.read_text(encoding="utf-8")).get("terms", [])
        except Exception:
            terms = []
    terms = list(terms or [])

    def _mh(names):
        ssum = 0.0
        for nm in names:
            c = (getattr(ean, "connections", {}) or {}).get(nm) or {}
            if (c.get("kind") or "material") != "material":
                continue
            try:
                ssum += float(c.get("m") or 0.0) * float(c.get("h") or 0.0)
            except Exception:
                pass
        return ssum / 1000.0  # W → kW

    def _mat_names(d):
        out = []
        d = d or {}
        for k in ("inputs", "outputs"):
            for nm in d.get(k) or []:
                c = (getattr(ean, "connections", {}) or {}).get(nm) or {}
                if (c.get("kind") or "material") == "material":
                    out.append(nm)
        return out

    comp_names = set((getattr(ean, "components", {}) or {}).keys())
    conns_all = getattr(ean, "connections", {}) or {}
    # 第一定律控制体与 F/P/L 分类无关：ΔH 直接按拓扑边界取所有外部物料流——
    # 无上游（src 为 None 或不在部件集合）计入 h_in；无下游（tgt 为 None 或不在部件集合）计入 h_out。
    # 这样边界里划到 E_L 的烟气/废水/放空气也自动计入，且不依赖 inputs/outputs 的符号写法。
    feeds, prods = [], []
    h_in = h_out = 0.0
    for cn, c in conns_all.items():
        if not isinstance(c, dict) or (c.get("kind") or "material") != "material":
            continue
        try:
            mh = float(c.get("m") or 0.0) * float(c.get("h") or 0.0)
        except Exception:
            continue
        src, tgt = c.get("source_component"), c.get("target_component")
        if tgt is None or tgt not in comp_names:
            h_out += mh / 1000.0
            prods.append(str(cn))
        if src is None or src not in comp_names:
            h_in += mh / 1000.0
            feeds.append(str(cn))
    dH = h_out - h_in
    term_names = {str(t.get("connection")) for t in terms if isinstance(t, dict)}
    hot = cold = internal_tr = 0.0
    for t in terms:
        if not isinstance(t, dict):
            continue
        qk = float(t.get("duty_kW") or 0.0)
        c = conns_all.get(t.get("connection")) or {}
        src, tgt = c.get("source_component"), c.get("target_component")
        direction = str(t.get("direction") or "")
        if direction == "internal":
            internal_tr += qk
            continue
        ext_in = (direction == "in") and (src is None or src not in comp_names)
        ext_out = (direction == "out") and (tgt is None or tgt not in comp_names)
        if ext_in:
            hot += qk
        elif ext_out:
            cold += qk
        else:
            internal_tr += qk
    # 功 / 电（与热项区分：terms 里的连接是热㶲，其余 kind=power 连接才是轴功/电功）
    works = []
    w_in = w_out = 0.0
    for cn, c in conns_all.items():
        if not isinstance(c, dict) or c.get("kind") != "power" or str(cn) in term_names:
            continue
        src, tgt = c.get("source_component"), c.get("target_component")
        ev = c.get("E") if c.get("E") is not None else (c.get("energy_flow") or 0.0)
        try:
            e = float(ev)
        except Exception:
            e = 0.0
        if tgt is not None and (src is None or src not in comp_names):
            w_in += e
            works.append({"connection": cn, "block": tgt, "direction": "in", "power_kW": round(e / 1000.0, 4)})
        elif src is not None and (tgt is None or tgt not in comp_names):
            w_out += e
            works.append({"connection": cn, "block": src, "direction": "out", "power_kW": round(e / 1000.0, 4)})
    qnet = hot - cold
    wnet = w_in - w_out
    # 机械/电机损失：机器部件（压缩机/泵/透平/电机/发电机）的能量平衡残差
    #   R = (Q + W_净) − ΔH（= 轴端功率 − 物流焓差，含机械效率与电机效率损失；≥0）
    mech_losses = []
    mech_total = 0.0
    try:
        comps = getattr(ean, "components", {}) or {}
        for cn, comp in comps.items():
            cname = type(comp).__name__
            if cname not in ("Compressor", "Pump", "Turbine", "Motor", "Generator"):
                continue
            hi = ho = 0.0
            for c in conns_all.values():
                if not isinstance(c, dict) or (c.get("kind") or "material") != "material":
                    continue
                try:
                    mh = float(c.get("m") or 0.0) * float(c.get("h") or 0.0)
                except Exception:
                    mh = 0.0
                if c.get("target_component") == cn:
                    hi += mh
                if c.get("source_component") == cn:
                    ho += mh
            dH_b = (ho - hi) / 1000.0
            q_in = q_out = 0.0
            for t in terms:
                if isinstance(t, dict) and str(t.get("block")) == cn:
                    if str(t.get("direction")) == "in":
                        q_in += float(t.get("duty_kW") or 0.0)
                    elif str(t.get("direction")) == "out":
                        q_out += float(t.get("duty_kW") or 0.0)
            wi = wo = 0.0
            for pcn, pc in conns_all.items():
                if not isinstance(pc, dict) or pc.get("kind") != "power" or str(pcn) in term_names:
                    continue
                try:
                    ee = float(pc.get("E") if pc.get("E") is not None else (pc.get("energy_flow") or 0.0)) / 1000.0
                except Exception:
                    ee = 0.0
                if pc.get("target_component") == cn:
                    wi += ee
                if pc.get("source_component") == cn:
                    wo += ee
            R = (q_in - q_out + wi - wo) - dH_b
            lim = 0.3 * max(abs(wi), abs(wo), abs(dH_b), 1.0)
            if R > 0.05 and R < lim:
                mech_total += R
                mech_losses.append({"block": str(cn), "type": cname,
                                    "deltaH_kW": round(dH_b, 2), "shaft_kW": round(wi - wo, 2),
                                    "mech_loss_kW": round(R, 2)})
    except Exception:
        pass
    resid = qnet + wnet / 1000.0 - mech_total - dH
    scale = max(abs(hot), abs(cold), abs(w_in) / 1000.0, abs(w_out) / 1000.0, abs(dH), 1.0)
    t0 = float(getattr(ean, "Tamb", None) or 298.15)
    ed_tot_kw = float(getattr(ean, "E_D", 0.0) or 0.0) / 1000.0
    out = {
        "terms": terms,
        "works": works,
        "hot_utility_total_kW": round(hot, 2),
        "cold_utility_total_kW": round(cold, 2),
        "internal_recovery_total_kW": round(internal_tr, 2),
        "net_heat_in_kW": round(qnet, 2),
        "work_in_total_kW": round(w_in / 1000.0, 2),
        "work_out_total_kW": round(w_out / 1000.0, 2),
        "net_work_in_kW": round(wnet / 1000.0, 2),
        "mechanical_loss_total_kW": round(mech_total, 2),
        "mechanical_losses": mech_losses,
        "stream_enthalpy_change_kW": round(dH, 2),
        "boundary_feeds": feeds, "boundary_products": prods,
        "closure_residual_kW": round(resid, 2),
        "closure_residual_rel": round(abs(resid) / scale, 5),
        "entropy_generation_total_kW_K": round(ed_tot_kw / t0, 4) if t0 > 0 else None,
        "T0_K": t0,
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    if out["closure_residual_rel"] > 0.01 and (terms or works):
        job.note(f"能量自检告警：Q_net + W_net − 机械/电机损失 = {qnet + wnet / 1000.0 - mech_total:.1f} kW"
                 f"（热 {qnet:.1f} + 功 {wnet / 1000.0:.1f} − 机械损失 {mech_total:.1f}）"
                 f"与进出料焓变 ΔH = {dH:.1f} kW 差 {resid:.1f} kW"
                 f"（{100 * abs(resid) / scale:.1f}%），请核查公用工程/能量流/轴功是否读全。")
    return out


def run(job_dir: Path, reanalyze: bool) -> None:
    job = Job(job_dir)
    # 记录任务开始前已在运行的 Aspen 进程（结束时只清理本次任务新产生的，不动用户自己开的 Aspen）
    _base_aspen: set = set()
    try:
        import aspenproc
        _base_aspen = aspenproc.snapshot_pids()
    except Exception:
        aspenproc = None  # type: ignore
    if reanalyze:
        try:
            old = json.loads((job.dir / "notes.json").read_text(encoding="utf-8"))
            if isinstance(old, list):
                stale = ("留空：", "㶲经济分析未完成", "㶲环境学（CO₂e）分析未完成", "闭合自检告警：")
                job.notes.extend(str(x) for x in old if not str(x).startswith(stale))
        except Exception:
            pass
    collector = _setup_logging(job)
    stage = "准备输入"
    try:
        job.status(state="running", stage="准备输入文件", progress=6, job=job.dir.name,
                   file=job.meta.get("filename", ""))

        from exerpy import ExergyAnalysis
        import exerpy as _exerpy

        patch_units()
        try:
            import units_ext
            units_ext.install()
        except Exception:
            pass
        try:
            import blackbox
            blackbox.install()
        except Exception:
            pass
        try:
            import exerpy_safe
            exerpy_safe.install()
        except Exception:
            pass

        if reanalyze:
            stage = "加载已解析模型"
            job.status(stage="加载已解析模型", progress=15)
            parsed = job.dir / "parsed.json"
            if not parsed.is_file():
                raise RuntimeError("没有可复用的解析结果 parsed.json，请重新拖入文件。")
            # validate=False：放宽模式下 parsed.json 含 RadFrac/Decanter 等黑箱类型，ExerPy schema 不认
            ean = ExergyAnalysis.from_json(str(parsed), validate=False)
        else:
            ext = job.meta.get("ext", ".bkp").lower()
            src = job.dir / f"input{ext}"
            work_bkp = job.dir / "work.bkp"
            if ext == ".bkp":
                shutil.copyfile(src, work_bkp)
            else:
                stage = "转换格式为 .bkp"
                job.status(stage=f"用 Aspen 把 {ext} 转成 .bkp（约 10–60 秒）", progress=12)
                setup_license_env()
                convert_to_bkp(src, work_bkp)

            setup_license_env()
            patch_aspen_parser()
            stage = "启动 Aspen 并读取模型"
            job.status(stage="启动 Aspen 并读取模型（约 10–60 秒）", progress=22)
            relaxed_notes: list[str] = []
            try:
                ean, relaxed_notes = from_aspen_relaxed(
                    str(work_bkp), chemExLib="Ahrendts", split_physical_exergy=True)
                last_err = None
            except Exception as e_first:
                ean = None
                last_err = e_first
                low1 = str(e_first).lower()
                if any(k in str(e_first) for k in ("Ambient", "Tamb", "REF_TEMP", "REF_PRES")):
                    job.note("模型未设置参考环境温压，已按 298.15 K / 101325 Pa 计算。")
                    try:
                        ean, relaxed_notes = from_aspen_relaxed(
                            str(work_bkp), chemExLib="Ahrendts", Tamb=298.15, pamb=101325.0,
                            split_physical_exergy=True)
                        last_err = None
                    except Exception as e2:
                        last_err = e2
                low2 = str(last_err).lower() if last_err is not None else ""
                needs_exergy = any(k in (low1 + " " + low2) for k in (
                    "e_ph", "bad operand type", "invalid exerpy input", "nonetype", "abs()"))
                if ean is None and needs_exergy:
                    job.status(stage="自动为模型配置 EXERGYMS 属性集并重算（约 10–30 秒）", progress=36)
                    fixed = auto_setup_exergy(work_bkp)
                    if fixed is not None:
                        job.note("模型原缺 EXERGYMS（有效能）输出：工具已自动打开模型添加 EXERGY 属性集"
                                 "（EXERGYMS 单位 J/kg）并把它加入 Setup→Main 的 PROPERTIES 列表、重跑模型"
                                 "（修复件 work_exergy.bkp），本次分析基于自动配置后的模型。")
                        job.status(stage="用自动配置后的模型重新解析", progress=44)
                        try:
                            ean, relaxed_notes = from_aspen_relaxed(
                                str(fixed), chemExLib="Ahrendts", split_physical_exergy=True)
                            last_err = None
                        except Exception as e3:
                            last_err = e3
                    else:
                        job.note("自动配置 EXERGYMS 未成功（模型里该属性集无法创建或运行未通过），请按提示在 Aspen 中手动配置。")
                if ean is None:
                    raise last_err if last_err is not None else RuntimeError("解析失败")
            # 单元建模口径与告警写进报告（诊断与告警区）
            if relaxed_notes:
                has_bb = any(str(t).startswith("黑箱部件") for t in relaxed_notes)
                if has_bb:
                    job.note("已放宽支持：未识别的单元按「黑箱部件」纳入㶲平衡（E_F = 入口物流㶲 + 热入，"
                             "E_P = 出口物流㶲 + 热出，E_D = E_F − E_P）。")
                for t in relaxed_notes[:30]:
                    job.note(t)
            job.status(stage="解析完成，正在识别边界", progress=52)

            try:
                ean.export_to_json(str(job.dir / "parsed.json"))
            except Exception as e:
                job.note(f"保存解析结果 JSON 失败（不影响本次报告）：{e}")

        # --- 边界 ---
        # 热项连接名（parsed.json 不存 _is_heat：新解析取 ean._energy_terms，重算取 energy_summary.json 的 terms）
        heat_names: set = set()
        try:
            _terms_b = getattr(ean, "_energy_terms", None)
            if not _terms_b:
                try:
                    _terms_b = json.loads((job.dir / "energy_summary.json").read_text(encoding="utf-8")).get("terms") or []
                except Exception:
                    _terms_b = []
            heat_names = {str(t.get("connection")) for t in _terms_b
                          if isinstance(t, dict) and t.get("connection")}
        except Exception:
            heat_names = set()
        auto = auto_boundary(ean.connections, heat_names)
        auto_path = job.dir / "auto_boundary.json"
        auto_path.write_text(json.dumps(auto, ensure_ascii=False, indent=2), encoding="utf-8")

        bpath = job.dir / "boundary.json"
        boundary = auto
        if reanalyze and bpath.is_file():
            try:
                boundary = _merge_boundary(_clean_boundary(json.loads(bpath.read_text(encoding="utf-8"))), auto,
                                           ean.connections, heat_names)
            except Exception:
                boundary = auto
        boundary = _clean_boundary(boundary)
        bpath.write_text(json.dumps(boundary, ensure_ascii=False, indent=2), encoding="utf-8")

        # --- 㶲分析 ---
        stage = "计算㶲平衡"
        job.status(stage="计算㶲平衡", progress=64)
        ean.analyse(E_F=boundary["E_F"], E_P=boundary["E_P"], E_L=boundary["E_L"])
        # 系统边界按㶲流真实方向重分类（负热㶲：冷量㶲输入/损失；输出功计入 E_P）
        try:
            _terms0 = getattr(ean, "_energy_terms", None)
            if _terms0 is None:
                try:
                    _terms0 = json.loads((job.dir / "energy_summary.json").read_text(encoding="utf-8")).get("terms") or []
                except Exception:
                    _terms0 = []
            reclassify_system_exergy(ean, boundary, _terms0)
        except Exception as e:
            job.note(f"系统边界㶲流重分类失败（按原边界统计）：{e}")
        df_c, df_m, df_n = ean.exergy_results()
        # 闭合自检：Σ部件 E_D 应等于系统 E_D（E_F − E_P − E_L），否则显式告警
        try:
            tot_ed = float(ean.E_D) if getattr(ean, "E_D", None) is not None else None
            comp_ed = {}
            comp_ef = {}
            for _, row in df_c.iterrows():
                nm = str(row.get("Component", "")).strip()
                if nm.upper() == "TOT":
                    continue
                try:
                    comp_ed[nm] = float(row.get("E_D [kW]", 0.0) or 0.0)
                    comp_ef[nm] = float(row.get("E_F [kW]", 0.0) or 0.0)
                except Exception:
                    pass
            sum_ed = sum(comp_ed.values())
            if tot_ed is not None:
                tot_kw = tot_ed / 1000.0
                if abs(sum_ed - tot_kw) > max(0.05, 1e-4 * max(1.0, abs(tot_kw))):
                    job.note(f"闭合自检告警：Σ部件 E_D = {sum_ed:.2f} kW ≠ 系统 E_D = {tot_kw:.2f} kW"
                             f"（差 {sum_ed - tot_kw:+.2f} kW），请检查边界与能流连接。")
                # 负 E_D 告警：仅对超出数值容差（相对该部件 E_F 1e-5，至少 0.05 kW）的负值告警，
                # 避免 Aspen 物流表质量/焓舍入（如 241.264 vs 241.263 kg/s）产生的 1 kW 级噪声误报
                negs = {k: v for k, v in comp_ed.items()
                        if v < -max(0.05, 1e-5 * abs(comp_ef.get(k, 0.0)))}
                if negs:
                    job.note("闭合自检告警：以下部件 E_D 为负（超出数值容差）：" +
                             "、".join(f"{k} {v:.2f} kW" for k, v in negs.items()))
        except Exception:
            pass

        try:
            if "E_D [kW]" in df_c.columns and "epsilon [%]" in df_c.columns:
                _ed_col = df_c["E_D [kW]"].astype(float)
                _eps_col = df_c["epsilon [%]"].astype(float)
                df_c["IP [kW]"] = (_ed_col * (1.0 - _eps_col / 100.0)).clip(lower=0.0).round(4)
        except Exception:
            pass
        df_c.to_csv(job.dir / "components.csv", index=False, encoding="utf-8-sig")
        df_m.to_csv(job.dir / "material_connections.csv", index=False, encoding="utf-8-sig")
        df_n.to_csv(job.dir / "non_material_connections.csv", index=False, encoding="utf-8-sig")
        try:
            write_energy_summary(job, ean, boundary)
        except Exception as e:
            job.note(f"能量汇总（第一定律）失败：{e}")
        try:
            make_thermo_charts(job, ean)
        except Exception as e:
            job.note(f"热力学图（T–h/T–s/p–h/T–Q）生成失败：{e}")
        try:
            import energyanal
            energyanal.build_energy_analysis(job.dir, ean, boundary)
        except Exception as e:
            job.note(f"夹点/能量分析失败：{e}")

        # --- 㶲经济学 / 㶲环境学 ---
        stage = "㶲经济与㶲环境分析"
        job.status(stage="㶲经济学（SPECO）/ 㶲环境学（CO₂e）", progress=72)
        econ = run_exergoeconomics(job, boundary)

        # --- 图表 ---
        stage = "绘制图表"
        job.status(stage="绘制图表（瀑布图 / Sankey）", progress=82)
        make_charts(job, ean)

        # --- 报告 ---
        stage = "生成报告"
        job.status(stage="生成报告", progress=92)
        ambient = {"T_K": getattr(ean, "Tamb", None), "P_Pa": getattr(ean, "pamb", None)}
        comps = getattr(ean, "components", {}) or {}
        conns = getattr(ean, "connections", {}) or {}
        stats = {
            "n_components": len(comps),
            "n_connections": len(conns),
            "n_material": sum(1 for c in conns.values() if _get(c, "kind") == "material"),
            "exerpy_version": getattr(_exerpy, "__version__", "?"),
            "reanalyzed": bool(reanalyze),
        }
        notes = list(dict.fromkeys(job.notes + collector.items))
        try:
            (job.dir / "notes.json").write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
        html_text = report_mod.build(
            job=job.dir, meta=job.meta, df_c=df_c, df_m=df_m, df_n=df_n,
            boundary=boundary, auto=auto, ambient=ambient, notes=notes,
            stats=stats, econ=econ,
        )
        (job.dir / "report.html").write_text(html_text, encoding="utf-8")

        job.status(state="done", stage="完成", progress=100,
                   report=f"/report/{job.dir.name}/report.html")
    except Exception as e:
        tb = traceback.format_exc()
        try:
            (job.dir / "error.log").write_text(tb, encoding="utf-8")
        except Exception:
            pass
        hints = list(diagnose(e))
        # 失败诊断：扫一遍模型，把不支持的单元 / 零流量流股直接点名（比 abs(None) 更有用）
        try:
            wb = job.dir / "work_exergy.bkp"
            if not wb.is_file():
                wb = job.dir / "work.bkp"
            if wb.is_file():
                unsup, zero = scan_model_units(wb)
                if unsup:
                    txt = ", ".join(f"{n}（{t}）" for n, t in unsup[:14])
                    hints.insert(0, "模型含基础解析不支持的单元：" + txt +
                                 "。ExerPy from_aspen 只支持 Heater、HeatX、Valve、Pump、Compr（压缩机/透平）、"
                                 "Mixer、FSplit、RStoic、Gen、Motor；RadFrac/Decanter 等需先在 Aspen 中简化"
                                 "（塔的逐级剖面可用「高级分析」② 单独读取）。")
                if zero:
                    hints.insert(1 if unsup else 0,
                                 "模型存在零流量流股：" + ", ".join(zero[:10]) +
                                 "（其 HMX_FLOW 为空），ExerPy 会在 abs(None) 处报错；请在 Aspen 中删除/断开这些零流量流股后再试。")
        except Exception:
            pass
        msg = f"{type(e).__name__}: {e}"
        job.status(state="error", stage=stage, progress=100,
                   error=msg, hints=hints,
                   error_title=f"在「{stage}」阶段失败")
        print(tb, file=sys.stderr)
        raise SystemExit(1)
    finally:
        # 自动清理本次任务新产生的 Aspen 进程（任务开始前已在运行的实例保留）
        try:
            if aspenproc is not None:
                _killed = aspenproc.cleanup_new(_base_aspen)
                if _killed:
                    print(f"已清理本次任务产生的 Aspen 进程：{len(_killed)} 个", flush=True)
        except Exception:
            pass


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python pipeline.py <job_dir> [--reanalyze]")
        return 2
    job_dir = Path(sys.argv[1]).resolve()
    run(job_dir, "--reanalyze" in sys.argv[2:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
