"""生成自包含 HTML 报告（report.html）。只用 pandas + 标准库。"""
from __future__ import annotations

import html
import json
import math
import time
from pathlib import Path
from string import Template

import pandas as pd

_STATIC = Path(__file__).resolve().parent / "static"


def _shared_css() -> str:
    try:
        return (_STATIC / "ui.css").read_text(encoding="utf-8")
    except Exception:
        return ""


def _shared_js() -> str:
    try:
        return (_STATIC / "ui.js").read_text(encoding="utf-8")
    except Exception:
        return ""


_CSS = r"""
/* ---- report-specific additions (loaded after shared ui.css) ---- */
.pagehead{padding:14px 2px 4px}
.pagehead .eyebrow{font-size:12px;font-weight:700;letter-spacing:.14em;color:var(--accent)}
.pagehead h1{font-size:clamp(28px,4vw,38px);line-height:1.16;letter-spacing:-.03em;margin:8px 0 8px;font-weight:700}
.pagehead .sub{font-size:14px;color:var(--muted)}
.pagehead .sub b{color:var(--ink);font-weight:600}
.st{font-size:12.5px;color:var(--muted);max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.st a{color:var(--accent)}
input.num{width:110px;min-height:32px;padding:4px 8px;text-align:right}
.kpis{margin-top:16px}
.callout{margin-top:12px}
.bgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 18px}
.bgrid .grp{grid-column:1/-1;font-weight:600;font-size:12.5px;color:var(--muted);margin-top:4px}
.bgrid label{display:flex;flex-direction:column;gap:5px;font-size:12.5px;color:var(--muted)}
.bgrid input,.bgrid select{width:100%}
.btnrow{margin-top:14px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
#bstate{font-size:12.5px;color:var(--muted)}
iframe.sankey{width:100%;height:680px;border:1px solid var(--line);border-radius:var(--r-md);background:#fff}
.diag-item{list-style:none;display:flex;gap:9px;align-items:flex-start;margin:7px 0;font-size:13.5px;color:var(--muted);line-height:1.68}
.diag-item b{color:var(--ink)}
.diag-item .badge{margin-top:2px}
.card .hint code{font-size:12px}
.dtctl{display:flex;gap:10px 14px;align-items:center;flex-wrap:wrap;margin:2px 0 12px}
.dtctl .lab{font-size:12.5px;color:var(--muted);font-weight:600}
.dtctl .seg{display:inline-flex;gap:4px;padding:3px;background:var(--card-2);border:1px solid var(--line);border-radius:999px}
.dtctl .seg button{min-height:30px;padding:0 12px;border-radius:999px;background:transparent;color:var(--muted);font-size:12.5px;font-weight:600;border:0}
.dtctl .seg button:hover{background:var(--card);color:var(--ink)}
.dtctl .seg button[aria-pressed="true"]{background:var(--ink);color:var(--bg-elev)}
.dtctl select{min-height:36px;padding:5px 34px 5px 12px;font-size:13px;border-radius:999px}
.dtctl .stPinch{font-size:12.5px;color:var(--muted)}
.badge.ok{background:var(--ok-solid)} .badge.action{background:var(--warn-solid)} .badge.warn{background:var(--bad-solid)} .badge.info{background:var(--info-solid)}
@media (max-width:700px){.bgrid{grid-template-columns:1fr}.st{display:inline-block;max-width:46vw;font-size:12px}}
"""



