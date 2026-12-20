"""自动理想化重算（先进㶲：可避免/不可避免 + 内生/外生 + mexogenous）。

用法（由 server.py 以子进程启动）：
    python app/advrun.py <job_dir> exergy_auto

做法（理论极限理想化 / 热力学法）：
- 对「可理想化」部件：压缩机/风机 SEFF→1（多变则 PEFF→1）、泵 EFF→1、泵电机 DEFF→1、
  电机/发电机 FACTOR→1（效率=1/FACTOR→1）。热交换器（ΔT→0 无可靠 Aspen 输入，试过 MIN_TAPP
  会引起非物理结果，不采用）与阀门（节流是其功能，理想化会把下游压力抬到入口压力、摧毁循环）
  不自动理想化，交用户手填 E_D^UN。
- 场景：base；all（可理想化部件全部理想化）；only:k（仅 k 理想化）；except:k（除 k 外全部理想化）。
- 指标（对可理想化部件 k）：
    E_D^UN,k = all 场景下 k 的 E_D（理论极限；通常≈0）
    E_D^AV,k = D_k − UN_k
    E_D^EX,k = D_k − D_k^{(except:k)}        （其它部件不可逆性对 k 的影响）
    E_D^EN,k = D_k − EX_k                    （= D_k^{(except:k)}）
    ΔD_{j←k} = D_j^{base} − D_j^{(only:k)}
    E_D^MEX,k = EX_k − Σ_{j≠k} ΔD_{k←j}
- 同一 Aspen 实例内复用 ExerPy 解析器（不重复启动/打开），每场景 ≈3–4 s。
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


def _status(job: Path, **kw):
    p = job / "advance_auto_status.json"
    tmp = job / "advance_auto_status.tmp"
    cur = {"updated": time.strftime("%Y-%m-%d %H:%M:%S")}
    cur.update(kw)
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def run(job: Path) -> None:
    import pipeline as pl
    pl.patch_units()
    try:
        import blackbox
        import exerpy_safe
        blackbox.install()
        exerpy_safe.install()
    except Exception:
        pass
    host = os.environ.get("LSHOST") or os.environ.get("COMPUTERNAME") or socket.gethostname()
    os.environ["LSHOST"] = host
    os.environ.setdefault("LSFORCEHOST", f"{host}:@{host}")

    # 优先用自动配置过 EXERGYMS 的修复件；没有则尝试现场配置一次
    work = job / "work_exergy.bkp"
    if not work.is_file():
        base_work = job / "work.bkp"
        work = base_work
        try:
            fixed = pl.auto_setup_exergy(base_work)
            if fixed is not None:
                work = fixed
        except Exception:
            pass
    boundary = json.loads((job / "boundary.json").read_text(encoding="utf-8"))
    B_F, B_P, B_L = boundary["E_F"], boundary["E_P"], boundary["E_L"]
    tmpjson = job / "_adv_tmp.json"

    import win32com.client
    from exerpy import ExergyAnalysis
    from exerpy.parser.from_aspen import aspen_parser as ap

    notes: list[str] = []
    skipped: list[str] = []

    _status(job, state="running", stage="启动 Aspen 并运行时基准", progress=5)
    app = win32com.client.Dispatch("Apwn.Document")
    app.SuppressDialogs = 1
    try:
        app.SuppressDialogs = 1
        app.InitFromFile2(str(work), True)
        app.Engine.Run2()
        tree = app.Tree

        def node(path):
            return tree.FindNode(path)

        # --- 发现可理想化的部件组 ---
        GROUPS: dict[str, list[tuple[str, str, float]]] = {}

        def add_group(name, specs):
            vals = {}
            for blk, fld, val in specs:
                nd = node(rf"\Data\Blocks\{blk}\Input\{fld}")
                if nd is None:
                    skipped.append(f"{name}：找不到输入字段 {fld}，跳过自动理想化")
                    return
                vals[(blk, fld)] = nd.Value
            GROUPS[name] = (specs, vals)

        # 找到每个 block 可理想化的输入字段（不依赖 ExerPy 类型名，按 Aspen 输入字段判断）
        for blk in [e.Name for e in node(r"\Data\Blocks").Elements]:
            has_seff = node(rf"\Data\Blocks\{blk}\Input\SEFF") is not None
            has_peff = node(rf"\Data\Blocks\{blk}\Input\PEFF") is not None
            tp = node(rf"\Data\Blocks\{blk}\Input\TYPE")
            tpv = str(tp.Value).upper() if tp is not None and tp.Value is not None else ""
            has_eff = node(rf"\Data\Blocks\{blk}\Input\EFF") is not None
            has_deff = node(rf"\Data\Blocks\{blk}\Input\DEFF") is not None
            has_factor = node(rf"\Data\Blocks\{blk}\Input\FACTOR") is not None
            if has_seff or has_peff:
                fld = "PEFF" if (tpv == "POLYTROPIC" and has_peff) else ("SEFF" if has_seff else "PEFF")
                add_group(blk, [(blk, fld, 1.0)])
            elif has_eff and has_deff:
                # Pump：本体效率 → 组 blk；驱动电机效率 → 组 f"{blk}-MOTOR"
                add_group(blk, [(blk, "EFF", 1.0)])
                add_group(f"{blk}-MOTOR", [(blk, "DEFF", 1.0)])
            elif has_factor:
                add_group(blk, [(blk, "FACTOR", 1.0)])

        if not GROUPS:
            skipped.append("本模型没有可自动理想化的部件（仅压缩机/风机 SEFF、泵 EFF/DEFF、电机 FACTOR 可自动置 1；"
                           "本模型为 Heater/RadFrac/Decanter/Split 等）——请用「手填 E_D^UN/E_D^EN」或「AI 智能填写」。")
        notes.append("自动理想化规则：压缩机/风机 SEFF(或 PEFF)→1；泵 EFF→1、泵电机 DEFF→1；电机/发电机 FACTOR→1（效率→1）。")
        notes.append("热交换器与阀门未自动理想化（Aspen 无可靠理想化输入；阀节流本身是功能）——其 E_D^UN 请手填。")

        def reset_fields():
            for nm, (specs, vals) in GROUPS.items():
                for blk, fld, _ in specs:
                    node(rf"\Data\Blocks\{blk}\Input\{fld}").Value = vals[(blk, fld)]

        def parse_now():
            # 与 pipeline.from_aspen_relaxed 同款：扩展单元 + 黑箱 + 热项 + 轴功 + 化学㶲 + 零流量/拆分兜底
            from exerpy.analyses import _prepare

            import units_ext
            units_ext.install()
            pr = ap.AspenModelParser(str(work), split_physical_exergy=True)
            pr.aspen = app
            pr.parse_model()
            data = pr.get_sorted_data()
            try:
                pl.restore_ignored_mixers(data)
            except Exception:
                pass
            try:
                T0_ = float(getattr(pr, "Tamb", None) or 298.15)
                P0_ = float(getattr(pr, "pamb", None) or 101325.0)
                try:
                    blackbox.enrich_heat_terms(data, app, T0_)
                except Exception:
                    pass
                try:
                    blackbox.enrich_shaft_power(data)
                except Exception:
                    pass
                eph_ref = {}
                try:
                    if abs(T0_ - 298.15) > 0.5:
                        eph_ref = blackbox.exergy_ph_at_ref(app, 298.15)
                except Exception:
                    eph_ref = {}
                blackbox.enrich_chemical_exergy(data, tree, T0_, P0_, "Ahrendts",
                                                bkp_path=str(work), eph_ref=eph_ref)
            except Exception:
                pass
            try:
                conns = data.get("connections") or {}
                zero = set()
                for cn, c in conns.items():
                    if isinstance(c, dict) and c.get("kind") == "material":
                        try:
                            mv = float(c.get("m") or 0.0)
                        except Exception:
                            mv = 0.0
                        if not (mv > 0):
                            zero.add(cn)
                for cn, c in conns.items():
                    if not isinstance(c, dict):
                        continue
                    if cn in zero:
                        for k, dv in (("T", 298.15), ("p", 101325.0), ("h", 0.0), ("s", 0.0), ("m", 0.0),
                                      ("n", 0.0), ("v", 0.0), ("x", 0.0), ("e_PH", 0.0), ("e_T", 0.0),
                                      ("e_M", 0.0), ("e_CH", 0.0), ("energy_flow", 0.0)):
                            if c.get(k) is None:
                                c[k] = dv
                    if c.get("kind") == "material" and cn in zero:
                        for k in ("e_T", "e_M", "e_CH", "e_PH"):
                            c.setdefault(k, 0.0)
            except Exception:
                pass
            split_flag = True
            try:
                bad = [c for c in (data.get("connections") or {}).values()
                       if isinstance(c, dict) and c.get("kind") == "material" and (c.get("m") or 0) > 0
                       and (c.get("e_T") is None or c.get("e_M") is None)]
                if bad:
                    split_flag = False
            except Exception:
                pass
            data2, Tamb2, pamb2, chem2, split2 = _prepare(
                data, None, None, "Ahrendts", split_flag, False,
                required_component_fields=["name", "type"])
            e = ExergyAnalysis(data2["components"], data2["connections"], Tamb2, pamb2, chem2, split2)
            e.analyse(E_F=B_F, E_P=B_P, E_L=B_L)
            dc, dm, dn = e.exergy_results(print_results=False)
            ed = {str(r["Component"]): float(r["E_D [kW]"]) for _, r in dc.iterrows()
                  if str(r["Component"]) != "TOT"}
            return ed, float(dc.iloc[-1]["E_D [kW]"])

        def scenario(idealize, exclude=()):
            reset_fields()
            for g in idealize:
                if g in exclude:
                    continue
                if g not in GROUPS:
                    continue
                specs, _ = GROUPS[g]
                for blk, fld, val in specs:
                    node(rf"\Data\Blocks\{blk}\Input\{fld}").Value = val
            app.Engine.Run2()
            return parse_now()

        # base
        base_ed, base_tot = parse_now()
        S = list(GROUPS)
        n = len(S)
        total_runs = 1 + 2 * n + 1
        done_runs = 0

        _status(job, state="running", stage=f"全理想化场景（共 {total_runs} 次求解）", progress=10)
        try:
            all_ed, all_tot = scenario(S)
        except Exception as e:
            _status(job, state="error", error=f"全理想化场景求解失败：{e}")
            return

        only = {}
        exc = {}
        for i, k in enumerate(S, 1):
            _status(job, state="running",
                    stage=f"单部件理想化 {i}/{n}：{k}", progress=int(10 + 40 * i / max(n, 1)))
            try:
                only[k], _t = scenario([k])
            except Exception as e:
                skipped.append(f"仅 {k} 理想化场景失败：{e}")
                only[k] = None
            try:
                exc[k], _t = scenario(S, exclude=(k,))
            except Exception as e:
                skipped.append(f"除 {k} 外全理想化场景失败：{e}")
                exc[k] = None

        # --- 派生指标 ---
        rows = []
        tot = {"E_D": 0.0, "E_D_UN": 0.0, "E_D_AV": 0.0, "E_D_EN": 0.0, "E_D_EX": 0.0, "E_D_MEX": 0.0}
        for comp, d in base_ed.items():
            r = {"component": comp, "E_D": d, "auto": False}
            if comp in S and only.get(comp) is not None and exc.get(comp) is not None:
                un = all_ed.get(comp, 0.0)
                ex = d - exc[comp][comp]
                en = d - ex
                partial = sum(d - only[j][comp] for j in S if j != comp and only.get(j) is not None)
                mex = ex - partial
                r.update({"auto": True, "E_D_UN": un, "E_D_AV": d - un, "E_D_EN": en,
                          "E_D_EX": ex, "partial_exo_sum": partial, "E_D_MEX": mex})
                for key in ("E_D_UN", "E_D_AV", "E_D_EN", "E_D_EX", "E_D_MEX"):
                    tot[key] += r[key]
            tot["E_D"] += d
            rows.append(r)

        out = {
            "kind": "exergy_auto",
            "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "groups": {k: [f"{b}.{f}={v}" for b, f, v in GROUPS[k][0]] for k in GROUPS},
            "skipped": skipped,
            "base": base_ed, "all_ideal": all_ed, "only": only, "except": exc,
            "base_total_E_D": base_tot, "all_ideal_total_E_D": all_tot,
            "rows": rows, "totals": tot,
            "notes": notes + [
                "E_D^UN 取「全部可理想化部件同时理想化（理论极限）」场景下的 E_D；故可理想化部件的 UN≈0、可避免 E_D^AV≈全部 E_D。",
                "E_D^EX,k = D_k − D_k^{(除 k 外全部理想化)}；E_D^EN,k = D_k − EX_k。负值表示理想化其它部件后 k 的㶲损反而升高（㶲损迁移）。",
                "E_D^MEX,k = E_D^EX,k − Σ_{j≠k} (D_k − D_k^{(仅 j 理想化)})。",
                "热交换器（COND/EVA）与阀门（VAL）不在自动理想化集合内，只列实际 E_D。",
            ],
        }
        (job / "advance_exergy_auto.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            tmpjson.unlink()
        except Exception:
            pass
        _status(job, state="done", stage="完成", progress=100)
    finally:
        try:
            app.Quit()
        except Exception:
            pass


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python advrun.py <job_dir> exergy_auto")
        return 2
    job = Path(sys.argv[1]).resolve()
    try:
        import aspenproc
        import atexit
        _base_ap = aspenproc.snapshot_pids()
        atexit.register(lambda: aspenproc.cleanup_new(_base_ap))
    except Exception:
        pass
    try:
        run(job)
        return 0
    except Exception as e:
        try:
            (job / "advrun_error.log").write_text(traceback.format_exc(), encoding="utf-8")
            _status(job, state="error", error=f"{type(e).__name__}: {e}")
        except Exception:
            pass
        print(traceback.format_exc(), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
