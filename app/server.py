"""本地 Web 服务：拖入 Aspen Plus 文件 → 自动生成有效能（㶲）分析报告。

用法（由 一键启动.bat 调用）：
    python app/server.py

只用标准库，无额外依赖。服务只监听 127.0.0.1。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
JOBS = ROOT.parent / "jobs"
ADVJOBS = ROOT.parent / "adv_jobs"
PIPELINE = ROOT / "pipeline.py"
HOST = "127.0.0.1"
PREFERRED_PORT = int(os.environ.get("ASPEN_DROP_PORT", "8765"))
MAX_UPLOAD = 400 * 1024 * 1024
ALLOWED_EXT = {".bkp", ".apwz", ".apw"}
JOB_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".csv": "text/csv; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
}


_SYNC_TIMERS: dict = {}


def _schedule_reanalyze(job_dir: Path, delay: float = 1.2) -> None:
    """在 ΔTmin 切换后延迟重建报告页（合并连续切换，只跑最后一次）。"""
    try:
        old = _SYNC_TIMERS.pop(job_dir, None)
        if old is not None:
            old.cancel()
        t = threading.Timer(delay, lambda: _spawn_pipeline(job_dir, "--reanalyze"))
        t.daemon = True
        _SYNC_TIMERS[job_dir] = t
        t.start()
    except Exception:
        pass


def _spawn_pipeline(job_dir: Path, *extra: str) -> None:
    """在后台子进程里跑分析流程（不阻塞 HTTP 响应）。"""
    log_path = job_dir / "pipeline_stdout.log"
    with open(log_path, "ab") as log:
        kwargs = dict(stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT), close_fds=True)
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([sys.executable, str(PIPELINE), str(job_dir), *extra], **kwargs)


def _fnum(v):
    """数字/数字字符串 → float；其余（含 bool / None / 空）→ None。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if v == v else None
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            f = float(s)
            return f if f == f else None
        except Exception:
            return None
    return None