_ADV_JS = r"""
/* ---- 先进㶲 / 塔逐级剖面（并入报告页） ---- */
function rN(v){ if(v===undefined||v===null||String(v).trim()==="") return null; const x=parseFloat(v); return isNaN(x)?null:x; }
function rFmt(x,d){ if(x===undefined||x===null||isNaN(x)) return "—"; return Number(x).toLocaleString(undefined,{minimumFractionDigits:d,maximumFractionDigits:d}); }
function renderExergyResult(res){
  const rows = res.rows || [];
  let h = '<div class="tablewrap"><table class="tbl"><thead><tr><th>部件</th><th>E_D [kW]</th><th>E_D^UN</th><th>E_D^AV 可避免</th><th>E_D^EN 内生</th><th>E_D^EX 外生</th></tr></thead><tbody>';
  rows.forEach(x => { h += '<tr><td>' + aiEsc(x.component) + '</td><td>' + rFmt(x.E_D,2) + '</td><td>' + rFmt(x.E_D_UN,2) + '</td><td>' + rFmt(x.E_D_AV,2) + '</td><td>' + rFmt(x.E_D_EN,2) + '</td><td>' + rFmt(x.E_D_EX,2) + '</td></tr>'; });
  h += '</tbody></table></div>';
  const t = res.totals || {};
  h += '<div class="kpis"><div class="kpi"><div class="l">总 E_D [kW]</div><div class="v">' + rFmt(t.E_D,1) + '</div></div>'
     + '<div class="kpi"><div class="l">可避免合计 E_D^AV [kW]</div><div class="v">' + rFmt(t.E_D_AV,1) + '</div></div>'
     + '<div class="kpi"><div class="l">不可避免合计 E_D^UN [kW]</div><div class="v">' + rFmt(t.E_D_UN,1) + '</div></div>'
     + '<div class="kpi"><div class="l">外生合计 E_D^EX [kW]</div><div class="v">' + rFmt(t.E_D_EX,1) + '</div></div></div>';
  h += '<ul class="notes">' + (res.notes || []).map(x => '<li>' + aiEsc(x) + '</li>').join("") + '</ul>';
  document.getElementById("outExergy").innerHTML = h;
}
function renderAuto(res){
  const rows = res.rows || [];
  let h = '<div class="hint" style="margin-top:10px">自动理想化结果（生成于 ' + aiEsc(res.generated || "") + '）。可理想化部件：' + aiEsc(Object.keys(res.groups || {}).join("、")) + '。</div>';
  h += '<div class="tablewrap"><table class="tbl"><thead><tr><th>部件</th><th>E_D [kW]</th><th>E_D^UN</th><th>E_D^AV 可避免</th><th>E_D^EN 内生</th><th>E_D^EX 外生</th><th>E_D^MEX 混合外生</th><th>来源</th></tr></thead><tbody>';
  rows.forEach(x => { h += '<tr><td>' + aiEsc(x.component) + '</td><td>' + rFmt(x.E_D,2) + '</td><td>' + rFmt(x.E_D_UN,2) + '</td><td>' + rFmt(x.E_D_AV,2) + '</td><td>' + rFmt(x.E_D_EN,2) + '</td><td>' + rFmt(x.E_D_EX,2) + '</td><td>' + rFmt(x.E_D_MEX,2) + '</td><td>' + (x.auto ? "自动理想化" : "仅实际值") + '</td></tr>'; });
  h += '</tbody></table></div>';
  h += '<div class="kpis"><div class="kpi"><div class="l">基准总 E_D [kW]</div><div class="v">' + rFmt(res.base_total_E_D,1) + '</div></div>'
     + '<div class="kpi"><div class="l">全理想化总 E_D [kW]</div><div class="v">' + rFmt(res.all_ideal_total_E_D,1) + '</div></div>'
     + '<div class="kpi"><div class="l">可避免合计 E_D^AV [kW]</div><div class="v">' + rFmt((res.totals || {}).E_D_AV,1) + '</div></div>'
     + '<div class="kpi"><div class="l">外生合计 E_D^EX [kW]</div><div class="v">' + rFmt((res.totals || {}).E_D_EX,1) + '</div></div></div>';
  h += '<ul class="notes">' + (res.notes || []).map(t => '<li>' + aiEsc(t) + '</li>').join("");
  (res.skipped || []).forEach(t => { h += '<li>跳过：' + aiEsc(t) + '</li>'; });
  h += '</ul>';
  document.getElementById("outAuto").innerHTML = h;
}
async function loadAutoResult(){ try{ const r = await fetch("/report/" + encodeURIComponent(JOB) + "/advance_exergy_auto.json"); if(!r.ok) return; renderAuto(await r.json()); }catch(e){} }
async function loadSavedExergy(){
  try{
    const r = await fetch("/report/" + encodeURIComponent(JOB) + "/advance_exergy.json");
    if(!r.ok) return;
    const res = await r.json();
    (res.rows || []).forEach(x => {
      document.querySelectorAll("[data-un]").forEach(el => { if(el.getAttribute("data-un") === x.component && x.E_D_UN !== null && x.E_D_UN !== undefined && !isNaN(x.E_D_UN) && !el.value) el.value = x.E_D_UN; });
      document.querySelectorAll("[data-en]").forEach(el => { if(el.getAttribute("data-en") === x.component && x.E_D_EN !== null && x.E_D_EN !== undefined && !isNaN(x.E_D_EN) && !el.value) el.value = x.E_D_EN; });
    });
    renderExergyResult(res);
  }catch(e){}
}
async function postAdvance(kind, data){
  const r = await fetch("/api/advance", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({job: JOB, kind: kind, data: data})});
  return await r.json();
}
const _btnEx = document.getElementById("btnExergy");
if(_btnEx) _btnEx.addEventListener("click", async () => {
  if(_btnEx.disabled) return;
  const un = {}, en = {};
  document.querySelectorAll("[data-un]").forEach(el => { const x = rN(el.value); if(x !== null) un[el.getAttribute("data-un")] = x; });
  document.querySelectorAll("[data-en]").forEach(el => { const x = rN(el.value); if(x !== null) en[el.getAttribute("data-en")] = x; });
  const st = document.getElementById("stExergy"); st.textContent = "计算中…";
  _btnEx.disabled = true;
  try{
    const d = await postAdvance("exergy", {un: un, en: en});
    renderExergyResult(d.result || {});
    st.textContent = "完成";
  }catch(e){ st.textContent = "失败：" + e; }
  finally{ _btnEx.disabled = false; }
});
const _btnAuto = document.getElementById("btnAuto");
if(_btnAuto) _btnAuto.addEventListener("click", async () => {
  if(_btnAuto.disabled) return;
  const st = document.getElementById("stAuto"); st.textContent = "提交中…";
  _btnAuto.disabled = true;
  const reenable = () => { _btnAuto.disabled = false; };
  let r;
  try{ r = await fetch("/api/advance_auto", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({job: JOB})}); }
  catch(e){ st.textContent = "提交失败：" + e; reenable(); return; }
  if(!r.ok){ st.textContent = "提交失败：" + (await r.text()); reenable(); return; }
  st.textContent = "求解中（约 1 分钟）…";
  const t0 = Date.now();
  const timer = setInterval(async () => {
    try{
      const s = await (await fetch("/api/autostatus?job=" + encodeURIComponent(JOB))).json();
      if(s.state === "running"){ st.textContent = (s.stage || "求解中") + (s.progress ? " · " + s.progress + "%" : ""); }
      else if(s.state === "done"){ clearInterval(timer); st.textContent = "完成"; reenable(); await loadAutoResult(); }
      else if(s.state === "error"){ clearInterval(timer); st.textContent = "失败：" + (s.error || "?"); reenable(); }
      if(Date.now() - t0 > 900000){ clearInterval(timer); st.textContent = "超时（见任务目录 advrun_stdout.log）"; reenable(); }
    }catch(e){}
  }, 1500);
});
const _btnAiEx = document.getElementById("btnAiExergy");
if(_btnAiEx) _btnAiEx.addEventListener("click", async () => {
  if(_btnAiEx.disabled) return;
  const st = document.getElementById("stAiExergy");
  st.textContent = "AI 思考中（最长约 2 分钟）…";
  _btnAiEx.disabled = true;
  try{
    const r = await fetch("/api/ai_advice", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify(Object.assign({job: JOB, kind: "exergy"}, aiCfg()))});
    const d = await r.json();
    if(!d.ok){ st.textContent = "失败：" + (d.error || "?"); return; }
    const adv = d.advice || {}; const un = adv.un || {}, en = adv.en || {}; let cnt = 0;
    document.querySelectorAll("[data-un]").forEach(el => { const k = el.getAttribute("data-un"); if(un[k] !== null && un[k] !== undefined && !isNaN(un[k])){ el.value = un[k]; cnt++; } });
    document.querySelectorAll("[data-en]").forEach(el => { const k = el.getAttribute("data-en"); if(en[k] !== null && en[k] !== undefined && !isNaN(en[k])){ el.value = en[k]; cnt++; } });
    st.textContent = "已填入 " + cnt + " 个建议（模型 " + (d.model || "") + "）；请复核后点「计算先进㶲分解」";
    const basis = adv.basis || {}, notes = adv.notes || [];
    let h = '<ul class="notes">';
    Object.keys(basis).slice(0, 14).forEach(k => { h += '<li>' + aiEsc(k) + '：' + aiEsc(basis[k]) + '</li>'; });
    notes.slice(0, 10).forEach(t => { h += '<li>提示：' + aiEsc(t) + '</li>'; });
    h += '</ul>';
    const box = document.getElementById("advAiBox_exergy"); if(box) box.innerHTML = h;
  }catch(e){ st.textContent = "失败：" + e; }
  finally{ _btnAiEx.disabled = false; }
});
/* 塔逐级剖面 */
function dutyKW(v, u){
  if(v === null || v === undefined) return null;
  const s = String(u || "").toLowerCase().replace(/\s+/g, "");
  let f = 4.184e-3;
  if(s === "cal/sec" || s === "cal/s") f = 4.184e-3;
  else if(s === "kcal/s" || s === "kcal/sec") f = 4.184;
  else if(s === "kcal/hr" || s === "kcal/h") f = 1.163e-3;
  else if(s === "gcal/hr" || s === "gcal/h" || s === "mmkcal/hr" || s === "mmkcal/h") f = 4.184e6 / 3600;
  else if(s === "w" || s === "j/s" || s === "j/sec") f = 1e-3;
  else if(s === "kw" || s === "kj/s" || s === "kj/sec") f = 1;
  else if(s === "mw" || s === "mj/s" || s === "mj/sec") f = 1e3;
  else if(s === "kj/hr" || s === "kj/h") f = 1 / 3600;
  else if(s === "mj/hr" || s === "mj/h") f = 1000 / 3600;
  else if(s === "gj/hr" || s === "gj/h") f = 1e6 / 3600;
  else if(s === "mmbtu/hr" || s === "mmbtu/h") f = 293.071;
  else if(s === "btu/hr" || s === "btu/h") f = 0.293071e-3;
  return v * f;
}
function renderRad(res){
  let h = '<ul class="notes">' + (res.notes || []).map(t => '<li>' + aiEsc(t) + '</li>').join("") + '</ul>';
  (res.blocks || []).forEach(b => {
    h += '<div class="hint" style="margin-top:10px"><b>塔 ' + aiEsc(b.block) + '</b> · 级数 ' + b.n_stages + ' · 顶温 ' + rFmt(b.top_temp,2) + ' °C · 底温 ' + rFmt(b.bottom_temp,2) + ' °C · 回流比 ' + rFmt(b.bu_ratio,3) + '</div>';
    const rows = b.rows || [];
    const stg = b.stages_exergy || {};
    const sr = stg.rows || [];
    const srMap = {}; sr.forEach(r => { srMap[r.stage] = r; });
    if(stg.ok && sr.length){
      const edv = sr.map(r => r.E_D_kW).filter(v => v !== null && v !== undefined);
      const hasNeg = edv.some(v => v < 0);
      const maxAbs = Math.max.apply(null, edv.map(v => Math.abs(v)).concat([1e-9]));
      const w = 660, hh = 176, padL = 52, padR = 16, padT = 26, padB = 26;
      const nS = sr.length;
      const plotH = (hh - padT - padB) * (hasNeg ? 0.5 : 1);
      const base = padT + plotH;
      const bw = (w - padL - padR) / nS;
      let bars = "";
      sr.forEach((r, i) => {
        if(r.E_D_kW === null || r.E_D_kW === undefined) return;
        const hpx = Math.abs(r.E_D_kW) / maxAbs * plotH * 0.90;
        const x = padL + i * bw + bw * 0.16, bwid = Math.max(bw * 0.68, 1.8);
        const y = r.E_D_kW >= 0 ? base - hpx : base;
        bars += '<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + bwid.toFixed(1) + '" height="' + Math.max(hpx,0.8).toFixed(1) + '" rx="1.2" fill="' + (r.E_D_kW >= 0 ? '#1B4F8A' : '#D97706') + '"><title>第' + r.stage + '级 E_D=' + rFmt(r.E_D_kW,2) + ' kW</title></rect>';
      });
      // 横轴理论板刻度自适应步长，避免末级与前一个刻度重叠
      const tickStep = Math.max(1, Math.ceil(nS / 12));
      let lbl = "", lastTickX = -999;
      sr.forEach((r, i) => {
        const cx = padL + i * bw + bw / 2;
        const isLast = (i === nS - 1);
        const isFirst = (i === 0);
        const isStep = (r.stage % tickStep === 0);
        if(isFirst || (isStep && cx - lastTickX >= 28 && (!isLast || cx - lastTickX >= 24)) || (isLast && cx - lastTickX >= 22)){
          lbl += '<text x="' + cx.toFixed(1) + '" y="' + (hh - 8) + '" font-size="10" fill="#475569" text-anchor="middle">' + r.stage + '</text>';
          lastTickX = cx;
        }
      });
      const gridTop = '<line x1="' + padL + '" y1="' + (padT + plotH * 0.10).toFixed(1) + '" x2="' + (w - padR) + '" y2="' + (padT + plotH * 0.10).toFixed(1) + '" stroke="#E2E8F0" stroke-dasharray="3,3" stroke-width="0.8"></line>';
      const ylab = '<text x="8" y="15" font-size="11.5" fill="#1A202C" font-weight="600">逐级㶲损 E<tspan baseline-shift="sub" font-size="8.5">D,i</tspan> [kW]</text>'
        + '<text x="' + (padL - 6) + '" y="' + (padT + plotH * 0.10 + 3).toFixed(1) + '" font-size="9.5" fill="#64748B" text-anchor="end">' + (maxAbs >= 100 ? maxAbs.toFixed(0) : maxAbs.toFixed(1)) + '</text>'
        + '<text x="' + (padL - 6) + '" y="' + (base + 3).toFixed(1) + '" font-size="9.5" fill="#64748B" text-anchor="end">0</text>';
      const zeroLine = '<line x1="' + padL + '" y1="' + base.toFixed(1) + '" x2="' + (w - padR) + '" y2="' + base.toFixed(1) + '" stroke="#64748B" stroke-width="1"></line>';
      h += '<svg width="' + w + '" height="' + hh + '" style="max-width:100%;background:#FFFFFF;border:1px solid #CBD5E1;border-radius:8px;margin-top:6px;font-family:\'Times New Roman\',SimSun,serif">' + gridTop + ylab + zeroLine + bars + lbl + '</svg>';
      const ck = stg.checks || {};
      h += '<div class="kpis"><div class="kpi"><div class="l">逐级㶲损合计 ΣE<sub>D</sub> [kW]</div><div class="v">' + rFmt(stg.total_E_D_kW,1) + '</div></div>'
        + '<div class="kpi"><div class="l">最大㶲损级</div><div class="v">' + (stg.worst_stage !== undefined ? stg.worst_stage : "—") + '</div></div>'
        + '<div class="kpi"><div class="l">最大级㶲损 [kW]</div><div class="v">' + rFmt(stg.worst_E_D_kW,1) + '</div></div>'
        + '<div class="kpi"><div class="l">校验：焓偏差 / 能量闭合</div><div class="v" style="font-size:13px;line-height:1.5">' + rFmt(ck.max_h_dev_J_mol,2) + ' J/mol<br>' + ((ck.max_energy_resid_rel !== undefined && ck.max_energy_resid_rel !== null) ? (ck.max_energy_resid_rel*100).toExponential(1) + ' %' : "—") + '</div></div></div>';
      if(stg.notes && stg.notes.length) h += '<ul class="notes">' + stg.notes.map(t => '<li>' + aiEsc(t) + '</li>').join("") + '</ul>';
    } else if(stg.notes && stg.notes.length){
      h += '<ul class="notes">' + stg.notes.map(t => '<li>' + aiEsc(t) + '</li>').join("") + '</ul>';
    }
    if(rows.length){
      const w = 660, h2 = 142, padL = 52, padR = 18, padT = 26, padB = 24;
      const tcol = rows.map(r => { const e = srMap[r.stage] || {}; return (e.T_C !== undefined && e.T_C !== null) ? e.T_C : r.B_TEMP; });
      const tv = tcol.filter(v => v !== null && v !== undefined);
      if(tv.length){
        const tmin = Math.min.apply(null, tv), tmax = Math.max.apply(null, tv);
        const tspan = Math.max(1e-6, tmax - tmin);
        const X = i => padL + i * (w - padL - padR) / Math.max(1, rows.length - 1);
        const Y = v => h2 - padB - (v - tmin) / tspan * (h2 - padT - padB);
        const pts = tcol.map((v, i) => (v === null || v === undefined) ? null : (X(i).toFixed(1) + "," + Y(v).toFixed(1))).filter(Boolean).join(" ");
        const tAxes = '<line x1="' + padL + '" y1="' + padT + '" x2="' + padL + '" y2="' + (h2 - padB) + '" stroke="#CBD5E1" stroke-width="0.9"></line>'
          + '<line x1="' + padL + '" y1="' + (h2 - padB) + '" x2="' + (w - padR) + '" y2="' + (h2 - padB) + '" stroke="#CBD5E1" stroke-width="0.9"></line>'
          + '<text x="' + (padL - 6) + '" y="' + (padT + 4) + '" font-size="9.5" fill="#64748B" text-anchor="end">' + tmax.toFixed(1) + '</text>'
          + '<text x="' + (padL - 6) + '" y="' + (h2 - padB + 3) + '" font-size="9.5" fill="#64748B" text-anchor="end">' + tmin.toFixed(1) + '</text>'
          + '<text x="' + padL + '" y="' + (h2 - 8) + '" font-size="9.5" fill="#64748B" text-anchor="start">第 ' + rows[0].stage + ' 级</text>'
          + '<text x="' + (w - padR) + '" y="' + (h2 - 8) + '" font-size="9.5" fill="#64748B" text-anchor="end">第 ' + rows[rows.length - 1].stage + ' 级</text>';
        h += '<svg width="' + w + '" height="' + h2 + '" style="max-width:100%;background:#FFFFFF;border:1px solid #CBD5E1;border-radius:8px;margin-top:6px;font-family:\'Times New Roman\',SimSun,serif">'
          + tAxes + '<polyline fill="none" stroke="#1B4F8A" stroke-width="2.1" points="' + pts + '"></polyline>'
          + '<text x="8" y="15" font-size="11.5" fill="#1A202C" font-weight="600">温度剖面 T [°C]：' + tmin.toFixed(1) + ' → ' + tmax.toFixed(1) + '</text></svg>';
      }
    }
    const u = b.units || {};
    h += '<div class="tablewrap" style="max-height:380px;overflow:auto;margin-top:8px"><table class="tbl"><thead><tr><th>级</th><th>T [°C]</th><th>p [bar]</th><th>L [kmol/h]</th><th>V [kmol/h]</th><th>hL [' + aiEsc(u.LIQ_ENTH || "") + ']</th><th>hV [' + aiEsc(u.VAP_ENTH || "") + ']</th><th>Q [kW]</th><th>E_D [kW]</th><th>标记</th></tr></thead><tbody>';
    rows.forEach(r => {
      const e = srMap[r.stage] || {};
      // 优先用 stages_exergy.rows 的标准单位字段（°C / bar / kmol/h / kW），缺则退回原始值
      const Tv = (e.T_C !== undefined && e.T_C !== null) ? e.T_C : r.B_TEMP;
      const Pv = (e.P_bar !== undefined && e.P_bar !== null) ? e.P_bar : r.B_PRES;
      const Lv = (e.L_kmolh !== undefined && e.L_kmolh !== null) ? e.L_kmolh : r.LIQ_FLOW;
      const Vv = (e.V_kmolh !== undefined && e.V_kmolh !== null) ? e.V_kmolh : r.VAP_FLOW;
      const q = (e.Q_kW !== undefined && e.Q_kW !== null) ? e.Q_kW : dutyKW(r.DUTY, u.DUTY);
      h += '<tr><td>' + r.stage + '</td><td>' + rFmt(Tv,2) + '</td><td>' + rFmt(Pv,4) + '</td><td>' + rFmt(Lv,1) + '</td><td>' + rFmt(Vv,1) + '</td><td>' + rFmt(r.LIQ_ENTH,1) + '</td><td>' + rFmt(r.VAP_ENTH,1) + '</td><td>' + (q !== null && Math.abs(q) > 1e-3 ? rFmt(q,1) : "—") + '</td><td><b>' + rFmt(e.E_D_kW,2) + '</b></td><td style="text-align:left;font-size:12px;color:#8E8E93">' + aiEsc(e.flag || "") + '</td></tr>';
    });
    h += '</tbody></table></div>';
  });
  if(!(res.blocks || []).length && !(res.notes || []).length) h += '<p class="hint">没有返回逐级数据。</p>';
  document.getElementById("outRad").innerHTML = h;
}
async function loadSavedRad(){
  try{
    const r = await fetch("/report/" + encodeURIComponent(JOB) + "/rad_job/radfrac.json");
    if(!r.ok) return;
    renderRad(await r.json());
  }catch(e){}
}
const _btnRadJob = document.getElementById("btnRadJob");
if(_btnRadJob) _btnRadJob.addEventListener("click", async () => {
  if(_btnRadJob.disabled) return;
  const st = document.getElementById("stRad"); st.textContent = "提交中…";
  _btnRadJob.disabled = true;
  const reenable = () => { _btnRadJob.disabled = false; };
  let r, d0;
  try{
    r = await fetch("/api/radfrac_job", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({job: JOB})});
    d0 = await r.json();
  }catch(e){ st.textContent = "提交失败：" + e; reenable(); return; }
  if(!r.ok || d0.error){ st.textContent = "失败：" + (d0.error || r.status); reenable(); return; }
  st.textContent = "Aspen 运行中（约 20–60 秒）…";
  const t0 = Date.now();
  const timer = setInterval(async () => {
    try{
      const s = await (await fetch("/api/radstatus?job=" + encodeURIComponent(JOB))).json();
      if(s.state === "running"){ st.textContent = (s.stage || "运行中") + "…"; }
      else if(s.state === "done"){ clearInterval(timer); st.textContent = "完成"; reenable(); const res = await (await fetch("/report/" + encodeURIComponent(JOB) + "/rad_job/radfrac.json")).json(); renderRad(res); }
      else if(s.state === "error"){ clearInterval(timer); st.textContent = "失败：" + (s.error || "?"); reenable(); }
      if(Date.now() - t0 > 600000){ clearInterval(timer); st.textContent = "超时"; reenable(); }
    }catch(e){}
  }, 1200);
});
const _btnStages = document.getElementById("btnStages");
function renderStagesResult(res){
  let h = "";
  if(res.ok === false){ h = '<div class="err">' + (res.errors || []).map(aiEsc).join("<br>") + '</div>'; }
  else{
    h += '<div class="tablewrap"><table class="tbl"><thead><tr><th>级号</th><th>E_in [kW]</th><th>E_out [kW]</th><th>E_D,stage [kW]</th><th>累积 E_D [kW]</th></tr></thead><tbody>';
    (res.rows || []).forEach(x => { h += '<tr><td>' + x.stage + '</td><td>' + rFmt(x.E_in_kW,2) + '</td><td>' + rFmt(x.E_out_kW,2) + '</td><td>' + rFmt(x.E_D_kW,2) + '</td><td>' + rFmt(x.cum_E_D_kW,2) + '</td></tr>'; });
    h += '</tbody></table></div>';
    const sf = res.summary || {};
    h += '<div class="kpis"><div class="kpi"><div class="l">级数</div><div class="v">' + sf.stages + '</div></div><div class="kpi"><div class="l">总逐级㶲损 [kW]</div><div class="v">' + rFmt(sf.E_D_total_kW,1) + '</div></div><div class="kpi"><div class="l">最大㶲损级</div><div class="v">' + sf.worst_stage + '</div></div><div class="kpi"><div class="l">最大级㶲损 [kW]</div><div class="v">' + rFmt(sf.worst_E_D_kW,1) + '</div></div></div>';
    h += '<ul class="notes">' + (res.notes || []).map(x => '<li>' + aiEsc(x) + '</li>').join("") + '</ul>';
  }
  const box = document.getElementById("outStages"); if(box) box.innerHTML = h;
}
async function loadSavedStages(){
  try{
    const r = await fetch("/report/" + encodeURIComponent(JOB) + "/advance_stages.json");
    if(!r.ok) return;
    const res = await r.json();
    if(res && res.ok === false && !(res.errors || []).length) return;
    renderStagesResult(res);
  }catch(e){}
}
if(_btnStages) _btnStages.addEventListener("click", async () => {
  if(_btnStages.disabled) return;
  const lines = document.getElementById("stageCsv").value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  const rows = [];
  for(const ln of lines){ const p = ln.split(/[,，\t]+/).map(s => s.trim()); if(p.length < 3 || isNaN(parseFloat(p[0]))) continue; rows.push({stage: p[0], E_in_kW: p[1], E_out_kW: p[2]}); }
  const st = document.getElementById("stStages");
  if(!rows.length){ st.textContent = "文本区为空或格式不符：请粘贴至少一行 级号,E_in,E_out"; return; }
  st.textContent = "计算中…";
  _btnStages.disabled = true;
  try{
    const d = await postAdvance("stages", {rows: rows});
    renderStagesResult(d.result || {});
    st.textContent = "完成";
  }catch(e){ st.textContent = "失败：" + e; }
  finally{ _btnStages.disabled = false; }
});
/* ---- ΔTmin 切换：重算并刷新整份报告 ---- */
function rDtBusy(on){
  document.querySelectorAll("#rDtQuick button").forEach(function(b){ b.disabled = !!on; });
  const sel = document.getElementById("rSelDt"); if(sel) sel.disabled = !!on;
}
function rDtMark(dt){
  document.querySelectorAll("#rDtQuick button").forEach(function(b){
    b.setAttribute("aria-pressed", Math.abs(parseFloat(b.getAttribute("data-dt")) - dt) < 1e-9 ? "true" : "false");
  });
  const sel = document.getElementById("rSelDt");
  if(sel && Array.prototype.some.call(sel.options, function(o){ return Math.abs(parseFloat(o.value) - dt) < 1e-9; })) sel.value = String(dt);
}
async function rChangeDt(dt){
  if(rChangeDt._busy) return;
  rChangeDt._busy = true;
  const st = document.getElementById("rStPinch");
  const oldPressed = Array.prototype.map.call(document.querySelectorAll("#rDtQuick button"), function(b){ return b.getAttribute("aria-pressed"); });
  rDtMark(dt); rDtBusy(true);
  if(st) st.textContent = "正在按 ΔTmin = " + dt + " K 重算…";
  function fail(msg){
    rChangeDt._busy = false; rDtBusy(false);
    document.querySelectorAll("#rDtQuick button").forEach(function(b, i){ if(oldPressed[i] != null) b.setAttribute("aria-pressed", oldPressed[i]); });
    if(st) st.textContent = msg;
  }
  try{
    const s0 = await (await fetch("/api/status?job=" + encodeURIComponent(JOB))).json();
    const u0 = s0.updated || "";
    const r = await fetch("/api/pinch?job=" + encodeURIComponent(JOB) + "&dtmin=" + encodeURIComponent(dt));
    const d = await r.json();
    if(d.error){ fail("重算失败：" + d.error); return; }
    if(st) st.textContent = "已算完，正在更新报告页…";
    try{ sessionStorage.setItem("exergy_keep_pinch", "1"); }catch(e){}
    const t0 = Date.now();
    const timer = setInterval(async () => {
      try{
        const s = await (await fetch("/api/status?job=" + encodeURIComponent(JOB))).json();
        if(s.state === "done" && s.updated && s.updated !== u0){ clearInterval(timer); location.reload(); }
        else if(s.state === "error"){ clearInterval(timer); fail("重算失败：" + (s.error || "?")); }
        if(Date.now() - t0 > 90000){ clearInterval(timer); fail("刷新超时，请手动刷新页面"); }
      }catch(e){}
    }, 700);
  }catch(e){ fail("重算失败：" + e); }
}
(function(){
  const sel = document.getElementById("rSelDt");
  if(sel) sel.addEventListener("change", function(){ rChangeDt(parseFloat(sel.value)); });
  document.querySelectorAll("#rDtQuick button").forEach(function(b){ b.addEventListener("click", function(){ rChangeDt(parseFloat(b.getAttribute("data-dt"))); }); });
  /* ΔTmin 切换后整页刷新：回到夹点章节，不丢位置 */
  try{
    if(sessionStorage.getItem("exergy_keep_pinch")){
      sessionStorage.removeItem("exergy_keep_pinch");
      setTimeout(function(){
        const el = document.querySelector(".dtctl");
        if(el && el.scrollIntoView) el.scrollIntoView({block: "center"});
      }, 350);
    }
  }catch(e){}
})();
/* ---- 公用工程链估算（报告页内） ---- */
function uN(v){ if(v===undefined||v===null||String(v).trim()==="") return null; const x=parseFloat(v); return isNaN(x)?null:x; }
function uVal(id){ const el=document.getElementById(id); return el ? el.value : ""; }
function renderUtilityResult(res){
  const box = document.getElementById("outUtility"); if(!box) return;
  if(res.ok === false){ box.innerHTML = '<div class="err">' + (res.errors||[]).map(aiEsc).join("<br>") + '</div>'; return; }
  const x = res.results || {};
  let h = '<div class="kpis">'
    + '<div class="kpi accent"><span class="lbl">链㶲效率 ε_chain</span><span class="val">' + rFmt(x.eta_chain_pct,1) + '<small>%</small></span></div>'
    + '<div class="kpi"><span class="lbl">输入㶲 E_F</span><span class="val">' + rFmt(x.E_F_total_kW,1) + '<small>kW</small></span></div>'
    + '<div class="kpi"><span class="lbl">用热㶲 E_P</span><span class="val">' + rFmt(x.E_P_kW,1) + '<small>kW</small></span></div>'
    + '<div class="kpi"><span class="lbl">链㶲损 E_D,chain</span><span class="val">' + rFmt(x.E_D_chain_kW,1) + '<small>kW</small></span></div></div>';
  h += '<div class="tablewrap" style="margin-top:10px"><table class="tbl"><thead><tr><th>环节</th><th>能量 [kW]</th><th>㶲 [kW]</th></tr></thead><tbody>';
  (res.steps||[]).forEach(st => { h += '<tr><td>' + aiEsc(st.step) + '</td><td>' + rFmt(st.energy_kW,1) + '</td><td>' + rFmt(st.exergy_kW,1) + '</td></tr>'; });
  h += '</tbody></table></div><ul class="notes">' + (res.notes||[]).map(t => '<li>' + aiEsc(t) + '</li>').join("") + '</ul>';
  box.innerHTML = h;
}
async function loadSavedUtility(){
  try{
    const r = await fetch("/report/" + encodeURIComponent(JOB) + "/advance_utility.json");
    if(!r.ok) return;
    renderUtilityResult(await r.json());
  }catch(e){}
}
const _btnUtility = document.getElementById("btnUtility");
if(_btnUtility) _btnUtility.addEventListener("click", async () => {
  if(_btnUtility.disabled) return;
  const st = document.getElementById("stUtility"); if(st) st.textContent = "计算中…";
  const data = {Q_proc_kW: uN(uVal("u_q")), T_proc_C: uN(uVal("u_tp")), T0_C: uN(uVal("u_t0")), eta_boiler_pct: uN(uVal("u_eta")),
                phi_fuel: uN(uVal("u_phi")), pipe_loss_pct: uN(uVal("u_pipe")), Q_ret_kW: uN(uVal("u_ret")),
                T_ret_C: uN(uVal("u_tret")), elec_kW: uN(uVal("u_elec"))};
  _btnUtility.disabled = true;
  try{
    const r = await fetch("/api/advance", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({job: JOB, kind:"utility", data: data})});
    const d = await r.json();
    renderUtilityResult(d.result || {});
    if(st) st.textContent = "完成";
  }catch(e){ if(st) st.textContent = "失败：" + e; }
  finally{ _btnUtility.disabled = false; }
});
const _btnAiUtility = document.getElementById("btnAiUtility");
if(_btnAiUtility) _btnAiUtility.addEventListener("click", async () => {
  if(_btnAiUtility.disabled) return;
  const st = document.getElementById("stAiUtility"); if(st) st.textContent = "AI 思考中（最长约 2 分钟）…";
  _btnAiUtility.disabled = true;
  try{
    const r = await fetch("/api/ai_advice", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify(Object.assign({job: JOB, kind:"utility"}, aiCfg()))});
    const d = await r.json();
    if(!d.ok){ if(st) st.textContent = "失败：" + (d.error || "?"); return; }
    const v = (d.advice && d.advice.values) || {};
    const map = {Q_proc_kW:"u_q", T_proc_C:"u_tp", T0_C:"u_t0", eta_boiler_pct:"u_eta", phi_fuel:"u_phi",
                 pipe_loss_pct:"u_pipe", Q_ret_kW:"u_ret", T_ret_C:"u_tret", elec_kW:"u_elec"};
    let cnt = 0;
    Object.keys(map).forEach(k => { const el = document.getElementById(map[k]); if(el && v[k] !== null && v[k] !== undefined && !isNaN(v[k])){ el.value = v[k]; cnt++; } });
    if(st) st.textContent = "已填入 " + cnt + " 个参数（模型 " + (d.model || "") + "）；复核后点「计算公用工程链」";
    const adv = d.advice || {}; const basis = adv.basis || {}; const notes = adv.notes || [];
    let h = '<ul class="notes">';
    Object.keys(basis).slice(0, 14).forEach(k => { h += '<li>' + aiEsc(k) + '：' + aiEsc(basis[k]) + '</li>'; });
    notes.slice(0, 10).forEach(t => { h += '<li>提示：' + aiEsc(t) + '</li>'; });
    h += '</ul>';
    const box = document.getElementById("advAiBox_utility"); if(box) box.innerHTML = h;
  }catch(e){ if(st) st.textContent = "失败：" + e; }
  finally{ _btnAiUtility.disabled = false; }
});
try { loadSavedExergy(); loadAutoResult(); loadSavedRad(); loadSavedUtility(); loadSavedStages(); } catch (e) {}
"""


