/* Shared UI interactions: toast, image lightbox, section nav, back-to-top, copy. */
(function () {
  var reduceMotion = function () {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  };

  /* ---------- toast ---------- */
  var toastTimer = null;
  function toast(msg, ms) {
    var el = document.getElementById("uiToast");
    if (!el) {
      el = document.createElement("div");
      el.id = "uiToast";
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove("show"); }, ms || 2200);
  }

  /* ---------- lightbox ---------- */
  var lb = null, lbList = [], lbIdx = 0;
  function captionOf(img) {
    var fig = img.closest("figure");
    if (fig) {
      var cap = fig.querySelector("figcaption");
      if (cap && cap.textContent.trim()) return cap.textContent.trim();
    }
    return img.getAttribute("alt") || "";
  }
  function ensureLb() {
    if (lb) return lb;
    lb = document.createElement("div");
    lb.className = "ui-lb";
    lb.setAttribute("role", "dialog");
    lb.setAttribute("aria-modal", "true");
    lb.setAttribute("aria-label", "图表放大查看");
    lb.innerHTML =
      '<div class="ui-lb-count"></div>' +
      '<button class="ui-lb-btn ui-lb-close" type="button" aria-label="关闭">✕</button>' +
      '<button class="ui-lb-btn ui-lb-prev" type="button" aria-label="上一张">‹</button>' +
      '<button class="ui-lb-btn ui-lb-next" type="button" aria-label="下一张">›</button>' +
      '<div class="ui-lb-stage"><img alt=""><div class="ui-lb-cap"></div></div>';
    document.body.appendChild(lb);
    lb.addEventListener("click", function (e) { if (e.target === lb) closeLb(); });
    lb.querySelector(".ui-lb-close").addEventListener("click", closeLb);
    lb.querySelector(".ui-lb-prev").addEventListener("click", function (e) { e.stopPropagation(); showLb(lbIdx - 1); });
    lb.querySelector(".ui-lb-next").addEventListener("click", function (e) { e.stopPropagation(); showLb(lbIdx + 1); });
    document.addEventListener("keydown", function (e) {
      if (!lb.classList.contains("show")) return;
      if (e.key === "Escape") closeLb();
      else if (e.key === "ArrowLeft") showLb(lbIdx - 1);
      else if (e.key === "ArrowRight") showLb(lbIdx + 1);
    });
    return lb;
  }
  function showLb(i) {
    if (!lbList.length) return;
    lbIdx = ((i % lbList.length) + lbList.length) % lbList.length;
    var img = lbList[lbIdx];
    var el = ensureLb();
    var im = el.querySelector("img");
    im.src = img.currentSrc || img.src;
    im.alt = img.alt || "";
    el.querySelector(".ui-lb-cap").textContent = captionOf(img);
    el.querySelector(".ui-lb-count").textContent = lbList.length > 1 ? (lbIdx + 1) + " / " + lbList.length : "";
    var multi = lbList.length > 1;
    el.querySelector(".ui-lb-prev").style.display = multi ? "" : "none";
    el.querySelector(".ui-lb-next").style.display = multi ? "" : "none";
    el.classList.add("show");
    document.body.style.overflow = "hidden";
  }
  function closeLb() {
    if (!lb) return;
    lb.classList.remove("show");
    document.body.style.overflow = "";
  }
  function bindZoom(root) {
    (root || document).querySelectorAll("img.zoomable:not([data-zoombound]), .figs img:not([data-zoombound]), figure img:not([data-zoombound]), img.chart:not([data-zoombound])").forEach(function (img) {
      if (img.closest(".ui-lb")) return;
      img.setAttribute("data-zoombound", "1");
      img.setAttribute("tabindex", "0");
      img.setAttribute("role", "button");
      img.setAttribute("aria-label", "点击放大查看：" + (img.alt || ""));
      img.addEventListener("click", function (e) {
        e.stopPropagation();
        var scope = img.closest(".figs") || img.closest("section, .card") || document;
        lbList = Array.prototype.slice.call(scope.querySelectorAll("img")).filter(function (x) {
          return !x.closest(".ui-lb") && x.offsetParent !== null && (x.currentSrc || x.src);
        });
        lbIdx = Math.max(0, lbList.indexOf(img));
        showLb(lbIdx);
      });
      img.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); img.click(); }
      });
    });
  }

  /* ---------- section nav (scroll-spy) ---------- */
  var navObs = null;
  function initSecNav(nav) {
    if (!nav) return;
    var links = Array.prototype.slice.call(nav.querySelectorAll('a[href^="#"]'));
    var map = new Map();
    links.forEach(function (a) {
      var id = a.getAttribute("href").slice(1);
      var sec = document.getElementById(id);
      if (sec) map.set(sec, a);
      a.addEventListener("click", function (e) {
        var target = document.getElementById(id);
        if (!target) return;
        e.preventDefault();
        var head = document.querySelector(".ui-head");
        var headH = head ? head.offsetHeight : (((document.querySelector(".ui-top") || {}).offsetHeight || 0) + (nav.offsetHeight || 0));
        var y = target.getBoundingClientRect().top + window.scrollY - headH - 12;
        window.scrollTo({ top: Math.max(0, y), behavior: reduceMotion() ? "auto" : "smooth" });
        try { history.replaceState(null, "", "#" + id); } catch (err) {}
        setActive(id);
      });
    });
    function setActive(id) {
      links.forEach(function (a) { a.classList.toggle("active", a.getAttribute("href") === "#" + id); });
      var act = nav.querySelector("a.active");
      if (act && act.scrollIntoView) {
        try { act.scrollIntoView({ behavior: reduceMotion() ? "auto" : "smooth", inline: "center", block: "nearest" }); } catch (err) {}
      }
    }
    if (navObs) navObs.disconnect();
    if ("IntersectionObserver" in window) {
      navObs = new IntersectionObserver(function (entries) {
        var vis = entries.filter(function (e) { return e.isIntersecting; });
        if (!vis.length) return;
        vis.sort(function (a, b) { return b.intersectionRatio - a.intersectionRatio; });
        var id = vis[0].target.id;
        links.forEach(function (a) { a.classList.toggle("active", a.getAttribute("href") === "#" + id); });
      }, { rootMargin: "-170px 0px -55% 0px", threshold: [0, 0.15, 0.4] });
      map.forEach(function (a, sec) { navObs.observe(sec); });
    }
    var hash = location.hash ? location.hash.slice(1) : null;
    setActive(hash && document.getElementById(hash) ? hash : (links[0] ? links[0].getAttribute("href").slice(1) : ""));
    syncHeights();
  }

  /* ---------- back to top ---------- */
  function initTopBtn() {
    if (document.querySelector(".toplink")) return;
    var b = document.createElement("button");
    b.className = "toplink";
    b.type = "button";
    b.setAttribute("aria-label", "回到顶部");
    b.textContent = "↑";
    b.addEventListener("click", function () {
      window.scrollTo({ top: 0, behavior: reduceMotion() ? "auto" : "smooth" });
    });
    document.body.appendChild(b);
    var ticking = false;
    window.addEventListener("scroll", function () {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(function () {
        b.classList.toggle("show", window.scrollY > 640);
        ticking = false;
      });
    }, { passive: true });
  }

  async function copy(text, okMsg) {
    try {
      await navigator.clipboard.writeText(text);
      toast(okMsg || "已复制");
    } catch (e) {
      toast("复制失败，请手动选择复制");
    }
  }

  function syncHeights() {
    try {
      var head = document.querySelector(".ui-head");
      var top = document.querySelector(".ui-top");
      var nav = document.querySelector(".secnav");
      var h = 0;
      if (head) h = head.offsetHeight;
      else h = ((top && top.offsetHeight) || 0) + ((nav && nav.offsetParent !== null) ? nav.offsetHeight : 0);
      if (h) document.documentElement.style.setProperty("--headH", h + "px");
    } catch (e) {}
  }
  window.addEventListener("resize", function () {
    clearTimeout(syncHeights._t);
    syncHeights._t = setTimeout(syncHeights, 120);
  });

  function initHelp() {
    if (document.querySelector(".ui-help-btn")) return;
    var btn = document.createElement("button");
    btn.className = "ui-help-btn";
    btn.type = "button";
    btn.textContent = "?";
    btn.setAttribute("aria-label", "名词解释与使用帮助");
    btn.title = "怎么看这份分析（名词解释）";
    var mask = document.createElement("div");
    mask.className = "ui-help-mask";
    mask.innerHTML =
      '<div class="ui-help" role="dialog" aria-modal="true" aria-label="使用帮助与名词解释">' +
      '<button class="ui-help-x" type="button" aria-label="关闭">✕</button>' +
      '<h3>怎么看这份分析（按报告页 ①→⑥ 的顺序）</h3>' +
      '<ol>' +
      '<li><b>① 能量收支</b>：先核对边界与闭合——净供热 Q_net + 净功 W_net 是否等于进出料焓差 ΔH；再看用了多少热、多少冷（kW 与 kWh/t）与公用工程分项。</li>' +
      '<li><b>② 夹点与余热</b>：在选定 ΔTmin 下，最多可回收多少余热（R）、最少还要外供多少热（QH_min）、最少外排多少冷（QC_min），以及冷热流股怎么配；顶部可切换 ΔTmin 自动重算。</li>' +
      '<li><b>③ 㶲损失与㶲流</b>：㶲效率 ε、各部件㶲损 E_D 排序、改进潜力 IP、瀑布图与 Grassmann 㶲流图，找“损失在哪”；可再用先进㶲拆可避免/内生，塔逐级剖面看塔内哪级损失大。</li>' +
      '<li><b>④ 经济与环境</b>：㶲成本分摊（SPECO）与 CO₂e 分摊（参数可自填或「AI 填」）；这里是 AI 设置（URL/Key/模型/思考强度）所在。</li>' +
      '<li><b>⑤ 图表</b>：T–h / T–s / p–h / h–s / T–p / p–v 等热力学图与夹点图，点击放大；右上角导出 Word、Excel（含全部原始数据表）。</li>' +
      '<li><b>⑥ 边界与诊断</b>：改边界/经济参数后重算；自动诊断（通过/说明/建议/告警）与模型自检，按建议改模型后重新拖入对比。</li>' +
      '</ol>' +
      '<h4>常用名词（白话）</h4>' +
      '<ul>' +
      '<li><b>㶲（有效能）</b>：能量中“能干活”的那部分；温度越高、压力越大，㶲越多。</li>' +
      '<li><b>E_F / E_P / E_D / E_L</b>：输入㶲 / 产品㶲 / 内部不可逆损失（㶲损） / 随余热、废水、废气排掉的损失。</li>' +
      '<li><b>ε 㶲效率</b> = E_P / E_F；<b>y</b> = 部件㶲损占系统输入㶲比例；<b>y*</b> = 部件㶲损占全部㶲损比例。</li>' +
      '<li><b>夹点</b>：换热最“紧”的温位——此处冷热两端的温差刚好等于 ΔTmin。</li>' +
      '<li><b>ΔTmin</b>：允许的最小传热温差。越小回收余热越多，但换热面积和投资越大。</li>' +
      '<li><b>QH_min / QC_min / R</b>：最少外供热 / 最少外排冷 / 最多可回收余热（kW）。</li>' +
      '<li><b>φ 能质系数</b> = 热㶲 / 热量 = 1 − T0/T：同样 1 kW 热量，温位越高 φ 越大、越“值钱”。</li>' +
      '<li><b>IP 㶲改进潜力</b> = E_D × (1 − ε)：按当前效率估算，理论上还能少损失多少㶲（粗略上界）。</li>' +
      '</ul>' +
      '<h4>操作与口径</h4>' +
      '<ul>' +
      '<li>报告页夹点章节切换 ΔTmin：整份报告与导出的 Word / Excel 自动同步刷新（约 3–5 秒）。</li>' +
      '<li>结果来自本机 Aspen 运行 + ExerPy 解析；化学㶲来自标准数据表或估算，来源写在「自动诊断」里；负㶲损会作为告警提示。</li>' +
      '</ul></div>';
    document.body.appendChild(btn);
    document.body.appendChild(mask);
    function close() { mask.classList.remove("show"); document.body.style.overflow = ""; }
    function open() { mask.classList.add("show"); document.body.style.overflow = "hidden"; var x = mask.querySelector(".ui-help-x"); if (x) x.focus(); }
    btn.addEventListener("click", open);
    mask.addEventListener("click", function (e) { if (e.target === mask) close(); });
    mask.querySelector(".ui-help-x").addEventListener("click", close);
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && mask.classList.contains("show")) close(); });
  }

  function initStopAspen() {
    document.addEventListener("click", async function (e) {
      var t = e.target && e.target.closest ? e.target.closest("[data-stop-aspen]") : null;
      if (!t) return;
      e.preventDefault();
      if (t.disabled) return;
      t.disabled = true;
      var old = t.textContent;
      t.textContent = "正在停止…";
      try {
        var r = await fetch("/api/stop_aspen", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}"
        });
        var d = await r.json();
        if (d && d.ok) {
          var n = (d.killed || []).length;
          var left = (d.still_running || []).length;
          if (n > 0 && left > 0) toast("已停止 " + n + " 个 Aspen 进程；仍有 " + left + " 个无法结束（可能需以管理员身份运行）");
          else if (n > 0) toast("已停止 " + n + " 个 Aspen 进程");
          else if (left > 0) toast("有 " + left + " 个 Aspen 进程无法结束（可能需以管理员身份运行）");
          else toast("当前没有 Aspen 进程在运行");
        } else {
          toast("停止失败：" + ((d && d.error) || "未知错误"));
        }
      } catch (err) {
        toast("停止失败：" + (err && err.message ? err.message : "网络错误"));
      } finally {
        t.disabled = false;
        t.textContent = old;
      }
    });
  }

  function boot() {
    bindZoom(document);
    initTopBtn();
    initHelp();
    initStopAspen();
    syncHeights();
    setTimeout(syncHeights, 350);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();

  window.UI = { toast: toast, bindZoom: bindZoom, initSecNav: initSecNav, initTopBtn: initTopBtn, copy: copy, syncHeights: syncHeights, stopAspen: initStopAspen };
})();