def _ai_list_models(url: str, key: str) -> dict:
    """GET {base}/models（OpenAI 兼容），返回模型 id 列表。"""
    import urllib.error
    import urllib.request

    base = url.rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    endpoint = base if base.endswith("/models") else base + "/models"
    req = urllib.request.Request(endpoint, headers={"Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        return {"ok": False, "error": f"HTTP {e.code}。{detail}"}
    except Exception as e:
        return {"ok": False, "error": f"请求失败：{e}"}
    try:
        data = json.loads(raw)
        items = data.get("data") or data.get("models") or []
        models = []
        for it in items:
            if isinstance(it, dict):
                mid = it.get("id") or it.get("name") or it.get("model")
                effs = it.get("reasoning_supported_efforts") or [
                    x.get("effort") for x in (it.get("supported_reasoning_levels") or [])
                    if isinstance(x, dict)]
                effs = [str(e) for e in effs if e]
                models.append({
                    "id": str(mid) if mid else "",
                    "name": str(it.get("name") or mid or ""),
                    "reasoning": bool(it.get("reasoning")),
                    "default_effort": it.get("reasoning_default_effort"),
                    "efforts": effs,
                    "credits": it.get("credits"),
                })
            else:
                models.append({"id": str(it), "name": str(it), "reasoning": False,
                               "default_effort": None, "efforts": [], "credits": None})
        # 去重保持顺序
        seen, uniq = set(), []
        for m in models:
            if m["id"] and m["id"] not in seen:
                seen.add(m["id"])
                uniq.append(m)
        return {"ok": True, "models": uniq[:200]}
    except Exception as e:
        return {"ok": False, "error": f"解析模型列表失败：{e}", "raw": raw[:400]}


def _ai_chat(url: str, key: str, body: dict, timeout: int = 120):
    """POST OpenAI 兼容 chat/completions；返回 (ok, content 或 error 文本)。"""
    import urllib.error
    import urllib.request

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
        return False, "模型响应不是 OpenAI chat.completions 兼容格式：" + raw[:200]
    if not isinstance(content, str):
        try:
            content = json.dumps(content, ensure_ascii=False)
        except Exception:
            content = str(content)
    return True, content


def _extract_json(txt: str):
    import re as _re

    t = (txt or "").strip()
    m = _re.search(r"```(?:json)?\s*(\{.*?\})\s*```", t, _re.S)
    js = m.group(1) if m else None
    if js is None:
        i, j = t.find("{"), t.rfind("}")
        if i >= 0 and j > i:
            js = t[i:j + 1]
    if not js:
        return None
    try:
        return json.loads(js)
    except Exception:
        return None


def _ai_advice(job: Path, url: str, key: str, model: str, effort: str, kind: str) -> dict:
    """给高级分析工作台用：让大模型推荐 ①的 E_D^UN/E_D^EN 或 ③的公用工程链参数。"""
    comps = []
    cp = job / "components.csv"
    if cp.is_file():
        import csv as _csv
        try:
            with open(cp, newline="", encoding="utf-8-sig") as fh:
                for row in _csv.DictReader(fh):
                    try:
                        ED = float(row.get("E_D [kW]") or 0)
                    except Exception:
                        ED = 0.0
                    comps.append({"component": row.get("Component"),
                                  "E_F_kW": row.get("E_F [kW]"), "E_P_kW": row.get("E_P [kW]"),
                                  "E_D_kW": row.get("E_D [kW]")})
        except Exception:
            pass
    comp_names = [str(c["component"]) for c in comps if c.get("component")]
    meta = {}
    try:
        meta = json.loads((job / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    total_ed = 0.0
    for c in comps:
        try:
            total_ed += float(c.get("E_D_kW") or 0)
        except Exception:
            pass

    if kind == "exergy":
        system = (
            "你是化工过程有效能（㶲）分析助手。给你一个流程的部件㶲平衡表（E_F/E_P/E_D，kW）。"
            "请为「先进㶲手填」推荐每个部件的 E_D^UN（不可避免㶲损，kW）与 E_D^EN（内生㶲损，kW），并给依据。\n"
            "约束：0 ≤ UN ≤ E_D；0 ≤ EN ≤ E_D；UN 表示该部件在现实可达最优（如换热最小温差≥10K、效率≥0.9）下"
            "仍存在的㶲损，可大致按 E_D 的 20%~60% 估（按部件类型合理取值：Heater/换热器/塔/阀/泵/电机各有不同）；"
            "EN 表示由部件自身不可逆造成的份额（可大致取 E_D 的 50%~90%）。"
            "只输出 JSON：{\"un\": {部件名: 数字或null}, \"en\": {部件名: 数字或null}, "
            "\"basis\": {部件名: 一句话中文依据}, \"notes\": [中文提醒]}。"
            "拿不准的给 null 并在 notes 说明；这些是工程估算建议，需用户复核。部件名必须取自给定列表。"
        )
        user_obj = {"file": meta.get("filename"), "components": comps, "component_names": comp_names}
    elif kind == "utility":
        system = (
            "你是化工过程能量系统助手。给一个流程的部件㶲平衡（E_D 合计 known）。"
            "请为「公用工程链」简化模型推荐参数，只输出 JSON："
            "{\"values\": {\"Q_proc_kW\": 数字或null, \"T_proc_C\": ..., \"T0_C\": ..., \"eta_boiler_pct\": ..., "
            "\"phi_fuel\": ..., \"pipe_loss_pct\": ..., \"Q_ret_kW\": ..., \"T_ret_C\": ..., \"elec_kW\": ...}, "
            "\"basis\": {字段: 一句话中文依据}, \"notes\": [中文提醒]}。"
            "参考范围：T0_C 常用 15~20；eta_boiler_pct 85~92；phi_fuel 1.03~1.07（天然气/燃料油）；"
            "pipe_loss_pct 5~10；Q_proc_kW 可按流程 E_D 合计的 10%~50% 给示例量级；Q_ret/elec 可给 0 或合理小值；"
            "拿不准给 null 并在 notes 说明。"
        )
        user_obj = {"file": meta.get("filename"), "total_E_D_kW": round(total_ed, 1), "components": comps}
    else:
        return {"ok": False, "error": f"不支持的推荐类型：{kind}"}

    body = {"model": model, "temperature": 0.2,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": json.dumps(user_obj, ensure_ascii=False)}]}
    if effort:
        body["reasoning_effort"] = effort
    ok, content = _ai_chat(url, key, body, timeout=240)
    if not ok:
        return {"ok": False, "error": content}
    sug = _extract_json(content)
    if not isinstance(sug, dict):
        return {"ok": False, "error": "模型未返回合法 JSON", "raw": content[:600]}
    return {"ok": True, "kind": kind, "model": model, "advice": sug,
            "raw_content": content[:1500], "generated": time.strftime("%Y-%m-%d %H:%M:%S")}


def _ai_suggest(job: Path, url: str, key: str, model: str, effort: str = "") -> dict:
    """调用 OpenAI 兼容 chat/completions 接口，让大模型推荐报告「经济与环境参数」。"""
    import csv as _csv
    import re as _re
    import urllib.error
    import urllib.request

    comps = []
    cp = job / "components.csv"
    if cp.is_file():
        try:
            with open(cp, newline="", encoding="utf-8-sig") as fh:
                for row in _csv.DictReader(fh):
                    if str(row.get("Component", "")).strip().upper() == "TOT":
                        continue
                    comps.append({"component": row.get("Component"), "E_D_kW": row.get("E_D [kW]"),
                                  "E_F_kW": row.get("E_F [kW]"), "E_P_kW": row.get("E_P [kW]")})
        except Exception:
            pass
    meta = {}
    try:
        meta = json.loads((job / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    cur = {}
    try:
        cur = json.loads((job / "econ.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    comp_names = [c["component"] for c in comps]

    system = (
        "你是化工过程有效能（㶲）分析助手。给你一个 Aspen 流程的㶲平衡结果（部件 E_D/E_F/E_P，kW）。"
        "请为报告中的『经济与环境参数』推荐可填数值，并严格只输出一个 JSON 对象（不要解释文字，可用 ```json 代码块）。\n"
        "字段与单位（必须遵守）:\n"
        "  recommendations.power_price: 电力单价，CNY/kWh（数字，例 0.65）\n"
        "  recommendations.feed_price: 物料/热输入单价，CNY/GJ（数字）\n"
        "  recommendations.co2_power: 电力排放因子，kgCO2e/kWh（数字，例 0.5366，或按地区电网因子）\n"
        "  recommendations.co2_feed: 物料/热排放因子，kgCO2e/GJ（数字，通常 0）\n"
        "  recommendations.z: 对象，键=部件名（必须取自给定的部件名），值=部件投资成本率 Z，CNY/h（数字）\n"
        "  basis: 对象，键同字段或部件名，值=一句话中文依据/假设\n"
        "  notes: 字符串数组，中文，说明不确定处与提醒\n"
        "没有把握的数值写 null，不要编造看似精确实则无依据的数。\n"
        "格式示例: {\"recommendations\":{\"power_price\":0.65,\"feed_price\":null,\"co2_power\":0.5366,"
        "\"co2_feed\":0,\"z\":{\"COMP\":12.5}},\"basis\":{\"power_price\":\"中国工业电价常见 0.6-0.8 元/kWh\"},"
        "\"notes\":[\"feed_price 需按实际物料价格填写\"]}"
    )
    user_txt = "流程信息（JSON）：\n" + json.dumps(
        {"file": meta.get("filename"), "components": comps, "component_names": comp_names,
         "existing_econ_json": cur}, ensure_ascii=False)

    body = {"model": model, "temperature": 0.2,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user_txt}]}
    if effort:
        body["reasoning_effort"] = effort
    base = url.rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else base + "/chat/completions"
    req = urllib.request.Request(
        endpoint, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        return {"ok": False, "error": f"模型接口返回 HTTP {e.code}。{detail}"}
    except Exception as e:
        return {"ok": False, "error": f"请求模型接口失败：{e}"}

    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"]
    except Exception:
        return {"ok": False, "error": "模型响应不是 OpenAI chat.completions 兼容格式", "raw": raw[:600]}
    if not isinstance(content, str):
        try:
            content = json.dumps(content, ensure_ascii=False)
        except Exception:
            content = str(content)

    txt = content.strip()
    m = _re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, _re.S)
    js = m.group(1) if m else None
    if js is None:
        i, j = txt.find("{"), txt.rfind("}")
        if i >= 0 and j > i:
            js = txt[i:j + 1]
    if not js:
        return {"ok": False, "error": "模型没有返回 JSON", "raw": content[:600]}
    try:
        sug = json.loads(js)
    except Exception as e:
        return {"ok": False, "error": f"解析模型 JSON 失败：{e}", "raw": content[:600]}

    rec = sug.get("recommendations") if isinstance(sug, dict) else None
    if not isinstance(rec, dict):
        rec = sug if isinstance(sug, dict) else {}
    out_z = {}
    zs = rec.get("z") or rec.get("Z") or {}
    if isinstance(zs, dict):
        for k, v in zs.items():
            n = _fnum(v)
            if n is not None and str(k) in comp_names:
                out_z[str(k)] = n
    try:
        basis = sug.get("basis") if isinstance(sug.get("basis"), dict) else {}
    except Exception:
        basis = {}
    try:
        notes = [str(x) for x in (sug.get("notes") or [])][:12]
    except Exception:
        notes = []
    return {
        "ok": True, "model": model,
        "recommendations": {"power_price": _fnum(rec.get("power_price")),
                            "feed_price": _fnum(rec.get("feed_price")),
                            "co2_power": _fnum(rec.get("co2_power")),
                            "co2_feed": _fnum(rec.get("co2_feed")),
                            "z": out_z},
        "basis": basis, "notes": notes, "raw_content": content[:1500],
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _new_job_id() -> str:
    while True:
        jid = time.strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex()
        if not (JOBS / jid).exists():
            return jid


class Handler(BaseHTTPRequestHandler):
    server_version = "AspenExergyDrop/1.0"

    def log_message(self, fmt, *args):  # 少刷屏
        sys.stderr.write("[http] " + (fmt % args) + "\n")

    # ---------- helpers ----------
    def _send(self, code: int, body: bytes = b"", ctype: str = "application/octet-stream",
              extra_headers: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _job_dir(self, job: str) -> Path | None:
        if not JOB_RE.match(job or ""):
            return None
        d = JOBS / job
        return d if d.is_dir() else None

    def _serve_file(self, path: Path) -> None:
        if not path.is_file():
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        data = path.read_bytes()
        ctype = MIME.get(path.suffix.lower(), "application/octet-stream")
        self._send(200, data, ctype)

    # ---------- routes ----------
    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            self._serve_file(STATIC / "index.html")
            return

        if path in ("/adv", "/adv.html"):
            # 原独立「高级分析工作台」已并入报告页（先进㶲 / 塔逐级剖面）与能量分析页（公用工程链）
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path in ("/energy", "/energy.html"):
            # 能量分析已并入报告页（单页报告）；保留旧链接跳转
            job = (query.get("job") or [""])[0]
            loc = f"/report/{job}/report.html#sec-pinch" if (job and self._job_dir(job) is not None) else "/"
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            base = STATIC.resolve()
            target = (STATIC / rel).resolve()
            try:
                target.relative_to(base)
            except ValueError:
                self._send(403, b"forbidden", "text/plain; charset=utf-8")
                return
            self._serve_file(target)
            return

        if path == "/api/energy":
            job = (query.get("job") or [""])[0]
            d = self._job_dir(job)
            if d is None:
                self._json(404, {"error": "unknown job"})
                return
            ep = d / "energy_analysis.json"
            if not ep.is_file():
                self._json(404, {"error": "该任务还没有能量分析数据（energy_analysis.json），请回到报告页点「重新计算」后再试。",
                                 "need_reanalyze": True})
                return
            try:
                data = json.loads(ep.read_text(encoding="utf-8"))
            except Exception as e:
                self._json(500, {"error": f"读取 energy_analysis.json 失败：{e}"})
                return
            data["job"] = job
            self._json(200, data)
            return

        if path == "/api/pinch":
            job = (query.get("job") or [""])[0]
            d = self._job_dir(job)
            if d is None:
                self._json(404, {"error": "unknown job"})
                return
            if not (d / "energy_analysis.json").is_file():
                self._json(404, {"error": "该任务还没有能量分析数据，请先重新计算。", "need_reanalyze": True})
                return
            try:
                dtmin = float((query.get("dtmin") or ["10"])[0])
                if not (0.0 < dtmin <= 200.0):
                    raise ValueError("out of range")
            except Exception:
                self._json(400, {"error": "bad dtmin"})
                return
            try:
                import energyanal
                data = energyanal.refresh_pinch(d, dtmin)
            except Exception as e:
                self._json(500, {"error": f"{type(e).__name__}: {e}"})
                return
            _schedule_reanalyze(d)
            data["job"] = job
            self._json(200, data)
            return

        if path == "/api/ai_defaults":
            out = {"url": "", "key": "", "has_key": False, "model": "", "reasoning_effort": "high", "models": []}
            try:
                p = ROOT / "ai_defaults.json"
                if p.is_file():
                    d = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(d, dict):
                        for k in ("url", "model", "reasoning_effort"):
                            if isinstance(d.get(k), str):
                                out[k] = d[k]
                        if isinstance(d.get("key"), str) and d["key"].strip():
                            out["has_key"] = True     # 明文 Key 不回传前端（避免写进页面/报告）
                        if isinstance(d.get("models"), list):
                            out["models"] = [m for m in d["models"] if isinstance(m, dict) and m.get("id")]
            except Exception:
                pass
            self._json(200, out)
            return

        if path == "/api/jobs":
            jobs = []
            if JOBS.is_dir():
                for d in sorted(JOBS.iterdir(), reverse=True):
                    if not (d.is_dir() and JOB_RE.match(d.name)):
                        continue
                    meta = {}
                    try:
                        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
                    except Exception:
                        pass
                    item = {"job": d.name, "filename": meta.get("filename"),
                            "uploaded": meta.get("uploaded"),
                            "has_report": (d / "report.html").is_file()}
                    try:
                        st = json.loads((d / "status.json").read_text(encoding="utf-8"))
                        item["state"] = st.get("state")
                        item["updated"] = st.get("updated")
                        item["report"] = st.get("report")
                    except Exception:
                        item["state"] = "error" if (d / "error.json").is_file() else None
                    jobs.append(item)
            self._json(200, {"jobs": jobs})
            return

        if path == "/api/radstatus":
            job = (query.get("job") or [""])[0]
            jid = (query.get("id") or [""])[0]
            if job:
                d = self._job_dir(job)
                if d is None:
                    self._json(404, {"state": "error", "error": "unknown job"})
                    return
                p = d / "rad_job" / "rad_status.json"
            else:
                if not JOB_RE.match(jid):
                    self._json(404, {"state": "error", "error": "bad id"})
                    return
                p = ADVJOBS / jid / "rad_status.json"
            if p.is_file():
                try:
                    self._json(200, json.loads(p.read_text(encoding="utf-8")))
                except Exception:
                    self._json(200, {"state": "running"})
            else:
                self._json(200, {"state": "idle"})
            return

        if path == "/api/autostatus":
            job = (query.get("job") or [""])[0]
            d = self._job_dir(job)
            if d is None:
                self._json(404, {"state": "error", "error": "unknown job"})
                return
            p = d / "advance_auto_status.json"
            if p.is_file():
                try:
                    self._json(200, json.loads(p.read_text(encoding="utf-8")))
                except Exception:
                    self._json(200, {"state": "running"})
            else:
                self._json(200, {"state": "idle"})
            return

        if path == "/api/jobdata":
            job = (query.get("job") or [""])[0]
            d = self._job_dir(job)
            if d is None:
                self._json(404, {"error": "unknown job"})
                return
            comps = []
            cp = d / "components.csv"
            if cp.is_file():
                import csv
                try:
                    with open(cp, newline="", encoding="utf-8-sig") as fh:
                        for row in csv.DictReader(fh):
                            if str(row.get("Component", "")).strip().upper() == "TOT":
                                continue
                            comps.append({"component": row.get("Component"),
                                          "E_D": row.get("E_D [kW]"),
                                          "E_F": row.get("E_F [kW]"),
                                          "E_P": row.get("E_P [kW]")})
                except Exception:
                    pass
            meta = {}
            try:
                meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            except Exception:
                pass
            adv = {k: (d / f"advance_{k}.json").is_file() for k in ("exergy", "utility", "stages")}
            self._json(200, {"job": job, "meta": meta, "components": comps, "adv": adv})
            return

        if path == "/api/aspen_status":
            try:
                import aspenproc
                cur = aspenproc.list_aspen_pids()
                self._json(200, {"ok": True, "count": len(cur),
                                 "processes": [{"pid": p, "name": n} for p, n in cur.items()]})
            except Exception as e:
                self._json(200, {"ok": False, "count": 0, "processes": [], "error": f"{type(e).__name__}: {e}"})
            return

        if path == "/api/status":
            job = (query.get("job") or [""])[0]
            d = self._job_dir(job)
            if d is None:
                self._json(404, {"state": "error", "stage": "任务不存在", "error": "unknown job"})
                return
            p = d / "status.json"
            if not p.is_file():
                self._json(200, {"state": "queued", "stage": "排队中…", "progress": 2})
                return
            try:
                self._json(200, json.loads(p.read_text(encoding="utf-8")))
            except Exception as e:  # 状态文件尚未写完
                self._json(200, {"state": "running", "stage": "读取状态…", "detail": str(e)})
            return

        if path.startswith("/advfile/"):
            rest = path[len("/advfile/"):]
            parts = rest.split("/", 1)
            jid = parts[0]
            if not JOB_RE.match(jid):
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
            base = (ADVJOBS / jid).resolve()
            rel = parts[1] if len(parts) > 1 and parts[1] else "radfrac.json"
            target = (base / rel).resolve()
            try:
                target.relative_to(base)
            except ValueError:
                self._send(403, b"forbidden", "text/plain; charset=utf-8")
                return
            self._serve_file(target)
            return

        if path.startswith("/report/"):
            rest = path[len("/report/"):]
            parts = rest.split("/", 1)
            job = parts[0]
            d = self._job_dir(job)
            if d is None:
                self._send(404, b"job not found", "text/plain; charset=utf-8")
                return
            rel = parts[1] if len(parts) > 1 and parts[1] else "report.html"
            target = (d / rel).resolve()
            try:
                target.relative_to(d.resolve())
            except ValueError:
                self._send(403, b"forbidden", "text/plain; charset=utf-8")
                return
            self._serve_file(target)
            return

        self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length") or 0)

        if path == "/api/stop_aspen":
            # 一键停止本机所有 Aspen Plus 进程（AspenPlus.exe / apmain.exe）
            if length:
                try:
                    self.rfile.read(length)
                except Exception:
                    pass
            try:
                import aspenproc
                res = aspenproc.stop_aspen(None)
            except Exception as e:
                res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            self._json(200, res)
            return

        if path == "/api/upload":
            if length <= 0:
                self._json(400, {"error": "empty upload"})
                return
            if length > MAX_UPLOAD:
                self._json(413, {"error": "file too large"})
                return
            name = (query.get("name") or ["case.bkp"])[0]
            name = os.path.basename(name.replace("\\", "/")) or "case.bkp"
            ext = Path(name).suffix.lower()
            if ext not in ALLOWED_EXT:
                self._json(400, {"error": f"不支持的文件类型 {ext or '(无扩展名)'}，请拖入 .bkp / .apwz / .apw 文件"})
                return
            data = self.rfile.read(length)

            JOBS.mkdir(parents=True, exist_ok=True)
            jid = _new_job_id()
            d = JOBS / jid
            d.mkdir(parents=True)
            (d / f"input{ext}").write_bytes(data)
            meta = {
                "job": jid,
                "filename": name,
                "ext": ext,
                "size_bytes": len(data),
                "uploaded": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            (d / "status.json").write_text(json.dumps(
                {"state": "queued", "stage": "排队中…", "progress": 2, "job": jid, "file": name},
                ensure_ascii=False), encoding="utf-8")
            _spawn_pipeline(d)
            self._json(200, {"job": jid, "report": f"/report/{jid}/report.html"})
            return

        if path == "/api/export_tables":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"ok": False, "error": "bad json"})
                return
            d = self._job_dir(str(payload.get("job", "")))
            if d is None:
                self._json(404, {"ok": False, "error": "unknown job"})
                return
            try:
                import tablex
                res = tablex.build_tables_xlsx(d)
            except Exception as e:
                res = {"ok": False, "error": f"内部错误：{type(e).__name__}: {e}"}
            if res.get("ok"):
                res["file"] = f"/report/{d.name}/" + urllib.parse.quote(res["filename"])
            self._json(200, res)
            return

        if path == "/api/export_docx":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"ok": False, "error": "bad json"})
                return
            d = self._job_dir(str(payload.get("job", "")))
            if d is None:
                self._json(404, {"ok": False, "error": "unknown job"})
                return
            with_ai = bool(payload.get("with_ai"))
            url = str(payload.get("url") or "").strip()
            key = str(payload.get("key") or "").strip()
            model = str(payload.get("model") or "").strip()
            effort = str(payload.get("reasoning_effort") or "").strip()
            if with_ai and (not url or not key or not model):
                try:
                    df = json.loads((ROOT / "ai_defaults.json").read_text(encoding="utf-8"))
                    url = url or str(df.get("url") or "").strip()
                    key = key or str(df.get("key") or "").strip()
                    model = model or str(df.get("model") or "").strip()
                    effort = effort or str(df.get("reasoning_effort") or "").strip()
                except Exception:
                    pass
            if with_ai and (not url or not key or not model):
                self._json(400, {"ok": False, "error": "含 AI 分析需要 API URL、API Key 与模型（在报告页 AI 卡片里填/选）"})
                return
            if len(key) > 500 or len(url) > 500:
                self._json(400, {"ok": False, "error": "url / key 过长"})
                return
            if effort not in ("", "off", "low", "medium", "high", "xhigh", "max"):
                self._json(400, {"ok": False, "error": f"不支持的思考强度：{effort}"})
                return
            try:
                import docxgen
                res = docxgen.build_docx(d, with_ai=with_ai, url=url, key=key,
                                         model=model, effort=effort)
            except Exception as e:
                res = {"ok": False, "error": f"内部错误：{type(e).__name__}: {e}"}
            if res.get("ok"):
                res["file"] = f"/report/{d.name}/{res['filename']}"
            self._json(200, res)
            return

        if path == "/api/ai_defaults_save":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"ok": False, "error": "bad json"})
                return
            p = ROOT / "ai_defaults.json"
            cur = {}
            try:
                if p.is_file():
                    cur = json.loads(p.read_text(encoding="utf-8"))
                    if not isinstance(cur, dict):
                        cur = {}
            except Exception:
                cur = {}
            for k in ("url", "key", "model", "reasoning_effort"):
                v = payload.get(k)
                if not isinstance(v, str) or len(v) > 500:
                    continue
                if k == "key" and not v.strip():
                    continue          # 留空 = 保留原 Key（页面不回显明文 Key）
                cur[k] = v
            if isinstance(payload.get("models"), list):
                ms = [m for m in payload["models"] if isinstance(m, dict) and m.get("id")]
                if ms:
                    cur["models"] = ms
            try:
                p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
                self._json(200, {"ok": True})
            except Exception as e:
                self._json(500, {"ok": False, "error": f"写入失败：{e}"})
            return

        if path == "/api/ai_advice":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"ok": False, "error": "bad json"})
                return
            d = self._job_dir(str(payload.get("job", "")))
            if d is None:
                self._json(404, {"ok": False, "error": "unknown job"})
                return
            url = str(payload.get("url") or "").strip()
            key = str(payload.get("key") or "").strip()
            model = str(payload.get("model") or "").strip()
            effort = str(payload.get("reasoning_effort") or "").strip()
            kind = str(payload.get("kind") or "").strip()
            if not url or not key or not model:
                # 回退到本机 app/ai_defaults.json（页面未提供 AI 输入框时）
                try:
                    _ad = json.loads((ROOT / "ai_defaults.json").read_text(encoding="utf-8"))
                    url = url or str(_ad.get("url") or "").strip()
                    key = key or str(_ad.get("key") or "").strip()
                    model = model or str(_ad.get("model") or "").strip()
                    effort = effort or str(_ad.get("reasoning_effort") or "").strip()
                except Exception:
                    pass
            if not url or not key or not model:
                self._json(400, {"ok": False, "error": "请填 API URL、API Key、模型（或配置 app/ai_defaults.json）"})
                return
            if effort not in ("", "off", "low", "medium", "high", "xhigh", "max"):
                self._json(400, {"ok": False, "error": f"不支持的思考强度：{effort}"})
                return
            if len(key) > 500 or len(url) > 500:
                self._json(400, {"ok": False, "error": "url / key 过长"})
                return
            try:
                res = _ai_advice(d, url, key, model, effort, kind)
            except Exception as e:
                res = {"ok": False, "error": f"内部错误：{e}"}
            if res.get("ok"):
                try:
                    (d / f"ai_advice_{kind}.json").write_text(
                        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
            self._json(200, res)
            return

        if path == "/api/ai_models":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"ok": False, "error": "bad json"})
                return
            url = str(payload.get("url") or "").strip()
            key = str(payload.get("key") or "").strip()
            if not url or not key:
                # 页面不回显明文 Key：key 留空时回退读本机 app/ai_defaults.json（与 /api/ai_advice、/api/export_docx 一致）
                try:
                    _ad = json.loads((ROOT / "ai_defaults.json").read_text(encoding="utf-8"))
                    url = url or str(_ad.get("url") or "").strip()
                    key = key or str(_ad.get("key") or "").strip()
                except Exception:
                    pass
            if not url or not key:
                self._json(400, {"ok": False, "error": "请填 API URL 和 API Key（或先保存本机默认配置）"})
                return
            if len(key) > 500 or len(url) > 500:
                self._json(400, {"ok": False, "error": "url / key 过长"})
                return
            try:
                res = _ai_list_models(url, key)
            except Exception as e:
                res = {"ok": False, "error": f"内部错误：{e}"}
            self._json(200, res)
            return

        if path == "/api/ai_suggest":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"ok": False, "error": "bad json"})
                return
            d = self._job_dir(str(payload.get("job", "")))
            if d is None:
                self._json(404, {"ok": False, "error": "unknown job"})
                return
            url = str(payload.get("url") or "").strip()
            key = str(payload.get("key") or "").strip()
            model = str(payload.get("model") or "").strip()
            effort = str(payload.get("reasoning_effort") or payload.get("effort") or "").strip()
            if not url or not key or not model:
                try:
                    _ad = json.loads((ROOT / "ai_defaults.json").read_text(encoding="utf-8"))
                    url = url or str(_ad.get("url") or "").strip()
                    key = key or str(_ad.get("key") or "").strip()
                    model = model or str(_ad.get("model") or "").strip()
                    effort = effort or str(_ad.get("reasoning_effort") or "").strip()
                except Exception:
                    pass
            if not url or not key:
                self._json(400, {"ok": False, "error": "请配置 AI URL（或本机 app/ai_defaults.json）"})
                return
            if effort not in ("", "off", "low", "medium", "high", "xhigh", "max"):
                self._json(400, {"ok": False, "error": f"不支持的思考强度：{effort}"})
                return
            if not model:
                model = "gpt-4o-mini"
            if len(key) > 500 or len(url) > 500:
                self._json(400, {"ok": False, "error": "url / key 过长"})
                return
            try:
                res = _ai_suggest(d, url, key, model, effort)
            except Exception as e:
                res = {"ok": False, "error": f"内部错误：{e}"}
            try:
                if res.get("ok"):
                    res["reasoning_effort"] = effort
                    (d / "ai_suggestion.json").write_text(
                        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            self._json(200, res)
            return

        if path == "/api/radfrac":
            if length <= 0:
                self._json(400, {"error": "empty upload"})
                return
            if length > MAX_UPLOAD:
                self._json(413, {"error": "file too large"})
                return
            name = (query.get("name") or ["case.bkp"])[0]
            name = os.path.basename(name.replace("\\", "/")) or "case.bkp"
            if Path(name).suffix.lower() != ".bkp":
                self._json(400, {"error": "RadFrac 剖面自动读取目前只支持 .bkp（请先在 Aspen 中另存为 .bkp）"})
                return
            data = self.rfile.read(length)
            ADVJOBS.mkdir(parents=True, exist_ok=True)
            jid = _new_job_id()
            d = ADVJOBS / jid
            d.mkdir(parents=True, exist_ok=True)
            (d / "input.bkp").write_bytes(data)
            (d / "rad_status.json").write_text(json.dumps(
                {"state": "running", "stage": "已提交", "file": name}, ensure_ascii=False), encoding="utf-8")
            with open(d / "radrun_stdout.log", "ab") as log:
                kwargs = dict(stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT), close_fds=True)
                if sys.platform == "win32":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.Popen([sys.executable, str(ROOT / "radrun.py"), str(d)], **kwargs)
            self._json(200, {"id": jid, "file": name})
            return

        if path == "/api/advance_auto":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"error": "bad json"})
                return
            d = self._job_dir(str(payload.get("job", "")))
            if d is None:
                self._json(404, {"error": "unknown job"})
                return
            if not (d / "work.bkp").is_file():
                self._json(400, {"error": "该任务没有 work.bkp（请重新拖入 .bkp 生成基础报告后再用）"})
                return
            (d / "advance_auto_status.json").write_text(json.dumps(
                {"state": "running", "stage": "已提交", "progress": 0}, ensure_ascii=False), encoding="utf-8")
            with open(d / "advrun_stdout.log", "ab") as log:
                kwargs = dict(stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT), close_fds=True)
                if sys.platform == "win32":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.Popen([sys.executable, str(ROOT / "advrun.py"), str(d), "exergy_auto"], **kwargs)
            self._json(200, {"ok": True})
            return

        if path == "/api/advance":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"error": "bad json"})
                return
            d = self._job_dir(str(payload.get("job", "")))
            if d is None:
                self._json(404, {"error": "unknown job"})
                return
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            import advmod
            kind = payload.get("kind")
            data = payload.get("data") or {}
            if kind == "exergy":
                comps = []
                cp = d / "components.csv"
                if cp.is_file():
                    import csv
                    with open(cp, newline="", encoding="utf-8-sig") as fh:
                        for row in csv.DictReader(fh):
                            if str(row.get("Component", "")).strip().upper() == "TOT":
                                continue
                            comps.append({"component": row.get("Component"),
                                          "E_D": row.get("E_D [kW]")})
                res = advmod.advanced_exergy(comps, data.get("un") or {}, data.get("en") or {})
            elif kind == "utility":
                res = advmod.utility_chain(data)
            elif kind in ("stages", "stage_profile"):
                res = advmod.stage_profile(data.get("rows") or [])
            else:
                self._json(400, {"error": "unknown kind"})
                return
            try:
                (d / f"advance_{kind}.json").write_text(
                    json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            self._json(200, {"ok": True, "result": res,
                             "saved": f"/report/{d.name}/advance_{kind}.json"})
            return

        if path == "/api/radfrac_job":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"error": "bad json"})
                return
            d = self._job_dir(str(payload.get("job", "")))
            if d is None:
                self._json(404, {"error": "unknown job"})
                return
            src = None
            for nm in ("work_exergy.bkp", "work.bkp", "input.bkp"):
                if (d / nm).is_file():
                    src = d / nm
                    break
            if src is None:
                self._json(400, {"error": "该任务没有可用的 .bkp 模型文件"})
                return
            rd = d / "rad_job"
            rd.mkdir(parents=True, exist_ok=True)
            import shutil as _sh
            _sh.copyfile(src, rd / "input.bkp")
            (rd / "rad_status.json").write_text(json.dumps(
                {"state": "running", "stage": "已提交", "file": src.name}, ensure_ascii=False), encoding="utf-8")
            with open(rd / "radrun_stdout.log", "ab") as log:
                kwargs = dict(stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT), close_fds=True)
                if sys.platform == "win32":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.Popen([sys.executable, str(ROOT / "radrun.py"), str(rd)], **kwargs)
            self._json(200, {"ok": True, "job": d.name})
            return

        if path == "/api/reanalyze":
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"error": "bad json"})
                return
            d = self._job_dir(str(payload.get("job", "")))
            if d is None:
                self._json(404, {"error": "unknown job"})
                return
            boundary = payload.get("boundary")
            if not isinstance(boundary, dict):
                self._json(400, {"error": "missing boundary"})
                return
            (d / "boundary.json").write_text(json.dumps(boundary, ensure_ascii=False, indent=2), encoding="utf-8")
            econ = payload.get("econ")
            if isinstance(econ, dict):
                (d / "econ.json").write_text(json.dumps(econ, ensure_ascii=False, indent=2), encoding="utf-8")
            (d / "status.json").write_text(json.dumps(
                {"state": "running", "stage": "按新边界重新计算…", "progress": 30, "job": d.name},
                ensure_ascii=False), encoding="utf-8")
            _spawn_pipeline(d, "--reanalyze")
            self._json(200, {"ok": True})
            return

        self._json(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _bind() -> Server:
    port = PREFERRED_PORT
    last_err: Exception | None = None
    for port in range(PREFERRED_PORT, PREFERRED_PORT + 20):
        try:
            return Server((HOST, port), Handler)
        except OSError as e:
            last_err = e
    raise SystemExit(f"无法绑定端口 {PREFERRED_PORT}–{PREFERRED_PORT + 19}: {last_err}")


def main() -> int:
    JOBS.mkdir(parents=True, exist_ok=True)
    srv = _bind()
    port = srv.server_address[1]
    url = f"http://{HOST}:{port}/"
    print("=" * 56)
    print("  Aspen Plus 有效能（㶲）分析 · 拖入即出报告")
    print(f"  请保持本窗口开启。打开浏览器访问：{url}")
    print("  关闭本窗口即停止服务。")
    print("=" * 56, flush=True)
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