_BODY = Template(r"""
<div class="ui-head">
<div class="ui-top">
  <div class="ui-top-in">
    <a class="brand" href="/?job=$job"><span class="logo">㶲</span>分析报告</a>
    <span class="jobchip" title="$filename · $job">$filename · $job</span>
    <span class="spacer"></span>
    <span id="stDocx" class="st" title=""></span>
    <div class="ui-actions">
      <button type="button" class="btn btn-secondary btn-sm" id="btnXlsx">导出 Excel</button>
      <button type="button" class="btn btn-plain btn-sm" id="btnDocxCharts">导出 Word（仅图表）</button>
      <button type="button" class="btn btn-primary btn-sm" id="btnDocxAi">导出 Word（含 AI 分析）</button>
      <a class="btn btn-quiet btn-sm" href="/?job=$job">换一个文件</a>
      <button type="button" class="btn btn-quiet btn-sm" data-stop-aspen title="结束本机后台运行的 Aspen Plus 进程（AspenPlus.exe / apmain.exe）">停止 Aspen</button>
    </div>
  </div>
</div>
<div class="secnav" id="secnav"><div class="secnav-in">
  <a href="#sec-overview">概览</a>
  <a href="#sec-energy">① 能量收支</a>
  <a href="#sec-pinch">② 夹点与余热</a>
  <a href="#sec-exergy">③ 㶲损失与㶲流</a>
  <a href="#sec-econ">④ 经济与环境</a>
  <a href="#sec-thermo">⑤ 图表</a>
  <a href="#sec-notes">⑥ 边界与诊断</a>
</div></div>
</div>

<main class="wrap">
<header class="pagehead" id="sec-overview">
  <div class="eyebrow">ASPEN PLUS · EXERGY &amp; ENERGY ANALYSIS REPORT</div>
  <h1>有效能（㶲）与能量分析报告</h1>
  <div class="sub">源文件 <b>$filename</b> &nbsp;·&nbsp; 生成于 $generated &nbsp;·&nbsp; ExerPy $exerpy_version &nbsp;·&nbsp; $file_size</div>
</header>

<section class="kpis">
  <div class="kpi accent">
    <span class="lbl">㶲效率 ε</span>
    <span class="val">$eps</span>
    <span class="sub">总㶲效率 ε = E_P / E_F（含过路化学㶲；目的㶲效率见 ③ 部件㶲平衡下方的表）</span>
  </div>
  <div class="kpi">
    <span class="lbl">输入㶲 E_F</span>
    <span class="val">$ef<small>kW</small></span>
    <span class="sub">燃料/进料侧净输入</span>
  </div>
  <div class="kpi">
    <span class="lbl">产品㶲 E_P</span>
    <span class="val">$ep<small>kW</small></span>
    <span class="sub">产品侧净产出</span>
  </div>
  <div class="kpi">
    <span class="lbl">㶲损 E_D</span>
    <span class="val">$ed<small>kW</small></span>
    <span class="sub">损失 E_L = $el kW</span>
  </div>
</section>

<nav class="steps" aria-label="分析顺序">
  <span class="steplbl">分析顺序</span>
  <a href="#sec-energy"><b>1</b> 能量收支</a><i>→</i>
  <a href="#sec-pinch"><b>2</b> 夹点与余热</a><i>→</i>
  <a href="#sec-exergy"><b>3</b> 㶲损失与㶲流</a><i>→</i>
  <a href="#sec-econ"><b>4</b> 经济与环境</a><i>→</i>
  <a href="#sec-thermo"><b>5</b> 图表</a><i>→</i>
  <a href="#sec-notes"><b>6</b> 边界与诊断</a>
</nav>

$relaxed_callout
$extended_callout

$boundary_callout
$exergy_breakdown_callout

<section class="card" id="sec-energy">
  <h2><span class="stepno">1</span>能量收支（第一定律） <span class="tag">用了多少热和冷、账对不对</span></h2>
  $energy_kpis_block
  $energy_block
  $state_block
  $utility_tool_block
</section>

$pinch_block

<div id="sec-exergy">
<section class="card" id="sec-components">
  <h2><span class="stepno">3</span>部件㶲平衡 <span class="tag">输入 E_F / 产出 E_P / 损失 E_D / 改进潜力 IP</span></h2>
  <p class="hint">E_D 越大越值得优先关注；y 是部件㶲损占系统输入的比例，y* 是占全部㶲损的比例；IP = E_D×(1−ε) 为粗略改进潜力上界（kW）。E_D 为极小负值（1 kW 级）属 Aspen 物流表舍入偏差；明显为负的部件会在诊断区给出模型自洽性告警（如 Mixer 指定了高于入口的出口压力）。</p>
  <div class="tablewrap">$table_components</div>
  <div class="dl"><a href="components.csv" download>下载部件表 CSV</a></div>
</section>

$purpose_block

$advanced_exergy_block

$stages_block

<section class="card" id="sec-streams">
  <h2>物流㶲 <span class="tag">每股物流带进带出多少㶲</span></h2>
  <p class="hint">e^PH = 物理㶲（温度、压力）；e^CH = 化学㶲（组成与反应能力）；E = 㶲流率。</p>
  <div class="tablewrap">$table_material</div>
  <div class="dl"><a href="material_connections.csv" download>下载物流表 CSV</a></div>
</section>

<section class="card" id="sec-energy-streams">
  <h2>功 / 热流 <span class="tag">Energy streams</span></h2>
  <div class="tablewrap">$table_energy</div>
  <div class="dl"><a href="non_material_connections.csv" download>下载非物流表 CSV</a></div>
</section>

<section class="card">
  <h2>㶲瀑布图 <span class="tag">输入㶲如何一路损失到产品㶲</span></h2>
  $waterfall_block
</section>

<section class="card">
  <h2>㶲流图（Grassmann 图） <span class="tag">各股㶲从哪里来、到哪里去</span></h2>
  $sankey_block
</section>
</div>

<div id="sec-econ">
$econ_section

$env_section

$ai_card_block
</div>

$thermo_block

<div id="sec-notes">
$method_block
<section class="card">
  <h2><span class="stepno">6</span>边界与诊断 <span class="tag">边界口径、经济环境参数、模型自检与告警</span></h2>
  <details>
    <summary>边界设置（高级 · 可修改后重算）</summary>
    <p class="hint">每格填物流名（逗号分隔，留空 = 无）；静㶲按 E = inputs − outputs 计算。改完点「按此边界重新计算」，几秒后本页刷新。</p>
    <form id="boundary">
      <div class="bgrid">
        <div class="grp">燃料侧 E_F</div>
        <label>inputs（进入系统）<input id="ef_in" value="$ef_in"></label>
        <label>outputs（离开系统）<input id="ef_out" value="$ef_out"></label>
        <div class="grp">产品侧 E_P</div>
        <label>inputs（产品流出）<input id="ep_in" value="$ep_in"></label>
        <label>outputs（产品流入，作减项）<input id="ep_out" value="$ep_out"></label>
        <div class="grp">损失侧 E_L</div>
        <label>inputs（损失流出）<input id="el_in" value="$el_in"></label>
        <label>outputs（损失流入，作减项）<input id="el_out" value="$el_out"></label>
      </div>
      <div class="btnrow">
        <button type="submit" class="btn btn-primary" id="bsubmit">按此边界重新计算</button>
        <button type="button" class="btn btn-secondary" id="brestore">恢复自动边界</button>
        <span id="bstate"></span>
      </div>
    </form>
  </details>
</section>

$econ_form_block

<section class="card">
  <details>
    <summary>模型信息与诊断（告警与解析信息）</summary>
    <div class="kv">
      <div><span>源文件</span><b>$filename</b></div>
      <div><span>文件大小</span><b>$file_size</b></div>
      <div><span>上传时间</span><b>$uploaded</b></div>
      <div><span>部件（blocks）</span><b>$n_components</b></div>
      <div><span>流股连接</span><b>$n_connections（物料 $n_material）</b></div>
      <div><span>参考环境</span><b>$ambient_text</b></div>
      <div><span>解析方式</span><b>Aspen COM 自动运行 + ExerPy 解析</b></div>
      <div><span>求解器</span><b>ExerPy $exerpy_version</b></div>
    </div>
    $notes_block
    $ai_block
  </details>
</section>
</div>

<footer class="ui-foot">本报告由 Aspen Plus 有效能分析工具（ExerPy $exerpy_version）自动生成 · $generated · 单位：kW / °C / bar（物流表）</footer>
</main>

<script>$ui_js</script>
<script>
const JOB = "$job";
try { localStorage.setItem("exergy_last_job", JOB); } catch (e) {}
const AUTO = $auto_json;
let AI_MODELS = $ai_models_json;
try { if (window.UI) { UI.initSecNav(document.getElementById("secnav")); UI.bindZoom(document); } } catch (e) {}
function splitList(v){ return String(v || "").split(/[,，;；\s]+/).map(s=>s.trim()).filter(Boolean); }
function fillBoundary(b){
  document.getElementById("ef_in").value  = ((b.E_F && b.E_F.inputs)  || []).join(", ");
  document.getElementById("ef_out").value = ((b.E_F && b.E_F.outputs) || []).join(", ");
  document.getElementById("ep_in").value  = ((b.E_P && b.E_P.inputs)  || []).join(", ");
  document.getElementById("ep_out").value = ((b.E_P && b.E_P.outputs) || []).join(", ");
  document.getElementById("el_in").value  = ((b.E_L && b.E_L.inputs)  || []).join(", ");
  document.getElementById("el_out").value = ((b.E_L && b.E_L.outputs) || []).join(", ");
}
function collectBoundary(){
  return {
    E_F: {inputs: splitList(document.getElementById("ef_in").value),  outputs: splitList(document.getElementById("ef_out").value)},
    E_P: {inputs: splitList(document.getElementById("ep_in").value),  outputs: splitList(document.getElementById("ep_out").value)},
    E_L: {inputs: splitList(document.getElementById("el_in").value),  outputs: splitList(document.getElementById("el_out").value)}
  };
}
function numOrNull(v){
  if(v === undefined || v === null || String(v).trim() === ""){ return null; }
  const x = parseFloat(v); return isNaN(x) ? null : x;
}
function collectEcon(){
  const pp = document.getElementById("cs_power");
  if(!pp){ return null; }
  const z = {};
  document.querySelectorAll("[data-compz]").forEach(el => {
    const x = numOrNull(el.value);
    if(x !== null){ z[el.getAttribute("data-compz")] = x; }
  });
  const g = (id) => { const el = document.getElementById(id); return el ? numOrNull(el.value) : null; };
  return {power_price: numOrNull(pp.value), feed_price: g("cs_feed"),
          co2_power: g("cs_co2_power"), co2_feed: g("cs_co2_feed"), z: z};
}
function bState(t){
  ["bstate", "bstate2"].forEach(function(id){ const el = document.getElementById(id); if(el) el.textContent = t; });
}
async function submitBoundary(){
  const btns = ["bsubmit", "bsubmit2", "brestore"].map(function(id){ return document.getElementById(id); }).filter(Boolean);
  const unlock = function(){ btns.forEach(function(b){ b.disabled = false; }); };
  bState("正在重新计算…"); btns.forEach(function(b){ b.disabled = true; });
  try {
    const r = await fetch("/api/reanalyze", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({job: JOB, boundary: collectBoundary(), econ: collectEcon()})});
    if(!r.ok){ bState("提交失败（HTTP " + r.status + "）"); unlock(); return; }
    const started = Date.now();
    const timer = setInterval(async () => {
      try {
        const s = await (await fetch("/api/status?job=" + encodeURIComponent(JOB))).json();
        if(s.state === "done" && s.stage === "完成"){ clearInterval(timer); location.reload(); return; }
        if(s.state === "error"){ clearInterval(timer); bState("重算失败：" + (s.error || s.stage || "")); unlock(); return; }
        if(Date.now() - started > 180000){ clearInterval(timer); bState("超时，请刷新页面查看"); unlock(); return; }
      } catch(e) {}
    }, 700);
  } catch(e) { bState("提交失败：" + e); unlock(); }
}
function aiEsc(s){ return String(s).replace(/[<>&"]/g, c => ({"<":"&lt;",">":"&gt;","&":"&amp;","\"":"&quot;"}[c])); }
function aiCfg(){
  const g = id => ((document.getElementById(id) || {}).value || "").trim();
  return {url: g("ai_url"), key: g("ai_key"), model: g("ai_model"), reasoning_effort: g("ai_effort")};
}
function aiFillEfforts(){
  const sel = document.getElementById("ai_model");
  const ef = document.getElementById("ai_effort");
  if(!sel || !ef){ return; }
  const m = (AI_MODELS || []).find(x => String(x.id) === String(sel.value));
  const list = (m && m.efforts && m.efforts.length) ? m.efforts.slice() : ["low", "medium", "high"];
  const cur = ef.value;
  ef.innerHTML = list.map(e => '<option value="' + aiEsc(e) + '">' + aiEsc(e) + '</option>').join("");
  if(list.indexOf(cur) >= 0){ ef.value = cur; }
  else if(m && m.default_effort && list.indexOf(m.default_effort) >= 0){ ef.value = m.default_effort; }
  else if(list.indexOf("high") >= 0){ ef.value = "high"; }
}
async function aiLoadModels(){
  const st = document.getElementById("stAiModels");
  const url = ((document.getElementById("ai_url") || {}).value || "").trim();
  const key = ((document.getElementById("ai_key") || {}).value || "").trim();
  if(!url){ st.textContent = "先填 API URL（API Key 留空 = 用本机已保存的 Key）"; return; }
  st.textContent = "拉取模型列表…";
  try{
    const r = await fetch("/api/ai_models", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({url: url, key: key})});
    const d = await r.json();
    if(!d.ok){ st.textContent = "失败：" + (d.error || "?"); return; }
    const list = (d.models || []).map(m => (typeof m === "string") ? {id: m, name: m, efforts: []} : m);
    if(list.length){ AI_MODELS = list; }
    const sel = document.getElementById("ai_model");
    const prev = sel.value;
    sel.innerHTML = list.map(m => '<option value="' + aiEsc(m.id) + '">' + aiEsc((m.name || m.id) + "（" + m.id + "）") + '</option>').join("");
    if(prev && list.some(m => m.id === prev)){ sel.value = prev; }
    else if(list.some(m => m.id === "cn:deepseek-v4.1-flash")){ sel.value = "cn:deepseek-v4.1-flash"; }
    aiFillEfforts();
    st.textContent = "已拉到 " + list.length + " 个模型，已选 " + sel.value;
  }catch(e){ st.textContent = "失败：" + e; }
}
async function aiSuggest(){
  const st = document.getElementById("stAi");
  const btn = document.getElementById("btnAi");
  if(btn && btn.disabled) return;
  st.textContent = "正在请求模型（最长约 2 分钟）…";
  if(btn) btn.disabled = true;
  try{
    const r = await fetch("/api/ai_suggest", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify(Object.assign({job: JOB}, aiCfg()))});
    const d = await r.json();
    if(!d.ok){ st.textContent = "失败：" + (d.error || "?"); return; }
    const rec = d.recommendations || {};
    const set = (id, v) => { const el = document.getElementById(id); if(el && v !== null && v !== undefined && !isNaN(v)) el.value = v; };
    set("cs_power", rec.power_price); set("cs_feed", rec.feed_price);
    set("cs_co2_power", rec.co2_power); set("cs_co2_feed", rec.co2_feed);
    const z = rec.z || {};
    document.querySelectorAll("[data-compz]").forEach(el => {
      const k = el.getAttribute("data-compz");
      if(Object.prototype.hasOwnProperty.call(z, k) && z[k] !== null && !isNaN(z[k])) el.value = z[k];
    });
    let h = '<ul class="notes"><li>已按模型 ' + aiEsc(d.model || "") + ' 的推荐填入上表（可改）；开始按新参数重算报告…</li>';
    (d.notes || []).forEach(t => { h += '<li>' + aiEsc(t) + '</li>'; });
    h += '</ul>';
    const oa = document.getElementById("outAi"); if(oa) oa.innerHTML = h;
    st.textContent = "已填入，开始重算…";
    await submitBoundary();
  }catch(e){ st.textContent = "失败：" + e; }
  finally{ if(btn) btn.disabled = false; }
}
(function(){
  const b = document.getElementById("btnAi");
  if(b){ b.addEventListener("click", aiSuggest); }
  const m = document.getElementById("btnAiModels");
  if(m){ m.addEventListener("click", aiLoadModels); }
  const ms = document.getElementById("ai_model");
  if(ms){ ms.addEventListener("change", aiFillEfforts); }
  const sv = document.getElementById("btnAiSave");
  if(sv) sv.addEventListener("click", async () => {
    if(sv.disabled) return;
    const st = document.getElementById("stAiSave");
    if(st) st.textContent = "保存中…";
    sv.disabled = true;
    try{
      const cfg = Object.assign({}, aiCfg(), {models: AI_MODELS || []});
      const r = await fetch("/api/ai_defaults_save", {method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify(cfg)});
      const d = await r.json();
      if(d.ok){
        if(cfg.key){
          const k = document.getElementById("ai_key");
          if(k) k.placeholder = "已保存于本机（不回显）；留空 = 用本机默认，填写则覆盖";
        }
        if(st) st.textContent = "✓ 已保存为默认配置（新生成的报告与 AI 调用即用新值）";
      }else{
        if(st) st.textContent = "失败：" + (d.error || "?");
      }
    }catch(e){ if(st) st.textContent = "失败：" + e; }
    finally{ sv.disabled = false; }
  });
  // 页面加载时同步本机默认配置（旧报告页也能拿到最新的 URL / Key 是否已存 / 模型列表）
  (async function aiSyncDefaults(){
    try{
      const d = await (await fetch("/api/ai_defaults")).json();
      const u = document.getElementById("ai_url");
      if(u && d.url) u.value = d.url;
      const k = document.getElementById("ai_key");
      if(k) k.placeholder = d.has_key ? "已保存于本机（不回显）；留空 = 用本机默认，填写则覆盖" : "未保存；填 Key 后点「保存为默认配置」";
      if(d.models && d.models.length){
        AI_MODELS = d.models;
        const sel = document.getElementById("ai_model");
        if(sel){
          const prev = sel.value;
          sel.innerHTML = d.models.map(m => '<option value="' + aiEsc(m.id) + '">' + aiEsc((m.name || m.id) + "（" + m.id + "）") + '</option>').join("");
          if(d.model && d.models.some(m => m.id === d.model)) sel.value = d.model;
          else if(prev && d.models.some(m => m.id === prev)) sel.value = prev;
        }
      }
      aiFillEfforts();
      if(d.reasoning_effort){
        const ef = document.getElementById("ai_effort");
        if(ef && Array.prototype.some.call(ef.options, function(o){ return o.value === d.reasoning_effort; })) ef.value = d.reasoning_effort;
      }
    }catch(e){}
  })();
})();

/* ---------- 导出 Word（仅图表 / 含 AI 分析） ---------- */
function expBusy(on){
  ["btnXlsx", "btnDocxCharts", "btnDocxAi"].forEach(function(id){
    const b = document.getElementById(id); if(b) b.disabled = !!on;
  });
}
function stDocxSet(text, html){
  const st = document.getElementById("stDocx");
  if(!st) return;
  if(html !== undefined && html !== null) st.innerHTML = html; else st.textContent = text;
  st.title = st.textContent || "";
}
function expToast(msg){
  try{ if(window.UI && UI.toast) UI.toast(msg, 3200); }catch(e){}
}
async function exportDocx(withAi){
  const url = ((document.getElementById("ai_url") || {}).value || "").trim();
  stDocxSet(withAi ? "AI 正在写分析并生成 Word（约 20~90 秒）…" : "正在生成 Word（Sankey 截图 + 出图 + 排版）…");
  expToast(withAi ? "开始导出 Word（含 AI 分析）…" : "开始导出 Word（仅图表）…");
  expBusy(true);
  try{
    const r = await fetch("/api/export_docx", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify(Object.assign({job: JOB, with_ai: !!withAi}, aiCfg()))});
    const d = await r.json();
    if(!d.ok){ const m = "导出失败：" + (d.error || "?"); stDocxSet(m); expToast(m); return; }
    stDocxSet("", '✓ 已生成 <a href="' + aiEsc(d.file || "#") + '" target="_blank" rel="noopener">' + aiEsc(d.filename || "report.docx") + '</a>' +
      (withAi ? '（AI 模型 ' + aiEsc(d.ai_model || "—") + (d.ai_effort ? '，思考强度 ' + aiEsc(d.ai_effort) : '') + '）' : '（仅图表）'));
    expToast("Word 已生成：" + (d.filename || "report.docx"));
    const a = document.createElement("a");
    a.href = d.file + "?t=" + Date.now();
    a.download = d.filename || (withAi ? "report_ai.docx" : "report_charts.docx");
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }catch(e){ const m = "导出失败：" + e; stDocxSet(m); expToast(m); }
  finally{ expBusy(false); }
}
/* ---------- 导出原始表格（Excel：原始数据表.xlsx） ---------- */
async function exportTables(){
  stDocxSet("正在整理原始表格并生成 Excel…");
  expToast("开始导出 Excel（原始数据表）…");
  expBusy(true);
  try{
    const r = await fetch("/api/export_tables", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({job: JOB})});
    const d = await r.json();
    if(!d.ok){ const m = "导出失败：" + (d.error || "?"); stDocxSet(m); expToast(m); return; }
    stDocxSet("", '✓ 已生成 <a href="' + aiEsc(d.file || "#") + '" target="_blank" rel="noopener">' + aiEsc(d.filename || "原始数据表.xlsx") + '</a>');
    expToast("Excel 已生成：" + (d.filename || "原始数据表.xlsx"));
    const a = document.createElement("a");
    a.href = d.file + "?t=" + Date.now();
    a.download = d.filename || "原始数据表.xlsx";
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
  }catch(e){ const m = "导出失败：" + e; stDocxSet(m); expToast(m); }
  finally{ expBusy(false); }
}
(function(){
  const c0 = document.getElementById("btnXlsx");
  if(c0){ c0.addEventListener("click", function(){ exportTables(); }); }
  const c1 = document.getElementById("btnDocxCharts");
  if(c1){ c1.addEventListener("click", function(){ exportDocx(false); }); }
  const c2 = document.getElementById("btnDocxAi");
  if(c2){ c2.addEventListener("click", function(){ exportDocx(true); }); }
})();

document.getElementById("boundary").addEventListener("submit", (e) => { e.preventDefault(); submitBoundary(); });
document.getElementById("brestore").addEventListener("click", () => { fillBoundary(AUTO); submitBoundary(); });
(function(){
  const b2 = document.getElementById("bsubmit2");
  if(b2) b2.addEventListener("click", function(){ submitBoundary(); });
})();
</script>
""")


