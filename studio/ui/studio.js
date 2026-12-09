/* onplatform studio: the browser half.
 *
 * Shows every screen of the design in a device frame, live. In Select
 * mode a click picks out an element; "Send to Claude" posts the request,
 * with what was picked, to the studio server, which hands it to the Claude
 * Code session. Server-sent events bring back what Claude is doing.
 *
 * The frames are served from the same origin as this page, so the studio
 * reaches into each one directly: it switches the screen and state the way
 * a person would (by clicking the design's own data-go, data-push,
 * data-sheet and data-set controls) and draws the hover and selection
 * outlines inside the frame.
 */
(function () {
  "use strict";

  var TOKEN = document.querySelector('meta[name="studio-token"]').content;
  var $ = function (id) { return document.getElementById(id); };

  var DEVICES = {
    ios:     { w: 393,  h: 852,  bezel: 12, outer: 60, inner: 48, name: "iPhone" },
    ipados:  { w: 820,  h: 1180, bezel: 16, outer: 38, inner: 22, name: "iPad" },
    android: { w: 412,  h: 915,  bezel: 11, outer: 46, inner: 35, name: "Android phone" },
    macos:   { w: 1280, h: 800,  bezel: 0,  outer: 12, inner: 12, name: "Mac" },
    web:     { w: 1280, h: 800,  bezel: 0,  outer: 10, inner: 10, name: "Web" }
  };

  var saved = {};
  try { saved = JSON.parse(localStorage.getItem("onplatform-studio") || "{}"); } catch (e) {}

  var S = {
    design: null, version: "", appearance: saved.appearance || "light",
    state: saved.state || "populated", zoom: saved.zoom || 0, mode: "select",
    focus: saved.focus || null, selection: null, busyScreen: null,
    checks: null, critic: null, requests: {}, listening: false
  };

  function save() {
    localStorage.setItem("onplatform-studio", JSON.stringify({
      appearance: S.appearance, state: S.state, zoom: S.zoom, focus: S.focus
    }));
  }

  function post(path, body) {
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Studio-Token": TOKEN },
      body: JSON.stringify(body || {})
    }).then(function (r) { return r.json(); });
  }

  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    for (var k in attrs || {}) {
      if (k === "text") n.textContent = attrs[k];
      else if (k === "html") n.innerHTML = attrs[k];
      else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), attrs[k]);
      else if (attrs[k] !== null && attrs[k] !== undefined && attrs[k] !== false) n.setAttribute(k, attrs[k]);
    }
    (kids || []).forEach(function (c) { if (c) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }

  var ICON = {
    tab: '<svg viewBox="0 0 16 16" width="15" height="15"><rect x="2" y="2.5" width="12" height="11" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M2.5 10.5h11" stroke="currentColor" stroke-width="1.3"/></svg>',
    push: '<svg viewBox="0 0 16 16" width="15" height="15"><rect x="2" y="2.5" width="12" height="11" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M7 6l2 2-2 2" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    sheet: '<svg viewBox="0 0 16 16" width="15" height="15"><rect x="2" y="2.5" width="12" height="11" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M2.6 7.5h10.8v4a1.6 1.6 0 0 1-1.6 1.6H4.2a1.6 1.6 0 0 1-1.6-1.6z" fill="currentColor" opacity=".35"/></svg>',
    ok: '<svg viewBox="0 0 16 16" width="15" height="15"><circle cx="8" cy="8" r="7" fill="var(--ok)"/><path d="M4.8 8.2l2.1 2.1 4.3-4.5" fill="none" stroke="#fff" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    warn: '<svg viewBox="0 0 16 16" width="15" height="15"><path d="M8 1.6 15 14H1z" fill="var(--warn)" stroke="var(--warn)" stroke-width="1.2" stroke-linejoin="round"/><path d="M8 6v3.6" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/><circle cx="8" cy="11.6" r=".95" fill="#fff"/></svg>',
    fail: '<svg viewBox="0 0 16 16" width="15" height="15"><circle cx="8" cy="8" r="7" fill="var(--bad)"/><path d="M5.6 5.6l4.8 4.8M10.4 5.6l-4.8 4.8" stroke="#fff" stroke-width="1.7" stroke-linecap="round"/></svg>',
    idle: '<svg viewBox="0 0 16 16" width="15" height="15"><circle cx="8" cy="8" r="6.3" fill="none" stroke="currentColor" stroke-width="1.4" opacity=".5"/></svg>'
  };

  // ------------------------------------------------------------------ frames

  function frames() {
    var d = S.design;
    if (!d) return [];
    var list = d.screens.map(function (s) { return { id: s.id, label: s.label, how: s.how }; });
    d.sheets.forEach(function (s) { list.push({ id: s.id, label: s.label, how: "sheet" }); });
    if (!list.length && d.exists) list.push({ id: "", label: d.name, how: "go" });
    return list;
  }

  function device() { return DEVICES[(S.design && S.design.kind) || "ios"] || DEVICES.ios; }

  function scale() {
    var dv = device();
    var canvas = $("canvas");
    var fit = Math.min(1, (canvas.clientHeight - 36 - 110 - 28) / (dv.h + dv.bezel * 2));
    if (dv.w > 1000) fit = Math.min(fit, (canvas.clientWidth - 96) / (dv.w + dv.bezel * 2));
    fit = Math.max(0.2, fit);
    var s = fit * Math.pow(1.2, S.zoom);
    $("zoom-label").textContent = S.zoom === 0 ? "Fit" : Math.round(s * 100) + "%";
    return s;
  }

  function src() {
    return "/design/" + S.appearance + "/index.html?studio=1&v=" + encodeURIComponent(S.version);
  }

  function buildBoard() {
    var board = $("board");
    board.textContent = "";
    var list = frames();
    $("empty").hidden = list.length > 0;
    var dv = device(), sc = scale();
    var kind = (S.design && S.design.kind) || "ios";
    list.forEach(function (f) {
      var outerW = dv.w + dv.bezel * 2, outerH = dv.h + dv.bezel * 2;
      var screenBox = el("div", { class: "device__screen" });
      var dev = el("div", { class: "device device--" + kind }, [el("div", { class: "device__shell" }, [screenBox])]);
      dev.style.cssText = "--w:" + dv.w + "px;--h:" + dv.h + "px;--bezel-w:" + dv.bezel + "px;--r-outer:" +
        dv.outer + "px;--r-inner:" + dv.inner + "px;transform:scale(" + sc + ")";
      var holder = el("div", {}, [dev]);
      holder.style.cssText = "width:" + outerW * sc + "px;height:" + outerH * sc + "px";
      var note = f.how === "push" ? "pushed" : f.how === "sheet" ? "sheet" : "";
      var frame = el("section", { class: "frame", "data-id": f.id, "data-focus": String(S.focus === f.id) }, [
        el("div", { class: "frame__label" }, [
          el("span", { text: f.label }), note ? el("small", { text: note }) : null,
          el("span", { class: "working", text: "Claude is editing" })
        ]),
        holder
      ]);
      frame.addEventListener("mousedown", function () { setFocus(f.id, false); });
      board.appendChild(frame);
      loadFrame(screenBox, f);
    });
    markBusy();
  }

  function rescale() {
    var dv = device(), sc = scale();
    document.querySelectorAll(".frame").forEach(function (fr) {
      var holder = fr.lastElementChild, dev = holder.firstElementChild;
      dev.style.transform = "scale(" + sc + ")";
      holder.style.width = (dv.w + dv.bezel * 2) * sc + "px";
      holder.style.height = (dv.h + dv.bezel * 2) * sc + "px";
    });
  }

  function reloadFrames() {
    var list = frames();
    var shown = Array.prototype.map.call(document.querySelectorAll(".frame"), function (f) { return f.dataset.id; });
    if (list.map(function (f) { return f.id; }).join("|") !== shown.join("|")) return buildBoard();
    document.querySelectorAll(".frame").forEach(function (fr, i) {
      loadFrame(fr.querySelector(".device__screen"), list[i]);
    });
  }

  /* A new iframe loads behind the current one and takes its place once it
     has switched to the right screen, so an edit never flashes white. */
  function loadFrame(box, f) {
    var old = box.querySelector("iframe:not(.is-next)");
    var keep = old && old.contentWindow ? scrollState(old.contentDocument) : null;
    box.querySelectorAll("iframe.is-next").forEach(function (n) { n.remove(); });
    var ifr = el("iframe", { class: old ? "is-next" : null, title: f.label, src: src() });
    ifr.addEventListener("load", function () {
      try { prepare(ifr, f, keep); } catch (e) { console.warn("studio:", e); }
      setTimeout(function () {
        ifr.classList.remove("is-next");
        if (old && old.parentNode) setTimeout(function () { old.remove(); }, 200);
      }, 140);
    });
    box.appendChild(ifr);
  }

  function scrollState(doc) {
    var out = [];
    if (!doc) return out;
    doc.querySelectorAll("*").forEach(function (n, i) { if (n.scrollTop > 0) out.push([i, n.scrollTop]); });
    return out;
  }

  function prepare(ifr, f, keep) {
    var doc = ifr.contentDocument, win = ifr.contentWindow;
    var style = doc.createElement("style");
    style.id = "studio-style";
    style.textContent =
      ".demo__bar{display:none!important}" +
      "html,body{scrollbar-width:none}::-webkit-scrollbar{display:none}" +
      "html.studio-still *,html.studio-still *::before,html.studio-still *::after{transition:none!important;animation:none!important}" +
      "html.studio-select, html.studio-select *{cursor:default!important}" +
      ".studio-box{position:fixed;pointer-events:none;z-index:2147483646;border-radius:3px;" +
      "box-shadow:0 0 0 1.5px #0088ff;transition:all .06s ease-out}" +
      ".studio-box--sel{box-shadow:0 0 0 2px #0088ff,0 0 0 5px rgba(0,136,255,.22)}" +
      ".studio-box b{position:absolute;left:-2px;top:-20px;font:600 10.5px/1 -apple-system,system-ui,sans-serif;" +
      "color:#fff;background:#0088ff;padding:3px 5px;border-radius:4px;white-space:nowrap}";
    doc.head.appendChild(style);
    doc.documentElement.classList.add("studio-still");
    // A design that focuses a control (a tab it selects) would otherwise
    // scroll the studio's canvas to bring the frame into view.
    var focus = win.HTMLElement.prototype.focus;
    win.HTMLElement.prototype.focus = function () { focus.call(this, { preventScroll: true }); };
    var canvas = $("canvas"), sx = canvas.scrollLeft, sy = canvas.scrollTop;

    var clickIt = function (sel) { var c = doc.querySelector(sel); if (c) c.click(); return !!c; };
    if (S.state && S.state !== "populated") clickIt('[data-set="' + S.state + '"]');
    if (f.how === "go" && f.id) clickIt('[data-go="' + f.id + '"]');
    else if (f.how === "push") {
      // Shown as written, rather than opened from the first row: the
      // screen's own markup holds the record the design leads with.
      var target = doc.querySelector('[data-screen-id="' + f.id + '"]');
      if (target) {
        Array.prototype.forEach.call(target.parentElement.children, function (sib) {
          if (sib.hasAttribute("data-screen-id")) sib.hidden = sib !== target;
        });
      }
    }
    else if (f.how === "sheet") clickIt('[data-sheet="' + f.id + '"]');

    if (keep && keep.length) {
      var all = doc.querySelectorAll("*");
      keep.forEach(function (k) { if (all[k[0]]) all[k[0]].scrollTop = k[1]; });
    }
    canvas.scrollLeft = sx; canvas.scrollTop = sy;
    setTimeout(function () { doc.documentElement.classList.remove("studio-still"); }, 400);

    wireSelect(ifr, f);
    if (S.selection && S.selection.frame === f.id) {
      var again = doc.querySelector(S.selection.target.selector);
      if (again) showSelBox(ifr, again);
    }
  }

  // ------------------------------------------------------------------ selecting

  function wireSelect(ifr, f) {
    var doc = ifr.contentDocument;
    doc.documentElement.classList.toggle("studio-select", S.mode === "select");
    var hover = doc.createElement("div");
    hover.className = "studio-box";
    hover.hidden = true;
    hover.appendChild(doc.createElement("b"));
    doc.body.appendChild(hover);

    function pick(e) {
      var t = e.target;
      if (!t || t.nodeType !== 1 || t === doc.body || t === doc.documentElement) return null;
      if (t.closest("svg") && t.closest("svg") !== t) t = t.closest("svg");
      return t;
    }
    doc.addEventListener("mousemove", function (e) {
      if (S.mode !== "select") { hover.hidden = true; return; }
      var t = pick(e);
      if (!t) { hover.hidden = true; return; }
      place(hover, t);
      hover.firstChild.textContent = shortName(t);
      hover.hidden = false;
    }, true);
    doc.addEventListener("mouseleave", function () { hover.hidden = true; }, true);
    ["mousedown", "pointerdown", "mouseup", "pointerup"].forEach(function (type) {
      doc.addEventListener(type, function (e) {
        if (S.mode === "select") { e.preventDefault(); e.stopPropagation(); }
      }, true);
    });
    doc.addEventListener("click", function (e) {
      if (S.mode !== "select" && !e.altKey) return;
      e.preventDefault(); e.stopPropagation();
      var t = pick(e);
      if (!t) return;
      hover.hidden = true;
      select(ifr, f, t);
    }, true);
    doc.addEventListener("scroll", function () {
      var sel = doc.querySelector(".studio-box--sel");
      if (sel && sel._target) place(sel, sel._target);
    }, true);
    doc.addEventListener("keydown", keys);
  }

  function place(box, t) {
    var r = t.getBoundingClientRect();
    box.style.left = r.left + "px"; box.style.top = r.top + "px";
    box.style.width = r.width + "px"; box.style.height = r.height + "px";
    box._target = t;
  }

  function shortName(t) {
    var cls = (t.getAttribute("class") || "").split(/\s+/).filter(Boolean)
      .filter(function (c) { return c.indexOf("studio") !== 0; })[0];
    return t.tagName.toLowerCase() + (cls ? "." + cls : "");
  }

  function cssPath(t) {
    var parts = [];
    while (t && t.nodeType === 1 && t.tagName !== "HTML") {
      if (t.id) { parts.unshift("#" + CSS.escape(t.id)); break; }
      var p = t.tagName.toLowerCase();
      if (t.dataset && t.dataset.screenId) p += '[data-screen-id="' + t.dataset.screenId + '"]';
      else if (t.dataset && t.dataset.sheetId) p += '[data-sheet-id="' + t.dataset.sheetId + '"]';
      else if (t.parentElement) {
        var same = Array.prototype.filter.call(t.parentElement.children, function (c) { return c.tagName === t.tagName; });
        if (same.length > 1) p += ":nth-of-type(" + (same.indexOf(t) + 1) + ")";
      }
      parts.unshift(p);
      t = t.parentElement;
    }
    return parts.join(" > ");
  }

  function hex(rgb) {
    var m = /rgba?\(([\d.]+)[, ]+([\d.]+)[, ]+([\d.]+)(?:[,/ ]+([\d.]+))?/.exec(rgb || "");
    if (!m) return null;
    var a = m[4] === undefined ? 1 : parseFloat(m[4]);
    if (a === 0) return null;
    var h = "#" + [m[1], m[2], m[3]].map(function (v) { return ("0" + Math.round(+v).toString(16)).slice(-2); }).join("").toUpperCase();
    return a < 1 ? h + " · " + Math.round(a * 100) + "%" : h;
  }

  var WEIGHTS = { 100: "Thin", 200: "Ultralight", 300: "Light", 400: "Regular", 500: "Medium", 590: "Semibold", 600: "Semibold", 700: "Bold", 800: "Heavy", 900: "Black" };

  function select(ifr, f, t) {
    var doc = ifr.contentDocument, win = ifr.contentWindow;
    var cs = win.getComputedStyle(t);
    var r = t.getBoundingClientRect();
    var outer = t.outerHTML;
    var opening = outer.slice(0, outer.indexOf(">") + 1).replace(/\s+/g, " ");
    var cls = t.getAttribute("class");
    var peers = Array.prototype.filter.call(doc.getElementsByTagName(t.tagName), function (n) {
      return n.getAttribute("class") === cls;
    });
    var text = (t.innerText || t.textContent || "").replace(/\s+/g, " ").trim();
    var screenEl = t.closest("[data-screen-id], [data-sheet-id]");
    var screenId = screenEl ? (screenEl.dataset.screenId || screenEl.dataset.sheetId) : f.id;
    var w = Math.round(parseFloat(cs.fontWeight));
    var styles = {
      font: Math.round(parseFloat(cs.fontSize) * 10) / 10 + "px " + (WEIGHTS[w] || w) + " (" + w + ")",
      colour: hex(cs.color), fill: hex(cs.backgroundColor),
      size: Math.round(r.width) + " × " + Math.round(r.height),
      padding: cs.padding !== "0px" ? cs.padding : null,
      corners: cs.borderRadius !== "0px" ? cs.borderRadius : null
    };
    Object.keys(styles).forEach(function (k) { if (!styles[k]) delete styles[k]; });
    S.selection = {
      frame: f.id,
      target: {
        tag: shortName(t), opening: opening, nth: peers.indexOf(t), text: text.slice(0, 160),
        selector: cssPath(t), styles: styles, screen: screenId,
        screenLabel: labelFor(screenId) || f.label
      }
    };
    document.querySelectorAll(".frame iframe").forEach(function (other) {
      var d = other.contentDocument;
      if (d) d.querySelectorAll(".studio-box--sel").forEach(function (n) { n.remove(); });
    });
    showSelBox(ifr, t);
    setFocus(f.id, false);
    renderSelection();
    $("ask-text").focus();
  }

  function showSelBox(ifr, t) {
    var doc = ifr.contentDocument;
    doc.querySelectorAll(".studio-box--sel").forEach(function (n) { n.remove(); });
    var box = doc.createElement("div");
    box.className = "studio-box studio-box--sel";
    doc.body.appendChild(box);
    place(box, t);
  }

  function clearSelection() {
    S.selection = null;
    document.querySelectorAll(".frame iframe").forEach(function (ifr) {
      var d = ifr.contentDocument;
      if (d) d.querySelectorAll(".studio-box--sel").forEach(function (n) { n.remove(); });
    });
    renderSelection();
  }

  function labelFor(id) {
    var hit = frames().filter(function (f) { return f.id === id; })[0];
    return hit && hit.label;
  }

  function renderSelection() {
    var sel = S.selection;
    $("sel-empty").hidden = !!sel;
    $("sel-card").hidden = !sel;
    renderChips();
    if (!sel) { $("ask-text").placeholder = "Ask for a change to the whole design…"; return; }
    var t = sel.target;
    $("sel-tag").textContent = t.tag;
    $("sel-where").textContent = "on " + t.screenLabel;
    $("sel-text").textContent = t.text.length > 90 ? t.text.slice(0, 90) + "…" : t.text;
    var dl = $("sel-props");
    dl.textContent = "";
    var names = { font: "Type", colour: "Colour", fill: "Fill", size: "Size", padding: "Padding", corners: "Corners" };
    Object.keys(names).forEach(function (k) {
      if (!t.styles[k]) return;
      var dd = el("dd");
      if (k === "colour" || k === "fill") {
        var sw = el("i", { class: "swatch" });
        sw.style.background = t.styles[k].split(" ")[0];
        dd.appendChild(sw);
      }
      dd.appendChild(el("span", { text: t.styles[k], title: t.styles[k] }));
      dl.appendChild(el("dt", { text: names[k] }));
      dl.appendChild(dd);
    });
    $("ask-text").placeholder = "What should change about this?";
  }

  var CHIPS_SEL = ["Bolder", "More breathing room", "Quieter", "Use the brand colour", "Remove it"];
  var CHIPS_ALL = ["Calmer overall", "Tighten the copy", "Add a screen", "Run the critic"];

  function renderChips() {
    var box = $("chips");
    box.textContent = "";
    (S.selection ? CHIPS_SEL : CHIPS_ALL).forEach(function (c) {
      box.appendChild(el("button", { type: "button", text: c, onclick: function () {
        if (c === "Run the critic") return send("critic", "Run the critic on the whole design");
        var ta = $("ask-text");
        ta.value = ta.value.trim() ? ta.value.trim() + ", " + c.toLowerCase() : c;
        ta.focus();
      } }));
    });
  }

  // ------------------------------------------------------------------ asking

  function send(kind, text) {
    var body = {
      kind: kind, text: text,
      target: kind === "change" && S.selection ? S.selection.target : null,
      view: { screen: S.focus, screenLabel: labelFor(S.focus), appearance: S.appearance, state: S.state }
    };
    return post("/api/request", body).then(function (r) {
      if (r.id) S.requests[r.id] = r.state;
      renderFeedStates();
    });
  }

  $("ask").addEventListener("submit", function (e) {
    e.preventDefault();
    var text = $("ask-text").value.trim();
    if (!text) { $("ask-text").focus(); return; }
    send("change", text).then(function () {
      $("ask-text").value = "";
      clearSelection();
    });
  });
  $("ask-text").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); $("ask").requestSubmit(); }
    if (e.key === "Escape") { this.blur(); clearSelection(); }
  });
  $("sel-clear").addEventListener("click", clearSelection);

  // ------------------------------------------------------------------ feed

  var FEED = [];

  function addFeed(item) {
    FEED.push(item);
    var ol = $("feed");
    var empty = ol.querySelector(".nothing");
    if (empty) empty.remove();
    ol.insertBefore(feedItem(item), ol.firstChild);
  }

  function ago(t) {
    var d = new Date(t * 1000);
    return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }

  function feedItem(it) {
    var li = el("li", { class: "from-" + it.who });
    if (it.reply_to) { S.requests[it.reply_to] = "done"; }
    var who = it.who === "you" ? "You" : it.who === "claude" ? "Claude" : "Critic";
    li.appendChild(el("div", { class: "who" }, [who, el("time", { text: ago(it.at) })]));
    var b = el("div", { class: "bubble" });
    if (it.target) b.appendChild(el("div", { class: "on", text: it.target }));
    b.appendChild(el("div", { text: it.text }));
    if (it.notes && it.notes.length) {
      var ul = el("ul");
      it.notes.forEach(function (n) { ul.appendChild(el("li", { text: n })); });
      b.appendChild(ul);
    }
    li.appendChild(b);
    if (it.who === "you" && it.id) li.appendChild(el("div", { class: "state", "data-req": it.id }));
    setTimeout(renderFeedStates);
    return li;
  }

  var STATE_TEXT = {
    queued: function () { return S.listening ? "Sent" : "Waiting for Claude to check the studio"; },
    sent: function () { return "Sent to Claude"; },
    working: function () { return "Claude is on it"; },
    done: function () { return "Done"; }
  };

  function renderFeedStates() {
    document.querySelectorAll("[data-req]").forEach(function (n) {
      var st = S.requests[n.dataset.req] || "queued";
      n.dataset.state = st;
      n.textContent = STATE_TEXT[st] ? STATE_TEXT[st]() : st;
    });
  }

  // ------------------------------------------------------------------ checks + export

  function renderChecks() {
    var c = S.checks, cr = S.critic;
    var btn = $("checks-btn");
    var fails = c && c.ran ? c.fails : 0;
    var state = !c || !c.ran ? "idle" : fails || (cr && cr.verdict === "fail") ? "fail" : c.rows.some(function (r) { return r.level === "warn"; }) ? "warn" : "ok";
    btn.dataset.state = state;
    $("checks-icon").innerHTML = ICON[state];
    $("checks-label").textContent = !c || !c.ran ? "Checks" :
      fails ? fails + " to fix" : cr && cr.verdict === "fail" ? "Critic: not yet" : "Ready";

    var list = $("checks-list");
    list.textContent = "";
    var rows = (c && c.rows) || [];
    rows = rows.slice().sort(function (a, b) { return order(a.level) - order(b.level); });
    if (!rows.length) list.appendChild(el("li", { class: "ok" }, [el("span", { text: (c && c.summary) || "Nothing to check yet." })]));
    rows.forEach(function (r) {
      list.appendChild(el("li", { class: r.level }, [el("span", { class: "ic", html: ICON[r.level] }), el("span", { text: r.text })]));
    });

    var box = $("critic");
    box.textContent = "";
    var card = el("div", { class: "critic__card" });
    if (cr) {
      card.appendChild(el("span", { class: "ic", html: ICON[cr.verdict === "pass" ? "ok" : "fail"] }));
      var body = el("div", {}, [el("b", { text: cr.verdict === "pass" ? "The critic passed it" : "The critic wants changes" })]);
      if (cr.notes && cr.notes.length) {
        var ul = el("ul");
        cr.notes.forEach(function (n) { ul.appendChild(el("li", { text: n })); });
        body.appendChild(ul);
      }
      card.appendChild(body);
    } else {
      card.appendChild(el("span", { class: "ic", html: ICON.idle }));
      card.appendChild(el("div", {}, [el("b", { text: "The critic hasn't looked yet" }),
        el("p", { text: "It reviews the rendered screens by eye before anything is exported." })]));
    }
    box.appendChild(card);

    var gate = $("export-gate");
    var reason = fails ? "Fix " + fails + " failing check" + (fails > 1 ? "s" : "") + " before exporting." :
      cr && cr.verdict === "fail" ? "The critic asked for changes. Export opens once it passes." : "";
    gate.hidden = !reason;
    gate.textContent = reason;
    document.querySelectorAll("[data-export]").forEach(function (b) { b.disabled = !!reason; });
  }

  function order(level) { return { fail: 0, warn: 1, ok: 2 }[level]; }

  function toggle(btn, pop, open) {
    var willOpen = open === undefined ? pop.hidden : open;
    pop.hidden = !willOpen;
    btn.setAttribute("aria-expanded", String(willOpen));
  }

  $("checks-btn").addEventListener("click", function (e) { e.stopPropagation(); toggle(this, $("checks-pop")); toggle($("export-btn"), $("export-menu"), false); });
  $("export-btn").addEventListener("click", function (e) { e.stopPropagation(); toggle(this, $("export-menu")); toggle($("checks-btn"), $("checks-pop"), false); });
  $("checks-run").addEventListener("click", function () { post("/api/check").then(function (c) { S.checks = c; renderChecks(); }); });
  document.addEventListener("click", function (e) {
    if (!e.target.closest(".pop, .menu")) {
      toggle($("checks-btn"), $("checks-pop"), false);
      toggle($("export-btn"), $("export-menu"), false);
    }
  });
  document.querySelectorAll("[data-export]").forEach(function (b) {
    b.addEventListener("click", function () {
      toggle($("export-btn"), $("export-menu"), false);
      send(b.dataset.export, "");
    });
  });

  // ------------------------------------------------------------------ chrome

  function renderDesign() {
    var d = S.design;
    $("design-name").textContent = d && d.exists ? d.name : "onplatform studio";
    $("design-kind").textContent = d && d.exists ? device().name : "";
    document.title = (d && d.exists ? d.name + " · " : "") + "onplatform studio";

    var list = $("screen-list");
    list.textContent = "";
    var sheets = $("sheet-list");
    sheets.textContent = "";
    frames().forEach(function (f) {
      var b = el("button", { "aria-current": String(S.focus === f.id), "data-id": f.id, onclick: function () { setFocus(f.id, true); } }, [
        el("span", { class: "glyph", html: ICON[f.how === "go" ? "tab" : f.how] }),
        el("span", { text: f.label })
      ]);
      (f.how === "sheet" ? sheets : list).appendChild(el("li", {}, [b]));
    });
    $("sheet-section").hidden = !sheets.children.length;
    if (!list.children.length) list.appendChild(el("li", { class: "hint", style: "padding:4px 10px" }, ["None yet"]));

    var st = $("state-list");
    st.textContent = "";
    ((d && d.states) || ["populated"]).forEach(function (s) {
      st.appendChild(el("li", {}, [el("button", { "aria-current": String(S.state === s), onclick: function () {
        S.state = s; save(); renderDesign(); reloadFrames();
      } }, [el("span", { class: "radio" }), el("span", { text: s.charAt(0).toUpperCase() + s.slice(1) })])]));
    });
    markBusy();
  }

  function setFocus(id, scroll) {
    S.focus = id; save();
    document.querySelectorAll(".frame").forEach(function (fr) { fr.dataset.focus = String(fr.dataset.id === id); });
    document.querySelectorAll("#screen-list button, #sheet-list button").forEach(function (b) {
      b.setAttribute("aria-current", String(b.dataset.id === id));
    });
    if (scroll) {
      var fr = document.querySelector('.frame[data-id="' + CSS.escape(id) + '"]');
      var c = $("canvas");
      if (fr) c.scrollTo2(Math.max(0, fr.offsetLeft - (c.clientWidth - fr.offsetWidth) / 2));
    }
  }

  function markBusy() {
    document.querySelectorAll(".frame").forEach(function (fr) {
      fr.dataset.busy = String(!!S.busyScreen && fr.dataset.id === S.busyScreen);
    });
    document.querySelectorAll("#screen-list button, #sheet-list button").forEach(function (b) {
      var dot = b.querySelector(".busy");
      if (S.busyScreen && b.dataset.id === S.busyScreen) { if (!dot) b.appendChild(el("span", { class: "busy" })); }
      else if (dot) dot.remove();
    });
  }

  function renderStatus(st) {
    var box = $("status");
    box.dataset.busy = String(!!st.busy);
    box.dataset.listening = String(!st.busy && S.listening);
    $("status-text").textContent = st.text || "";
    S.busyScreen = st.busy ? st.screen || null : null;
    markBusy();
  }

  document.querySelectorAll("#appearance button").forEach(function (b) {
    b.setAttribute("aria-checked", String(b.dataset.appearance === S.appearance));
    b.addEventListener("click", function () {
      S.appearance = b.dataset.appearance; save();
      document.querySelectorAll("#appearance button").forEach(function (x) { x.setAttribute("aria-checked", String(x === b)); });
      reloadFrames();
    });
  });

  function setMode(m) {
    S.mode = m;
    document.querySelectorAll("#mode button").forEach(function (x) { x.setAttribute("aria-checked", String(x.dataset.mode === m)); });
    document.querySelectorAll(".frame iframe").forEach(function (ifr) {
      if (ifr.contentDocument) ifr.contentDocument.documentElement.classList.toggle("studio-select", m === "select");
    });
  }
  document.querySelectorAll("#mode button").forEach(function (b) { b.addEventListener("click", function () { setMode(b.dataset.mode); }); });
  $("zoom-in").addEventListener("click", function () { S.zoom = Math.min(S.zoom + 1, 6); save(); rescale(); });
  $("zoom-out").addEventListener("click", function () { S.zoom = Math.max(S.zoom - 1, -6); save(); rescale(); });
  window.addEventListener("resize", rescale);

  /* Only the person scrolls the canvas. A frame that focuses or scrolls
     something into view while it loads would otherwise drag the whole
     board sideways. */
  (function guardScroll() {
    var c = $("canvas"), at = 0, pos = [0, 0];
    ["wheel", "pointerdown", "keydown", "touchstart"].forEach(function (t) {
      c.addEventListener(t, function () { at = Date.now(); }, { passive: true });
      document.addEventListener(t, function () { at = Date.now(); }, { passive: true });
    });
    c.addEventListener("scroll", function () {
      if (Date.now() - at < 800 || c._programmatic) { pos = [c.scrollLeft, c.scrollTop]; return; }
      c.scrollLeft = pos[0]; c.scrollTop = pos[1];
    });
    c.scrollTo2 = function (x) { c._programmatic = true; c.scrollTo({ left: x, behavior: "smooth" });
      setTimeout(function () { c._programmatic = false; pos = [c.scrollLeft, c.scrollTop]; }, 700); };
  })();

  function keys(e) {
    var typing = /^(TEXTAREA|INPUT)$/.test((e.target && e.target.tagName) || "");
    if (typing || e.metaKey || e.ctrlKey) return;
    if (e.key === "v" || e.key === "V") setMode("select");
    if (e.key === "t" || e.key === "T") setMode("interact");
    if (e.key === "Escape") clearSelection();
  }
  document.addEventListener("keydown", keys);

  // ------------------------------------------------------------------ live

  function apply(snapshot) {
    S.design = snapshot.design;
    S.version = snapshot.version || S.version;
    S.checks = snapshot.checks;
    S.critic = snapshot.critic;
    S.listening = snapshot.listening;
    Object.keys(snapshot.requests || {}).forEach(function (k) { S.requests[k] = snapshot.requests[k]; });
    if (S.design && !frames().some(function (f) { return f.id === S.focus; })) S.focus = (frames()[0] || {}).id || null;
    renderDesign();
    buildBoard();
    renderChecks();
    renderStatus(snapshot.status || {});
    $("feed").textContent = "";
    FEED = [];
    (snapshot.feed || []).forEach(function (it) {
      if (it.who === "you" && it.id && !S.requests[it.id]) S.requests[it.id] = "queued";
      addFeed(it);
    });
    if (!FEED.length) $("feed").appendChild(el("li", { class: "nothing", text: "Requests you send and Claude's replies show up here." }));
    renderSelection();
  }

  function connect() {
    var es = new EventSource("/api/events");
    es.onopen = function () {
      $("conn").dataset.on = "true";
      $("conn-text").textContent = "Connected to Claude Code";
      fetch("/api/state").then(function (r) { return r.json(); }).then(apply);
    };
    es.onerror = function () {
      $("conn").dataset.on = "false";
      $("conn-text").textContent = "Reconnecting…";
    };
    es.addEventListener("version", function (e) {
      var d = JSON.parse(e.data);
      var before = JSON.stringify(S.design);
      S.version = d.version;
      S.design = d.design;
      if (!S.focus || !frames().some(function (f) { return f.id === S.focus; })) S.focus = (frames()[0] || {}).id || null;
      if (JSON.stringify(S.design) !== before) renderDesign();
      reloadFrames();
    });
    es.addEventListener("design", function (e) { S.design = JSON.parse(e.data); renderDesign(); buildBoard(); });
    es.addEventListener("status", function (e) { renderStatus(JSON.parse(e.data)); });
    es.addEventListener("listening", function (e) {
      S.listening = JSON.parse(e.data).listening;
      $("status").dataset.listening = String($("status").dataset.busy !== "true" && S.listening);
      renderFeedStates();
    });
    es.addEventListener("feed", function (e) {
      var it = JSON.parse(e.data);
      if (it.who === "you" && it.id && !S.requests[it.id]) S.requests[it.id] = "queued";
      addFeed(it);
    });
    es.addEventListener("request", function (e) {
      var r = JSON.parse(e.data);
      S.requests[r.id] = r.state;
      renderFeedStates();
    });
    es.addEventListener("checks", function (e) { S.checks = JSON.parse(e.data); renderChecks(); });
    es.addEventListener("critic", function (e) { S.critic = JSON.parse(e.data); renderChecks(); });
  }

  renderChips();
  connect();
})();