# --------------------------------------------------------------------------- #
def _fmt(v, dec: int = 1) -> str:
    try:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return "—"
        return f"{float(v):,.{dec}f}"
    except Exception:
        return "—"


def _table_html(df: pd.DataFrame) -> str:
    if df is None or df.empty:
        return '<p class="hint">（无数据）</p>'
    return df.to_html(index=False, border=0, classes="tbl", na_rep="—",
                      float_format=lambda x: f"{x:,.3f}", escape=True)


def _total_row(df_c: pd.DataFrame):
    if df_c is None or df_c.empty:
        return None, 0.0, 0.0, 0.0, 0.0, None
    mask = df_c["Component"].astype(str).str.strip().str.upper() == "TOT"
    if mask.any():
        row = df_c[mask].iloc[0]
        ef = row.get("E_F [kW]", 0.0); ep = row.get("E_P [kW]", 0.0)
        ed = row.get("E_D [kW]", 0.0); el = row.get("E_L [kW]", 0.0)
        eps = row.get("epsilon [%]", None)
    else:
        ef = float(df_c["E_F [kW]"].sum(skipna=True)); ep = float(df_c["E_P [kW]"].sum(skipna=True))
        ed = float(df_c["E_D [kW]"].sum(skipna=True)); el = float(df_c["E_L [kW]"].sum(skipna=True))
        eps = (ep / ef * 100.0) if ef else None
    return None, ef, ep, ed, el, eps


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


_ECON_KEEP_PREFIX = ("C_F", "C_P", "C_D", "C_D+Z", "Z [", "f [", "r [", "c_F", "c_P")


def _econ_table_df(path: Path, rename_env: bool = False):
    if not path.is_file():
        return None
    try:
        df = pd.read_csv(path)
    except Exception:
        return None
    keep = ["Component"] + [c for c in df.columns if c.startswith(_ECON_KEEP_PREFIX)]
    if len(keep) <= 1:
        return None
    df = df[keep].copy()
    if rename_env:
        df.columns = [c.replace("C_F", "B_F").replace("C_P", "B_P").replace("C_D", "B_D")
                       .replace("c_F", "b_F").replace("c_P", "b_P") for c in df.columns]
    return df


def build(*, job: Path, meta: dict, df_c, df_m, df_n, boundary, auto, ambient, notes, stats, econ=None) -> str:
    try:
        _EAD = json.loads((job / "energy_analysis.json").read_text(encoding="utf-8")) if (job / "energy_analysis.json").is_file() else {}
    except Exception:
        _EAD = {}
    _, ef, ep, ed, el, eps = _total_row(df_c)
    eps_txt = "—" if eps is None or (isinstance(eps, float) and math.isnan(eps)) else f"{float(eps):.1f}%"

    same_boundary = boundary == auto
    if same_boundary:
        b_callout = ('<div class="callout"><b>边界怎么定的</b>　自动识别：没有上游设备的物流（及外部输入的功/热）= 输入 E_F；'
                     '没有下游设备的物流 = 产品 E_P；余热、废水废气等 = 损失 E_L。要按课题口径（如净产品）调整，到页尾「边界设置」改完重算。</div>')
    else:
        b_callout = ('<div class="callout"><b>边界：已手动调整</b>　'
                     '当前 E_F / E_P / E_L 使用页尾「边界设置」中保存的定义，与自动识别结果不同。</div>')
    xb_callout = ""
    try:
        _xb = (_EAD.get("exergy_breakdown") or {}) if isinstance(_EAD, dict) else {}
        if _xb:
            _xf, _xp, _xl = _xb.get("E_F") or {}, _xb.get("E_P") or {}, _xb.get("E_L") or {}
            xb_callout = (
                "<div class='callout plain'><b>系统㶲流分类（按㶲的真实流向）</b>　"
                "E_F = 物料进料 " + f"{float(_xf.get('material_feeds_kW') or 0):,.1f}" +
                " + 热输入 " + f"{float(_xf.get('heat_input_kW') or 0):,.1f}" +
                " + 冷量㶲输入（制冷）" + f"{float(_xf.get('cold_exergy_input_kW') or 0):,.1f}" +
                " + 功/电 " + f"{float(_xf.get('work_input_kW') or 0):,.1f}" +
                " = <b>" + f"{float(_xf.get('total_kW') or 0):,.1f} kW</b>；"
                "E_P = 物料产品 " + f"{float(_xp.get('material_products_kW') or 0):,.1f}" +
                " + 输出功 " + f"{float(_xp.get('work_output_kW') or 0):,.1f}" +
                " = <b>" + f"{float(_xp.get('total_kW') or 0):,.1f} kW</b>；"
                "E_L = 热损失 " + f"{float(_xl.get('heat_rejection_kW') or 0):,.1f}" +
                " + 冷量㶲损失 " + f"{float(_xl.get('cold_exergy_loss_kW') or 0):,.1f}" +
                (" + 物料损失 " + f"{float(_xl.get('material_loss_kW') or 0):,.1f}" if float(_xl.get('material_loss_kW') or 0) > 1e-6 else "") +
                " = <b>" + f"{float(_xl.get('total_kW') or 0):,.1f} kW</b>。"
                "低于环境温度的热㶲为负（㶲流向与热流相反）：冷却热出 E&lt;0 记为冷量㶲输入，加热热入 E&lt;0 记为冷量㶲损失；"
                "轴功输出计为产品。</div>")
    except Exception:
        xb_callout = ""

    if (job / "waterfall.png").is_file():
        waterfall_block = '<img class="chart" src="waterfall.png" alt="㶲瀑布图">'
    else:
        waterfall_block = '<p class="hint">本次未能生成瀑布图（详见「模型信息与诊断」）。</p>'

    if (job / "sankey.html").is_file():
        sankey_block = '<iframe class="sankey" src="sankey.html" title="㶲流 Sankey 图" loading="lazy"></iframe>'
    else:
        sankey_block = '<p class="hint">本次未能生成 Sankey 图（详见「模型信息与诊断」）。</p>'

    if ambient.get("T_K"):
        t_k = float(ambient["T_K"]); t_c = t_k - 273.15
        ambient_text = f"{t_k:.2f} K（{t_c:.2f} °C）"
    else:
        ambient_text = "—"
    if ambient.get("P_Pa"):
        ambient_text += f" / {float(ambient['P_Pa'])/1e5:.4f} bar"

    notes = list(notes or [])
    relaxed = any("已放宽支持" in str(n) for n in notes)
    relaxed_callout = ""
    if relaxed:
        relaxed_callout = (
            '<div class="callout warn">'
            '<b>放宽口径</b>　流程里有尚未建模的单元，按「黑箱」处理：进口㶲 + 入热 = 出口㶲 + 出热 + 㶲损；'
            '化学㶲按元素化学㶲严格式 e_tot=(h−T0·s)+ΣN_e·b_e 计算（e_CH=e_tot−e_PH），零流量流股按 0 处理。近似可能带来闭合偏差（见文末诊断），'
            '适合排序筛查，正式引用前请复核。</div>'
        )
    thermo_block = ""
    try:
        _imgs = []
        for _fn, _cap in (("th.png", "温焓图（T–h）· 状态点与过程线"),
                          ("ts.png", "温熵图（T–s）· 状态点与过程线"),
                          ("ph.png", "压焓图（p–h）· 状态点与过程线"),
                          ("hs.png", "焓熵图（h–s，Mollier）· 状态点与过程线"),
                          ("tp.png", "温压图（T–p）· 状态点与过程线"),
                          ("pv.png", "压容图（p–v）· 状态点与过程线"),
                          ("tq.png", "公用工程温位–热负荷图（T–Q）"),
                          ("quality.png", "能质系数–温度图 φ–T（φ = 1 − T0/T）"),
                          ("utility_exergy.png", "公用工程热量 Q 与热㶲 E 对比（φ = E/Q）")):
            if (job / _fn).is_file():
                _imgs.append((str(_fn), _cap))
        if _imgs:
            _cells = "".join(
                "<figure><img src='" + _u + "' alt='" + html.escape(_cap) + "' loading='lazy'>"
                "<figcaption>" + html.escape(_cap) + "</figcaption></figure>" for _u, _cap in _imgs)
            thermo_block = (
                "<section class='card' id='sec-thermo'>"
                "<h2><span class='stepno'>5</span>热力学图 <span class='tag'>T–h / T–s / p–h / h–s / T–p / p–v / T–Q / φ–T / Q–E</span></h2>"
                "<p class='hint'>点击任意图可放大查看并左右切换；状态点红=汽相、紫=两相、蓝=液相，箭头=单进单出单元过程线。</p>"
                "<div class='figs'>" + _cells + "</div></section>")
    except Exception:
        thermo_block = ""
    energy_block = ""
    try:
        import json as _json_e
        _ep = job / "energy_summary.json"
        if _ep.is_file():
            _en = _json_e.loads(_ep.read_text(encoding="utf-8"))
            _terms = _en.get("terms") or []
            _rows = ""
            for _t in _terms:
                _d = str(_t.get("direction") or "")
                _d_txt = {"in": "热入", "out": "热出", "internal": "内部热回收"}.get(_d, _d)
                _rows += ("<tr><td>" + html.escape(str(_t.get("connection", ""))) +
                          "</td><td>" + html.escape(str(_t.get("block", ""))) +
                          "</td><td>" + _d_txt +
                          "</td><td>" + f"{float(_t.get('duty_kW') or 0):,.1f}" +
                          "</td><td>" + f"{float(_t.get('temperature_C') or 0):,.1f}" +
                          "</td><td>" + f"{float(_t.get('exergy_kW') or 0):,.2f}" +
                          "</td><td>" + html.escape(str(_t.get("utility") or "—")) + "</td></tr>")
            _wrows = ""
            for _w in (_en.get("works") or []):
                _wrows += ("<tr><td>" + html.escape(str(_w.get("connection", ""))) +
                           "</td><td>" + html.escape(str(_w.get("block", ""))) +
                           "</td><td>" + ("功入" if _w.get("direction") == "in" else "功出") +
                           "</td><td>" + f"{float(_w.get('power_kW') or 0):,.2f}" + "</td></tr>")
            _wtbl = ("<div class='tablewrap'><table class='tbl'><thead><tr><th>功/电连接</th><th>设备</th><th>方向</th>"
                     "<th>功率 [kW]</th></tr></thead><tbody>" + _wrows + "</tbody></table></div>") if _wrows else ""
            _mrows = ""
            for _m in (_en.get("mechanical_losses") or []):
                _mrows += ("<tr><td>" + html.escape(str(_m.get("block", ""))) +
                           "</td><td>" + html.escape(str(_m.get("type", ""))) +
                           "</td><td>" + f"{float(_m.get('deltaH_kW') or 0):,.2f}" +
                           "</td><td>" + f"{float(_m.get('shaft_kW') or 0):,.2f}" +
                           "</td><td>" + f"{float(_m.get('mech_loss_kW') or 0):,.2f}" + "</td></tr>")
            _mtbl = ("<div class='tablewrap'><table class='tbl'><thead><tr><th>部件</th><th>类型</th><th>物流焓差 ΔH [kW]</th>"
                     "<th>轴端/电功净输入 [kW]</th><th>机械/电机损失 [kW]</th></tr></thead><tbody>" + _mrows +
                     "</tbody></table></div>") if _mrows else ""
            _tbl = ("<div class='tablewrap'><table class='tbl'><thead><tr><th>连接</th><th>设备</th><th>方向</th><th>热负荷 [kW]</th>"
                    "<th>温度 [°C]</th><th>热㶲 [kW]</th><th>公用工程</th></tr></thead><tbody>" + _rows + "</tbody></table></div>") if _rows else ""
            _res_rel = _en.get("closure_residual_rel")
            energy_block = (
                "<div class='callout plain'>"
                "加热公用工程合计 <b>" + f"{float(_en.get('hot_utility_total_kW') or 0):,.1f} kW</b>" +
                "；冷却公用工程合计 <b>" + f"{float(_en.get('cold_utility_total_kW') or 0):,.1f} kW</b>" +
                "；净供热 Q_net " + f"{float(_en.get('net_heat_in_kW') or 0):,.1f} kW" +
                "；功/电输入 " + f"{float(_en.get('work_in_total_kW') or 0):,.1f} kW" +
                "、轴功输出 " + f"{float(_en.get('work_out_total_kW') or 0):,.1f} kW" +
                "、净功 W_net " + f"{float(_en.get('net_work_in_kW') or 0):,.1f} kW" +
                "、机械/电机损失 " + f"{float(_en.get('mechanical_loss_total_kW') or 0):,.1f} kW" +
                "；进出料焓变 ΔH " + f"{float(_en.get('stream_enthalpy_change_kW') or 0):,.1f} kW" +
                "；闭合残差（Q_net + W_net − 机械损失 − ΔH）" + f"{float(_en.get('closure_residual_kW') or 0):,.1f} kW"
                + (f"（{100 * float(_res_rel):.2f}%）" if _res_rel is not None else "") +
                "；系统熵产率 <b>" + f"{float(_en.get('entropy_generation_total_kW_K') or 0):,.2f} kW/K</b>"
                + "</div>" + _tbl + _wtbl + _mtbl
            )
    except Exception:
        energy_block = ""
    # ---- 能量指标 KPI / 物流状态 / 公用工程链 / 方法与自检（原能量分析页并入报告）----
    energy_kpis_block = ""
    state_block = ""
    utility_tool_block = ""
    method_block = ""
    try:
        _em = (_EAD.get("metrics") or {}) if isinstance(_EAD, dict) else {}
        if _em:
            def _kcard(cls, lbl, val, unit, sub):
                return ("<div class='kpi " + cls + "'><span class='lbl'>" + lbl + "</span><span class='val'>" + val +
                        "<small>" + unit + "</small></span><span class='sub'>" + sub + "</span></div>")
            _cards = [
                _kcard("accent", "热公用工程", _fmt(_em.get("hot_utility_kW")), "kW",
                       "单位产品 " + (_fmt(_em.get("hot_utility_kWh_per_t")) + " kWh/t" if _em.get("hot_utility_kWh_per_t") is not None else "—")),
                _kcard("", "冷公用工程", _fmt(_em.get("cold_utility_kW")), "kW",
                       "单位产品 " + (_fmt(_em.get("cold_utility_kWh_per_t")) + " kWh/t" if _em.get("cold_utility_kWh_per_t") is not None else "—")),
                _kcard("green", "最多可回收余热", _fmt(_em.get("pinch_heat_recovery_kW")), "kW",
                       "占热流总放热 " + (_fmt(_em.get("pinch_heat_recovery_ratio_pct")) + " %" if _em.get("pinch_heat_recovery_ratio_pct") is not None else "—") +
                       "（ΔTmin=" + _fmt(_em.get("pinch_dtmin_K"), 1) + " K）"),
                _kcard("", "单位产品热耗", _fmt(_em.get("hot_utility_kWh_per_t")), "kWh/t",
                       "产品产量 " + (_fmt(_em.get("product_mass_t_per_h"), 2) + " t/h" if _em.get("product_mass_t_per_h") is not None else "—")),
            ]
            energy_kpis_block = "<div class='kpis' style='margin:0 0 12px'>" + "".join(_cards) + "</div>"
        # 物流状态表
        try:
            _mrows = df_m.to_dict("records") if df_m is not None and not df_m.empty else []
            if _mrows:
                _cols = list(_mrows[0].keys())
                def _find(prefix):
                    for c in _cols:
                        if str(c).startswith(prefix):
                            return c
                    return None
                _cs = _find("s ["); _ch = _find("h ["); _cp = _find("p ["); _ct = _find("T ["); _cm = _find("m [")
                _trs = ""
                for _r in _mrows:
                    _trs += ("<tr><td>" + html.escape(str(_r.get("Connection", ""))) +
                             "</td><td>" + _fmt(_r.get(_cm), 4) + "</td><td>" + _fmt(_r.get(_ct), 2) +
                             "</td><td>" + _fmt(_r.get(_cp), 4) + "</td><td>" + _fmt(_r.get(_ch), 2) +
                             "</td><td>" + _fmt(_r.get(_cs), 2) + "</td></tr>")
                state_block = (
                    "<details class='toolbox'><summary>物流状态表（每个物流的温度、压力、焓、熵）</summary>"
                    "<div class='tablewrap' style='margin-top:8px'><table class='tbl'><thead><tr><th>物流</th><th>m [kg/s]</th>"
                    "<th>T [°C]</th><th>p [bar]</th><th>h [kJ/kg]</th><th>s [J/(kg·K)]</th></tr></thead><tbody>"
                    + _trs + "</tbody></table></div></details>")
        except Exception:
            state_block = ""
        # 公用工程链估算工具
        utility_tool_block = (
            "<details class='toolbox'><summary>公用工程链效率估算（可选工具：燃料 → 锅炉 → 蒸汽 → 用热）</summary>"
            "<p class='hint' style='margin-top:8px'>填工艺用热量 Q_proc、用热温度 T_proc、环境温度 T0、锅炉效率 η、燃料㶲/能量比 φ_fuel；其余可空（按 0 计）。算“从燃料到工艺用热”整条链的㶲效率。</p>"
            "<div class='grid'>"
            "<label>工艺用热量 Q_proc（kW）<input id='u_q' placeholder='必填，如 1200'></label>"
            "<label>用热温度 T_proc（°C）<input id='u_tp' placeholder='必填，如 150'></label>"
            "<label>环境温度 T0（°C）<input id='u_t0' placeholder='必填，如 25'></label>"
            "<label>锅炉热效率 η（%）<input id='u_eta' placeholder='必填，如 90'></label>"
            "<label>燃料㶲/能量比 φ_fuel<input id='u_phi' placeholder='必填，如 1.04'></label>"
            "<label>蒸汽管网热损（%）<input id='u_pipe' placeholder='可空=0'></label>"
            "<label>凝结水回热 Q_ret（kW）<input id='u_ret' placeholder='可空=0'></label>"
            "<label>凝结水温度 T_ret（°C）<input id='u_tret' placeholder='可空'></label>"
            "<label>泵/风机电耗（kW）<input id='u_elec' placeholder='可空=0'></label>"
            "</div><div class='btnrow'><button type='button' class='btn btn-primary btn-sm' id='btnUtility'>计算公用工程链</button>"
            "<button type='button' class='btn btn-plain btn-sm' id='btnAiUtility'>AI 填</button>"
            "<span class='status' id='stUtility'></span><span class='status' id='stAiUtility'></span></div>"
            "<div id='advAiBox_utility'></div><div id='outUtility'></div></details>"
        )
        # 方法与自检
        if isinstance(_EAD, dict) and _EAD:
            _me = _EAD.get("method") or {}
            _lblmap = {"pinch": "夹点怎么算", "streams": "流股从哪来", "composite": "曲线怎么读", "saving": "节约上限"}
            _mrows2 = "".join("<div><span>" + html.escape(_lblmap.get(k, k)) + "</span><b style='font-weight:500;max-width:78%;text-align:left'>" +
                              html.escape(str(v)) + "</b></div>" for k, v in _me.items())
            _es2 = _EAD.get("energy_summary") or {}
            _t0txt = ("参考温度 T0 = " + _fmt(_es2.get("T0_K"), 2) + " K；") if _es2.get("T0_K") is not None else ""
            method_block = (
                "<details class='toolbox' style='margin-bottom:14px'><summary>计算方法、口径与自检（数字是怎么来的）</summary>"
                "<div class='kv' style='margin-top:8px'>" + _mrows2 + "</div>"
                "<div class='dl'><a href='energy_analysis.json' download>energy_analysis.json</a>"
                "<a href='energy_summary.json' download>energy_summary.json</a>"
                "<a href='composite.png' target='_blank' rel='noopener'>composite.png</a>"
                "<a href='gcc.png' target='_blank' rel='noopener'>gcc.png</a>"
                "<a href='dtmin_sweep.png' target='_blank' rel='noopener'>dtmin_sweep.png</a></div>"
                "<p class='hint'>" + _t0txt + "能量汇总生成于 " + html.escape(str(_es2.get("generated") or "—")) +
                "；能量分析生成于 " + html.escape(str(_EAD.get("generated") or "—")) + "。</p></details>")
    except Exception:
        pass

    # ---- 夹点分析区块（energy_analysis.json + composite/gcc/dtmin_sweep 图）----
    pinch_block = ""
    try:
        _ap = job / "energy_analysis.json"
        if _ap.is_file():
            _ea = json.loads(_ap.read_text(encoding="utf-8"))
            _pin = _ea.get("pinch") or {}
            _met = _ea.get("metrics") or {}
            _pst = _ea.get("pinch_streams") or []
            _jobid = html.escape(job.name)
            if _pin:
                _pin_txt = "—"
                if _pin.get("pinch_shifted"):
                    _pin_txt = "；".join(
                        f"T* = {float(_t):.2f} °C（热侧 {float(_pin['pinch_hot'][i]):.2f} / 冷侧 {float(_pin['pinch_cold'][i]):.2f} °C）"
                        for i, _t in enumerate(_pin["pinch_shifted"]) if i < len(_pin.get("pinch_hot") or []) and i < len(_pin.get("pinch_cold") or []))
                _p_callout = (
                    "<div class='callout plain'>"
                    f"<b>夹点结果（ΔTmin = {float(_pin.get('dtmin') or 0):g} K）</b>　最多可回收余热 <b>R = {float(_pin.get('heat_recovery') or 0):,.2f} kW</b>"
                    + (f"（占热流总放热 {100 * float(_pin.get('heat_recovery_ratio')):.1f}%）" if _pin.get("heat_recovery_ratio") is not None else "")
                    + f"；最少需外供热 <b>QH_min = {float(_pin.get('QH_min') or 0):,.2f} kW</b>、最少需外排冷 <b>QC_min = {float(_pin.get('QC_min') or 0):,.2f} kW</b>。<br>"
                    f"热流股总放热 {float(_pin.get('hot_total') or 0):,.2f} kW、冷流股总吸热 {float(_pin.get('cold_total') or 0):,.2f} kW；"
                    f"夹点温位：{html.escape(_pin_txt)}。当前公用工程：热 {float(_met.get('hot_utility_kW') or 0):,.1f} kW / 冷 {float(_met.get('cold_utility_kW') or 0):,.1f} kW；"
                    f"理论上最多可省热 {float(_met.get('hot_utility_saving_kW') or 0):,.1f} kW、省冷 {float(_met.get('cold_utility_saving_kW') or 0):,.1f} kW（未计换热器投资）。</div>"
                )
                _figs = []
                for _fn, _cap in (("composite.png", "热/冷复合曲线（HCC / CCC）· 重叠段 = 最大热回收"),
                                  ("gcc.png", "总复合曲线（GCC）· 顶端 QH_min → 底端 QC_min"),
                                  ("dtmin_sweep.png", "ΔTmin 灵敏度（QH_min / QC_min / 热回收）")):
                    if (job / _fn).is_file():
                        _figs.append(
                            "<figure><img src='" + _fn + "' alt='" + html.escape(_cap) + "' loading='lazy'>"
                            "<figcaption>" + html.escape(_cap) + "</figcaption></figure>")
                _figs_html = ("<div class='figs'>" + "".join(_figs) + "</div>") if _figs else ""
                _pt_rows = ""
                for _r in _pin.get("problem_table") or []:
                    _is_p = abs(float(_r.get("cascade_out_kW") or 0)) < 1e-6 or abs(float(_r.get("cascade_in_kW") or 0)) < 1e-6
                    _bg = " class='pinch'" if _is_p else ""
                    _pt_rows += (
                        f"<tr{_bg}><td>{float(_r.get('t_top') or 0):.2f} → {float(_r.get('t_bot') or 0):.2f}</td>"
                        f"<td>{float(_r.get('hot_kW') or 0):,.2f}</td><td>{float(_r.get('cold_kW') or 0):,.2f}</td>"
                        f"<td>{float(_r.get('net_kW') or 0):,.2f}</td><td>{float(_r.get('cascade_in_kW') or 0):,.2f}</td>"
                        f"<td>{float(_r.get('cascade_out_kW') or 0):,.2f}</td></tr>")
                _pt_tbl = (
                    "<div class='tablewrap'><table class='tbl'><thead><tr><th>温度区间 T* [°C]</th><th>热流放热 [kW]</th>"
                    "<th>冷流吸热 [kW]</th><th>净热 [kW]</th><th>级联流入 [kW]</th><th>级联流出 [kW]</th></tr></thead><tbody>"
                    + _pt_rows + "</tbody></table></div>") if _pt_rows else ""
                _bnd_rows = ""
                for _b in _pin.get("boundaries") or []:
                    _bcls = " class='pinch'" if _b.get("pinch") else ""
                    _bnd_rows += (
                        f"<tr{_bcls}><td>{float(_b.get('T_shifted') or 0):.2f}</td><td>{float(_b.get('T_hot_side') or 0):.2f}</td>"
                        f"<td>{float(_b.get('T_cold_side') or 0):.2f}</td><td>{float(_b.get('hot_point_kW') or 0):,.2f}</td>"
                        f"<td>{float(_b.get('cold_point_kW') or 0):,.2f}</td><td>{float(_b.get('cascade_kW') or 0):,.2f}</td></tr>")
                _bnd_html = ("<details class='toolbox' style='margin-top:10px'><summary>查看每个温位边界的累计热量（含等温流股）</summary>"
                             "<div class='tablewrap' style='margin-top:8px'><table class='tbl'><thead><tr><th>移位温位 T* [°C]</th><th>热侧 [°C]</th>"
                             "<th>冷侧 [°C]</th><th>等温热流 [kW]</th><th>等温冷流 [kW]</th><th>级联热流 [kW]</th></tr></thead><tbody>"
                             + _bnd_rows + "</tbody></table></div></details>") if _bnd_rows else ""
                # ΔTmin 控件（快速胶囊 + 下拉）
                _dt_now = float(_pin.get("dtmin") or 10.0)
                _dt_quick = "".join(
                    f"<button type='button' data-dt='{v}' aria-pressed='{'true' if abs(v - _dt_now) < 1e-9 else 'false'}'>{v:g} K</button>"
                    for v in (5, 10, 15, 20, 30))
                _dt_opts = "".join(
                    f"<option value='{v}'{' selected' if abs(v - _dt_now) < 1e-9 else ''}>{v:g} K</option>"
                    for v in (2, 5, 7.5, 10, 12.5, 15, 20, 25, 30, 35, 40))
                _ctl = ("<div class='dtctl'><span class='lab' title='允许的最小传热温差：越小回收余热越多，但换热面积和投资越大'>最小传热温差 ΔTmin</span>"
                        "<div class='seg' id='rDtQuick' role='group' aria-label='常用 ΔTmin'>" + _dt_quick + "</div>"
                        "<select id='rSelDt' aria-label='选择 ΔTmin'>" + _dt_opts + "</select>"
                        "<span id='rStPinch' class='stPinch'>切换后自动重算并刷新整份报告（约 3–5 秒）</span></div>")
                _ps_rows = ""
                for _s in _pst:
                    _is_h = _s.get("kind") == "hot"
                    _ps_rows += (
                        f"<tr><td>{html.escape(str(_s.get('name', '')))}</td>"
                        f"<td class='l'>{html.escape(str(_s.get('block') or _s.get('unit') or ''))}</td>"
                        f"<td class='{'pink' if _is_h else 'blue'}'>{'热流' if _is_h else '冷流'}{'（等温）' if _s.get('iso') else ''}</td>"
                        f"<td>{float(_s.get('Ts') or 0):.2f}</td><td>{float(_s.get('Tt') or 0):.2f}</td>"
                        f"<td>{float(_s.get('Q_kW') or 0):,.2f}</td>"
                        f"<td>{('%.3f' % float(_s.get('CP_kW_K'))) if _s.get('CP_kW_K') else '—'}</td>"
                        f"<td class='l'>{'换热器物流' if _s.get('source') == 'exchanger' else '热负荷项'}</td>"
                        f"<td class='l'>{html.escape(str(_s.get('utility') or _s.get('mode') or ''))}</td></tr>")
                _ps_tbl = (
                    "<h2 style='margin-top:20px;font-size:17px'>用到的冷热流股 <span class='tag'>热流股=需冷却，冷流股=需加热</span></h2>"
                    "<div class='tablewrap'><table class='tbl'><thead><tr><th>名称</th><th class='l'>设备</th><th>类型</th><th>Ts [°C]</th>"
                    "<th>Tt [°C]</th><th>Q [kW]</th><th>CP [kW/K]</th><th class='l'>来源</th><th class='l'>公用工程 / 模式</th></tr></thead><tbody>"
                    + _ps_rows + "</tbody></table></div>") if _ps_rows else ""
                _dg = _ea.get("diagnosis") or {}
                _ditems = _dg.get("items") or []
                _diag_html = ""
                if _ditems:
                    _lv = {"ok": ("通过", "ok"), "info": ("说明", "info"),
                           "action": ("建议", "action"), "warn": ("告警", "warn")}
                    _lis = ""
                    for _it in _ditems:
                        _lbl, _cls = _lv.get(_it.get("level"), ("说明", "info"))
                        _lis += (
                            "<li class='diag-item'><span class='badge " + _cls + "'>" + _lbl + "</span>"
                            "<span><b>" + html.escape(str(_it.get("title") or "")) + "</b>　" +
                            html.escape(str(_it.get("detail") or "")) + "</span></li>")
                    _diag_html = (
                        "<h2 style='margin-top:20px;font-size:17px'>自动诊断与建议 <span class='tag'>按规则自动生成，不需要 AI</span></h2>"
                        "<ul style='margin:6px 0 0;padding-left:0'>" + _lis + "</ul>")
                _chk = _pin.get("checks") or {}
                _chk_txt = (
                    f"<p class='hint'>自检：全局能量平衡残差 {float(_chk.get('global_balance_residual_kW') or 0):.4f} kW；"
                    f"复合曲线间距残差 {float(_chk.get('composite_gap_residual_kW') or 0):.5f} kW；"
                    f"级联非负 {'✓' if _chk.get('cascade_nonnegative') else '✗'}；夹点数 {_chk.get('n_pinch_points', '—')}。"
                    f" 本节顶部可直接切换 ΔTmin 重算（会同步刷新整份报告）。</p>")
                pinch_block = (
                    "<section class='card' id='sec-pinch'>"
                    "<h2><span class='stepno'>2</span>夹点与余热回收 <span class='tag'>最多能回收多少余热、冷热流股怎么配</span></h2>"
                    + _ctl + _p_callout + _figs_html +
                    "<h2 style='margin-top:20px;font-size:17px'>问题表 <span class='tag'>每个温位区间的热量收支</span></h2>"
                    + _pt_tbl + _bnd_html + _ps_tbl + _diag_html + _chk_txt + "</section>")
    except Exception:
        pinch_block = ""
    extended = any("已扩展 ExerPy 未内置单元" in str(n) for n in notes)
    extended_callout = ""
    if extended:
        ext_note = next(str(n) for n in notes if "已扩展 ExerPy 未内置单元" in str(n))
        ext_body = ext_note.replace("已扩展 ExerPy 未内置单元（按单元类型建模）：", "")
        extended_callout = (
            '<div class="callout">'
            '<b>单元模型</b>　ExerPy 未内置的 Aspen 单元已按单元类型建模（不是黑箱）：'
            + html.escape(ext_body) +
            '塔内逐级㶲损见下方「塔逐级剖面与逐级㶲损」模块。</div>'
        )
    if notes:
        items = "".join(f"<li>{html.escape(str(n))}</li>" for n in notes[:60])
        more = f"<p class='hint'>…… 其余 {len(notes) - 60} 条见 exerpy.log</p>" if len(notes) > 60 else ""
        notes_block = f"<p class='hint' style='margin-top:12px'>诊断与告警（{len(notes)} 条）</p><ul class='notes'>{items}</ul>{more}"
    else:
        notes_block = "<p class='hint' style='margin-top:12px'>无告警。</p>"

    def _join(d, key, side):
        try:
            return ", ".join(d[key][side])
        except Exception:
            return ""

    # ---- 㶲经济学 / 㶲环境学区块 ----
    # 约定：需要用户自己填的数字（电价/物料价/Z/CO₂e 因子）一律留空，不编默认值；未填则跳过并提示。
    econ = econ or {}
    ex = econ.get("econ")
    ev = econ.get("env")
    prm = econ.get("params") or {}
    comps_list = econ.get("components") or []
    cur = html.escape(str(prm.get("currency") or "CNY"))

    def _blank_or(x):
        return "" if x is None else html.escape(str(x))

    def _txt(x):
        return "未填" if x is None else html.escape(str(x))

    econ_section = ""
    if ex and (job / "execo_components.csv").is_file():
        df_e = _econ_table_df(job / "execo_components.csv")
        if df_e is not None:
            bal_txt = "全部通过" if ex.get("balance_ok") else "存在未闭合项（结果仅供检查）"
            econ_section = (
                '<section class="card">\n'
                '  <h2><span class=\"stepno\">4</span>㶲经济学 SPECO <span class=\"tag\">成本分摊</span></h2>\n'
                f'  <p class="hint">已填参数：电力 {_txt(prm.get("power_price"))} {cur}/kWh；'
                f'物料/热输入 {_txt(prm.get("feed_price"))} {cur}/GJ；未填项按 0 计；'
                f'部件投资 Z 见页尾「经济与环境参数」；成本平衡校验：{bal_txt}。'
                f'重点看 C_D+Z（㶲损成本+设备费）高、f（设备费占比）低的部件。单位：C 类 {cur}/h，c 类 {cur}/GJ。</p>\n'
                f'  <div class="tablewrap">{_table_html(df_e)}</div>\n'
                '  <div class="dl"><a href="execo_components.csv" download>部件㶲经济表 CSV</a>'
                '<a href="execo_material_cost.csv" download>物流成本 CSV</a>'
                '<a href="execo_energy.csv" download>能流成本 CSV</a></div>\n'
                '</section>'
            )
    else:
        econ_section = (
            '<section class="card">\n'
            '  <h2><span class=\"stepno\">4</span>㶲经济学 SPECO <span class=\"tag\">待填参数</span></h2>\n'
            '  <p class="hint">未填写经济学参数，未计算。请到页尾「经济与环境参数」填入电力单价、物料/热输入单价、'
            '各部件投资 Z（成本/h），再点该卡片底部的「按此参数重新计算」。</p>\n'
            '</section>'
        )

    env_section = ""
    if ev and (job / "env_components.csv").is_file():
        df_v = _econ_table_df(job / "env_components.csv", rename_env=True)
        if df_v is not None:
            env_section = (
                '<section class="card">\n'
                '  <h2>㶲环境学（CO₂e 分摊） <span class="tag">kgCO₂e</span></h2>\n'
                f'  <p class="hint">与 SPECO 同构的线性分摊（已填因子）：电力 {_txt(ev.get("power_factor"))} kgCO₂e/kWh；'
                f'物料/热输入 {_txt(ev.get("feed_factor"))} kgCO₂e/GJ；未填项按 0 计。'
                'B_F / B_P 为燃料/产品侧环境负荷（kgCO₂e/h），B_D 为部件㶲损对应负荷；b 为比负荷（kgCO₂e/GJ）。'
                '未计设备制造隐含碳。</p>\n'
                f'  <div class="tablewrap">{_table_html(df_v)}</div>\n'
                '  <div class="dl"><a href="env_components.csv" download>部件㶲环境表 CSV</a>'
                '<a href="env_material_cost.csv" download>物流环境负荷 CSV</a></div>\n'
                '</section>'
            )
    else:
        env_section = (
            '<section class="card">\n'
            '  <h2>㶲环境学（CO₂e 分摊） <span class="tag">待填参数</span></h2>\n'
            '  <p class="hint">未填写 CO₂e 排放因子，未计算。请在页尾「经济与环境参数」填入电力 kgCO₂e/kWh 与'
            '物料/热 kgCO₂e/GJ 后重算。</p>\n'
            '</section>'
        )

    zmap = prm.get("z") or {}
    z_inputs = "".join(
        f'<label>{html.escape(str(n))}（{cur}/h）<input data-compz="{html.escape(str(n))}" '
        f'value="{_blank_or(zmap.get(n))}" placeholder="留空 = 0"></label>'
        for n in comps_list
    )
    v_pp = _blank_or(prm.get("power_price"))
    v_fp = _blank_or(prm.get("feed_price"))
    v_cp = _blank_or(prm.get("co2_power"))
    v_cf = _blank_or(prm.get("co2_feed"))
    # --- AI 默认值（本机配置文件 app/ai_defaults.json；删掉它 → 字段留空）---
    ai_def = {"url": "", "key": "", "model": "", "reasoning_effort": "high", "models": []}
    try:
        adp = Path(__file__).resolve().parent / "ai_defaults.json"
        if adp.is_file():
            _ad = json.loads(adp.read_text(encoding="utf-8"))
            if isinstance(_ad, dict):
                for k in ("url", "key", "model", "reasoning_effort"):
                    if isinstance(_ad.get(k), str):
                        ai_def[k] = _ad[k]
                if isinstance(_ad.get("models"), list):
                    ai_def["models"] = [m for m in _ad["models"] if isinstance(m, dict) and m.get("id")]
    except Exception:
        pass

    def _esc_a(s2):
        return html.escape(str(s2), quote=True)

    ai_models = ai_def["models"] or [
        {"id": "cn:deepseek-v4.1-flash", "name": "DeepSeek-V4.1-Flash", "reasoning": True,
         "default_effort": "high", "efforts": ["low", "high", "max", "off"]}]
    ai_sel_model = ai_def["model"] or ai_models[0]["id"]
    if not any(m["id"] == ai_sel_model for m in ai_models):
        ai_models.insert(0, {"id": ai_sel_model, "name": ai_sel_model, "reasoning": True,
                             "default_effort": None, "efforts": []})
    ai_model_opts = ""
    for m in ai_models:
        _mid = _esc_a(m["id"])
        _nm = html.escape(str(m.get("name") or m["id"]))
        _sel = " selected" if m["id"] == ai_sel_model else ""
        ai_model_opts += f'<option value="{_mid}"{_sel}>{_nm}（{_mid}）</option>'
    _cur_model = next((m for m in ai_models if m["id"] == ai_sel_model), {})
    ai_efforts = list(_cur_model.get("efforts") or []) or ["off", "low", "medium", "high"]
    ai_sel_effort = ai_def["reasoning_effort"] or "high"
    if ai_sel_effort not in ai_efforts:
        ai_efforts = ai_efforts + [ai_sel_effort]
    ai_effort_opts = ""
    for e in ai_efforts:
        _e = _esc_a(e)
        _sel = " selected" if e == ai_sel_effort else ""
        ai_effort_opts += f'<option value="{_e}"{_sel}>{html.escape(e)}</option>'
    ai_models_json = json.dumps(ai_models, ensure_ascii=False).replace("</", "<\\/")
    v_ai_url = _esc_a(ai_def["url"])
    v_ai_key = ""   # 明文 Key 不写进 report.html（报告文件可能被转发；后端会自动回退读本机 app/ai_defaults.json）
    _ai_key_ph = ("已保存于本机（不回显）；留空 = 用本机默认，填写则覆盖"
                  if (ai_def.get("key") or "").strip() else "未保存；填 Key 后点「保存为默认配置」")

    econ_form_block = (
        '<section class="card">\n'
        '  <details>\n'
        '    <summary>经济与环境参数（高级 · 留空项不计算；填完点本卡片底部的「按此参数重新计算」）</summary>\n'
        '    <p class="hint">这些量要你按自己的课题口径填，工具不替你编默认值：'
        '电力单价 / 物料·热输入单价 / 各部件 Z 驱动㶲经济学；CO₂e 因子驱动㶲环境学。'
        '整项全空 → 跳过该分析；部分填了 → 未填的按 0 参与。</p>\n'
        '    <div class="btnrow" style="margin:2px 0 10px">\n'
        '      <button type="button" class="btn btn-secondary btn-sm" id="btnAi">AI 填经济与环境参数</button>\n'
        '      <span class="status" id="stAi"></span>\n'
        '    </div>\n'
        '    <div id="outAi"></div>\n'
        '    <div class="bgrid">\n'
        f'      <label>电力单价（{cur}/kWh）<input id="cs_power" value="{v_pp}" placeholder="待填，如 0.65"></label>\n'
        f'      <label>物料/热输入单价（{cur}/GJ）<input id="cs_feed" value="{v_fp}" placeholder="待填"></label>\n'
        f'      <label>电力排放因子（kgCO₂e/kWh）<input id="cs_co2_power" value="{v_cp}" placeholder="待填，如 0.5366"></label>\n'
        f'      <label>物料/热排放因子（kgCO₂e/GJ）<input id="cs_co2_feed" value="{v_cf}" placeholder="待填"></label>\n'
        '      <div class="grp">部件投资 Z（留空 = 0）</div>\n'
        f'      {z_inputs}\n'
        '    </div>\n'
        '    <div class="btnrow">\n'
        '      <button type="button" class="btn btn-primary" id="bsubmit2">按此参数重新计算</button>\n'
        '      <span class="status" id="bstate2"></span>\n'
        '    </div>\n'
        '  </details>\n'
        '</section>'
    )

    ai_card_block = (
        '<section class="card" id="aiCard">\n'
        '  <h2>AI 设置 <span class="tag">API URL / Key / 模型 / 思考强度</span></h2>\n'
        '  <p class="hint">已从本机默认配置（<code>app/ai_defaults.json</code>）预填；改完点「保存为默认配置」对所有任务生效。'
        '下方各处「AI 填」按钮与「导出 Word（含 AI 分析）」都使用这里的设置；某项留空时回退默认配置。</p>\n'
        '  <div class="bgrid">\n'
        f'      <label>API URL<input id="ai_url" value="{v_ai_url}" placeholder="https://api.deepseek.com/v1"></label>\n'
        f'      <label>API Key<input id="ai_key" type="password" value="{v_ai_key}" placeholder="{_ai_key_ph}"></label>\n'
        f'      <label>模型<select id="ai_model">{ai_model_opts}</select></label>\n'
        f'      <label>思考强度<select id="ai_effort">{ai_effort_opts}</select></label>\n'
        '  </div>\n'
        '  <div class="btnrow" style="margin-top:8px">\n'
        '    <button type="button" class="btn btn-secondary btn-sm" id="btnAiModels">拉取模型列表</button>\n'
        '    <button type="button" class="btn btn-primary btn-sm" id="btnAiSave">保存为默认配置</button>\n'
        '    <span class="status" id="stAiModels"></span><span class="status" id="stAiSave"></span>\n'
        '  </div>\n'
        '</section>'
    )

    # 最近一次 AI 推荐依据（显示在诊断区）
    ai_block = ""
    try:
        aip = job / "ai_suggestion.json"
        if aip.is_file():
            ai = json.loads(aip.read_text(encoding="utf-8"))
            rec = ai.get("recommendations") or {}
            ai_notes = list(ai.get("notes") or [])
            basis = ai.get("basis") or {}
            head = (f"最近一次 AI 推荐（模型 {ai.get('model', '?')}，{ai.get('generated', '')}）："
                    f"power_price={rec.get('power_price')}, feed_price={rec.get('feed_price')}, "
                    f"co2_power={rec.get('co2_power')}, co2_feed={rec.get('co2_feed')}")
            items_ai = [f"<li>{html.escape(head)}</li>"]
            for k, v in list(basis.items())[:10]:
                items_ai.append(f"<li>{html.escape(str(k))}：{html.escape(str(v))}</li>")
            for t in ai_notes[:10]:
                items_ai.append(f"<li>提示：{html.escape(str(t))}</li>")
            ai_block = ("<p class='hint' style='margin-top:12px'>AI 推荐依据</p>"
                        "<ul class='notes'>" + "".join(items_ai) + "</ul>")
    except Exception:
        ai_block = ""

    # ---- 目的㶲效率（收益㶲 / 代价㶲，与 Excel / Word 表一致）----
    purpose_block = ""
    try:
        _pe = []
        _eap = job / "energy_analysis.json"
        if _eap.is_file():
            _ea = json.loads(_eap.read_text(encoding="utf-8"))
            _pe = _ea.get("purpose_efficiency") or []
        if _pe:
            _prows = ""
            for p in _pe:
                if not isinstance(p, dict):
                    continue
                _eta = p.get("eta_pct")
                try:
                    _ef = float(_eta) if _eta is not None else None
                    _eta_txt = f"{_ef:.1f}" if (_ef is not None and math.isfinite(_ef)) else "—"
                except Exception:
                    _eta_txt = "—"
                _nr = bool(p.get("no_range"))
                _lo, _hi = p.get("ref_low_pct"), p.get("ref_high_pct")
                if _nr:
                    _rng = "—（耗散/低温/可逆）"
                elif _lo is not None and _hi is not None:
                    _rng = f"{float(_lo):.0f}–{float(_hi):.0f}%"
                else:
                    _rng = "—"
                _ir = p.get("in_range")
                _eta_cell = f"<b>{_eta_txt}%</b>" if _eta_txt != "—" else "—"
                if _nr or _ir is None:
                    _ir_cell = "—"
                elif _ir is True:
                    _ir_cell = "<span class='badge ok'>是</span>"
                else:
                    _ir_cell = "<span class='badge action'>否</span>"
                _prows += (
                    "<tr><td>" + html.escape(str(p.get("component", ""))) + "</td>"
                    "<td>" + html.escape(str(p.get("type", ""))) + "</td>"
                    "<td>" + _eta_cell + "</td>"
                    "<td>" + _fmt(p.get("benefit_kW"), 1) + "</td>"
                    "<td>" + _fmt(p.get("cost_kW"), 1) + "</td>"
                    "<td style='text-align:left;font-size:12.5px'>" + html.escape(str(p.get("basis") or "")) + "</td>"
                    "<td>" + html.escape(_rng) + "</td>"
                    "<td>" + _ir_cell + "</td></tr>"
                )
            purpose_block = (
                "<section class='card' id='sec-purpose'>"
                "<h2>目的㶲效率 <span class='tag'>收益㶲 / 代价㶲，与文献参考区间对照</span></h2>"
                "<p class='hint'>顶部 KPI 的 ε = E_P / E_F 是总㶲效率（保留率），含过路物料化学㶲，分离流程天然接近 100%，"
                "不反映单个部件把多少代价㶲变成目的㶲。本表按部件类型定义收益㶲 / 代价㶲："
                "压缩机/泵/透平 = ΔE物流 / 轴功；精馏塔 = 分离㶲 / 再沸热㶲（含低温冷量㶲）；换热器 = 冷侧㶲升 / 热侧㶲降。"
                "冷却水排热等耗散部件、低温制冷/复温及可逆建模的换热器不套区间（标 —）；参考区间为文献常见工程范围，仅作量级对照。</p>"
                "<div class='tablewrap'><table class='tbl'><thead><tr><th>部件</th><th>类型</th><th>目的㶲效率 [%]</th>"
                "<th>收益㶲 [kW]</th><th>代价㶲 [kW]</th><th>计算口径</th><th>参考区间</th><th>在区间内</th></tr></thead><tbody>"
                + _prows + "</tbody></table></div></section>"
            )
    except Exception:
        purpose_block = ""

    # ---- 先进㶲 / 塔逐级剖面（原高级分析页并入报告）----
    advanced_exergy_block = ""
    try:
        _adv_rows = ""
        for _, _r in df_c.iterrows():
            _cn = str(_r.get("Component", "")).strip()
            if not _cn or _cn.upper() == "TOT":
                continue
            _edv = _r.get("E_D [kW]")
            try:
                _ed_txt = f"{float(_edv):,.2f}"
            except Exception:
                _ed_txt = "—"
            _cn_e = html.escape(_cn, quote=True)
            _adv_rows += (
                f"<tr><td>{html.escape(_cn)}</td><td>{_ed_txt}</td>"
                f"<td><input class='num' data-un='{_cn_e}' placeholder='留空=不算'></td>"
                f"<td><input class='num' data-en='{_cn_e}' placeholder='留空=不算'></td></tr>")
        _adv_tbl = ("<div class='tablewrap'><table class='tbl' id='exergyTable'><thead><tr><th>部件</th><th>E_D [kW]</th>"
                    "<th>E_D^UN 不可避免㶲损 [kW]</th><th>E_D^EN 内生㶲损 [kW]</th></tr></thead><tbody id='exergyBody'>"
                    + _adv_rows + "</tbody></table></div>") if _adv_rows else "<p class='hint'>没有部件数据。</p>"
        advanced_exergy_block = (
            "<section class='card' id='sec-advanced'>"
            "<h2><span class='stepno'>3</span>先进㶲：可避免 / 不可避免 · 内生 / 外生 <span class='tag'>在部件㶲损基础上再拆一层</span></h2>"
            "<p class='hint'>把每个部件的㶲损 E_D 拆成：<b>不可避免 E_D^UN</b>（理想化后仍存在）与 <b>内生 E_D^EN</b>（由本部件效率造成、改进本部件可消除）。"
            "E_D 自动带出；E_D^UN / E_D^EN 可手填（kW），也可点「自动理想化重算」让工具改 Aspen 参数重算，或点「AI 推荐」取建议值；留空部件不参与对应拆分。</p>"
            + _adv_tbl +
            "<div class='btnrow'>"
            "<button type='button' class='btn btn-primary' id='btnExergy'>计算先进㶲分解</button>"
            "<button type='button' class='btn btn-secondary' id='btnAuto'>自动理想化重算（约 1 分钟）</button>"
            "<button type='button' class='btn btn-plain' id='btnAiExergy'>AI 推荐 E_D^UN / E_D^EN 并填入</button>"
            "</div><div class='hint'><span id='stExergy'></span> <span id='stAuto'></span> <span id='stAiExergy'></span></div>"
            "<div id='advAiBox_exergy'></div><div id='outExergy'></div><div id='outAuto'></div></section>"
        )
    except Exception:
        advanced_exergy_block = ""

    stages_block = (
        "<section class='card' id='sec-stages'>"
        "<h2><span class='stepno'>3</span>塔逐级剖面与逐级㶲损（RadFrac） <span class='tag'>看塔内哪一级损失最大</span></h2>"
        "<p class='hint'>点「读取本任务塔的逐级剖面」：自动用本任务的 .bkp 让 Aspen 读每级温度、压力、流量、焓与组成，并算每级㶲损 E_D,i = T0·S_gen,i"
        "（T0 = 298.15 K，含进料熵与反应熵产），约 20–60 秒；没有 RadFrac 的任务会提示。</p>"
        "<div class='btnrow'><button type='button' class='btn btn-primary' id='btnRadJob'>读取本任务塔的逐级剖面</button>"
        "<span class='status' id='stRad'></span></div><div id='outRad'></div>"
        "<details class='toolbox' style='margin-top:14px'><summary>备用：手填逐级 E_in / E_out 计算</summary>"
        "<p class='hint' style='margin-top:8px'>每行：级号, 进入㶲 E_in [kW], 离开㶲 E_out [kW]（首行可为表头）；E_D = E_in − E_out。</p>"
        "<textarea id='stageCsv' placeholder='stage,E_in_kW,E_out_kW&#10;1,120.5,95.2'></textarea>"
        "<div class='btnrow'><button type='button' class='btn btn-secondary' id='btnStages'>计算逐级㶲损</button>"
        "<span class='status' id='stStages'></span></div><div id='outStages'></div></details></section>"
    )

    auto_json = json.dumps(auto, ensure_ascii=False).replace("</", "<\\/")

    html_out = (
        '<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>有效能（㶲）分析报告 · {html.escape(meta.get("filename", ""))}</title>\n'
        f'<style>{_shared_css()}{_CSS}</style>\n</head>\n<body>\n'
    ) + _BODY.substitute(
        filename=html.escape(meta.get("filename", "")),
        generated=time.strftime("%Y-%m-%d %H:%M:%S"),
        exerpy_version=html.escape(str(stats.get("exerpy_version", "?"))),
        file_size=_human_size(meta.get("size_bytes", 0)),
        uploaded=html.escape(str(meta.get("uploaded", "—"))),
        eps=eps_txt, ef=_fmt(ef), ep=_fmt(ep), ed=_fmt(ed), el=_fmt(el, 2),
        boundary_callout=b_callout,
        exergy_breakdown_callout=xb_callout,
        relaxed_callout=relaxed_callout,
        extended_callout=extended_callout,
        energy_block=energy_block,
        energy_kpis_block=energy_kpis_block,
        state_block=state_block,
        utility_tool_block=utility_tool_block,
        method_block=method_block,
        purpose_block=purpose_block,
        advanced_exergy_block=advanced_exergy_block,
        stages_block=stages_block,
        pinch_block=pinch_block,
        thermo_block=thermo_block,
        ai_card_block=ai_card_block,
        waterfall_block=waterfall_block,
        sankey_block=sankey_block,
        table_components=_table_html(df_c),
        table_material=_table_html(df_m),
        table_energy=_table_html(df_n),
        econ_section=econ_section,
        env_section=env_section,
        econ_form_block=econ_form_block,
        ef_in=html.escape(_join(boundary, "E_F", "inputs")),
        ef_out=html.escape(_join(boundary, "E_F", "outputs")),
        ep_in=html.escape(_join(boundary, "E_P", "inputs")),
        ep_out=html.escape(_join(boundary, "E_P", "outputs")),
        el_in=html.escape(_join(boundary, "E_L", "inputs")),
        el_out=html.escape(_join(boundary, "E_L", "outputs")),
        n_components=stats.get("n_components", "—"),
        n_connections=stats.get("n_connections", "—"),
        n_material=stats.get("n_material", "—"),
        ambient_text=html.escape(ambient_text),
        notes_block=notes_block,
        ai_block=ai_block,
        ai_models_json=ai_models_json,
        job=html.escape(job.name),
        auto_json=auto_json,
        ui_js=_shared_js(),
    ) + "<script>" + _ADV_JS + "</script>\n</body>\n</html>\n"
    return html_out
