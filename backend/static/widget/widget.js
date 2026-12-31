/*!
 * Queriport Isolated Iframe Chat Runtime v1
 * Powers BOTH the production embedded widget and the live dashboard preview.
 * Zero innerHTML with untrusted data; safe DOM Markdown renderer; strict origin checks.
 */
(function () {
  "use strict";

  var HEX_RE = /^#[0-9a-fA-F]{6}$/;
  var SAFE_LINK_RE = /^(https?:|mailto:)/i;

  function parseBootstrap() {
    var raw = document.body.getAttribute("data-rag-bootstrap") || "{}";
    try {
      return JSON.parse(raw);
    } catch (_) {
      return { mode: "live", config: {} };
    }
  }

  function safeHex(val, fallback) {
    return typeof val === "string" && HEX_RE.test(val.trim()) ? val.trim() : fallback;
  }

  function safeUrl(val) {
    if (typeof val !== "string") return "";
    var s = val.trim();
    if (!s) return "";
    try {
      var u = new URL(s);
      return u.protocol === "https:" ? u.toString() : "";
    } catch (_) {
      return "";
    }
  }

  function clamp(val, min, max, fallback) {
    var n = Number(val);
    if (!Number.isFinite(n)) return fallback;
    return Math.min(max, Math.max(min, Math.round(n)));
  }

  function originMatchesRule(candidate, rule) {
    if (!candidate || !rule) return false;
    try {
      var u = new URL(candidate);
      if (u.protocol !== "http:" && u.protocol !== "https:") return false;
      var norm = u.origin;
      if (rule.match_type === "exact") {
        return norm === rule.pattern;
      }
      if (rule.match_type === "wildcard_subdomain" && rule.pattern.indexOf("https://*.") === 0) {
        if (u.protocol !== "https:") return false;
        if (u.port && u.port !== "443") return false;
        var base = rule.pattern.slice("https://*.".length);
        var host = u.hostname.toLowerCase();
        return host.endsWith("." + base) && host.length > base.length + 1;
      }
    } catch (_) {
      return false;
    }
    return false;
  }

  function isLocalhost(origin) {
    try {
      var u = new URL(origin);
      var h = u.hostname.toLowerCase();
      return (u.protocol === "http:" || u.protocol === "https:") && (h === "localhost" || h === "127.0.0.1" || h === "[::1]" || h === "::1");
    } catch (_) {
      return false;
    }
  }

  function isAllowedHostOrigin(origin, bootstrap) {
    if (!origin || origin === "null") return false;
    if (isLocalhost(origin)) return Boolean(bootstrap.allow_localhost_dev);
    var rules = bootstrap.allowed_origins || [];
    for (var i = 0; i < rules.length; i++) {
      if (originMatchesRule(origin, rules[i])) return true;
    }
    return false;
  }

  // ---------------------------------------------------------------------------
  // SVG Icons (static trusted paths)
  // ---------------------------------------------------------------------------
  function createSvg(paths, size, viewBox) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", viewBox || "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    if (size) {
      svg.setAttribute("width", String(size));
      svg.setAttribute("height", String(size));
    }
    for (var i = 0; i < paths.length; i++) {
      var spec = paths[i];
      var el = document.createElementNS(ns, spec[0]);
      for (var k in spec[1]) {
        if (Object.prototype.hasOwnProperty.call(spec[1], k)) {
          el.setAttribute(k, spec[1][k]);
        }
      }
      svg.appendChild(el);
    }
    return svg;
  }

  var TURN_MARK_PATH =
    "M 12,26 Q 12,12 26,12 H 61 Q 88,12 88,39 V 44 H 66 V 39 Q 66,34 61,34 " +
    "H 34 V 45 Q 34,50 39,50 H 57 Q 70,50 70,63 V 67 H 88 V 73 Q 88,88 73,88 " +
    "H 39 Q 12,88 12,61 Z";
  var turnGradSeq = 0;

  function linearChannel(c) {
    var s = c / 255;
    return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  }

  function relLuminance(hex) {
    var clean = safeHex(hex, "#243e36");
    var r = parseInt(clean.slice(1, 3), 16);
    var g = parseInt(clean.slice(3, 5), 16);
    var b = parseInt(clean.slice(5, 7), 16);
    return 0.2126 * linearChannel(r) + 0.7152 * linearChannel(g) + 0.0722 * linearChannel(b);
  }

  function contrastRatio(lumA, lumB) {
    var hi = Math.max(lumA, lumB);
    var lo = Math.min(lumA, lumB);
    return (hi + 0.05) / (lo + 0.05);
  }

  function pickOnColor(hex) {
    var lum = relLuminance(hex);
    var darkLum = relLuminance("#162921");
    return contrastRatio(lum, darkLum) >= contrastRatio(lum, 1.0) ? "#162921" : "#ffffff";
  }

  function createTurnLoader(size) {
    var ns = "http://www.w3.org/2000/svg";
    var gid = "qp-wtl-grad-" + (++turnGradSeq);
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "qp-turn-loader");
    svg.setAttribute("width", String(size || 24));
    svg.setAttribute("height", String(size || 24));
    svg.setAttribute("viewBox", "0 0 100 100");
    svg.setAttribute("aria-hidden", "true");

    var defs = document.createElementNS(ns, "defs");
    var lg = document.createElementNS(ns, "linearGradient");
    lg.setAttribute("id", gid);
    lg.setAttribute("x1", "0");
    lg.setAttribute("y1", "0");
    lg.setAttribute("x2", "100");
    lg.setAttribute("y2", "100");
    lg.setAttribute("gradientUnits", "userSpaceOnUse");
    var stops = [["0", "#529780"], ["0.52", "#B8F2C2"], ["1", "#F4FFED"]];
    for (var i = 0; i < stops.length; i++) {
      var st = document.createElementNS(ns, "stop");
      st.setAttribute("offset", stops[i][0]);
      st.setAttribute("stop-color", stops[i][1]);
      lg.appendChild(st);
    }
    defs.appendChild(lg);
    svg.appendChild(defs);

    var anim = document.createElementNS(ns, "g");
    anim.setAttribute("class", "qp-tl-anim");
    var base = document.createElementNS(ns, "path");
    base.setAttribute("class", "qp-tl-base");
    base.setAttribute("d", TURN_MARK_PATH);
    var trLight = document.createElementNS(ns, "path");
    trLight.setAttribute("class", "qp-tl-trace qp-tl-trace-light");
    trLight.setAttribute("d", TURN_MARK_PATH);
    trLight.setAttribute("pathLength", "100");
    var trDark = document.createElementNS(ns, "path");
    trDark.setAttribute("class", "qp-tl-trace qp-tl-trace-dark");
    trDark.setAttribute("d", TURN_MARK_PATH);
    trDark.setAttribute("pathLength", "100");
    trDark.setAttribute("style", "stroke:url(#" + gid + ")");
    anim.appendChild(base);
    anim.appendChild(trLight);
    anim.appendChild(trDark);

    var stat = document.createElementNS(ns, "g");
    stat.setAttribute("class", "qp-tl-static");
    var sp = document.createElementNS(ns, "path");
    sp.setAttribute("fill", "var(--qp-logo-fill)");
    sp.setAttribute("d", TURN_MARK_PATH);
    stat.appendChild(sp);

    svg.appendChild(anim);
    svg.appendChild(stat);
    return svg;
  }

  var ICONS = {
    turn: [["path", { d: TURN_MARK_PATH, fill: "currentColor", stroke: "none" }]],
    message: [["path", { d: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" }]],
    sparkles: [
      ["path", { d: "M12 3l1.9 5.8a2 2 0 0 0 1.3 1.3L21 12l-5.8 1.9a2 2 0 0 0-1.3 1.3L12 21l-1.9-5.8a2 2 0 0 0-1.3-1.3L3 12l5.8-1.9a2 2 0 0 0 1.3-1.3L12 3z" }],
    ],
    bot: [
      ["rect", { x: "3", y: "11", width: "18", height: "10", rx: "2" }],
      ["circle", { cx: "12", cy: "5", r: "2" }],
      ["path", { d: "M12 7v4" }],
      ["line", { x1: "8", y1: "16", x2: "8.01", y2: "16" }],
      ["line", { x1: "16", y1: "16", x2: "16.01", y2: "16" }],
    ],
    help: [
      ["circle", { cx: "12", cy: "12", r: "10" }],
      ["path", { d: "M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" }],
      ["line", { x1: "12", y1: "17", x2: "12.01", y2: "17" }],
    ],
    book: [
      ["path", { d: "M4 19.5A2.5 2.5 0 0 1 6.5 17H20" }],
      ["path", { d: "M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" }],
    ],
    send: [
      ["line", { x1: "22", y1: "2", x2: "11", y2: "13" }],
      ["polygon", { points: "22 2 15 22 11 13 2 9 22 2" }],
    ],
    close: [
      ["line", { x1: "18", y1: "6", x2: "6", y2: "18" }],
      ["line", { x1: "6", y1: "6", x2: "18", y2: "18" }],
    ],
    minus: [["line", { x1: "5", y1: "12", x2: "19", y2: "12" }]],
    refresh: [
      ["path", { d: "M3 12a9 9 0 0 1 15-6.7L21 8" }],
      ["path", { d: "M21 3v5h-5" }],
      ["path", { d: "M21 12a9 9 0 0 1-15 6.7L3 16" }],
      ["path", { d: "M8 16H3v5" }],
    ],
    expand: [
      ["polyline", { points: "15 3 21 3 21 9" }],
      ["polyline", { points: "9 21 3 21 3 15" }],
      ["line", { x1: "21", y1: "3", x2: "14", y2: "10" }],
      ["line", { x1: "3", y1: "21", x2: "10", y2: "14" }],
    ],
    shrink: [
      ["polyline", { points: "4 14 10 14 10 20" }],
      ["polyline", { points: "20 10 14 10 14 4" }],
      ["line", { x1: "14", y1: "10", x2: "21", y2: "3" }],
      ["line", { x1: "3", y1: "21", x2: "10", y2: "14" }],
    ],
    chevronDown: [["polyline", { points: "6 9 12 15 18 9" }]],
    chevronRight: [["polyline", { points: "9 18 15 12 9 6" }]],
    copy: [
      ["rect", { x: "9", y: "9", width: "13", height: "13", rx: "2", ry: "2" }],
      ["path", { d: "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" }],
    ],
    checkCheck: [
      ["path", { d: "M18 6 7 17l-5-5" }],
      ["path", { d: "m22 10-7.5 7.5L13 16" }],
    ],
    pencil: [
      ["path", { d: "M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z" }],
      ["path", { d: "m15 5 4 4" }],
    ],
    thumbsUp: [
      ["path", { d: "M7 10v12" }],
      ["path", { d: "M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z" }],
    ],
    thumbsDown: [
      ["path", { d: "M17 14V2" }],
      ["path", { d: "M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z" }],
    ],
    ellipsis: [
      ["circle", { cx: "12", cy: "12", r: "1" }],
      ["circle", { cx: "19", cy: "12", r: "1" }],
      ["circle", { cx: "5", cy: "12", r: "1" }],
    ],
    bookOpen: [
      ["path", { d: "M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z" }],
      ["path", { d: "M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z" }],
    ],
  };

  // ---------------------------------------------------------------------------
  // Safe DOM Markdown renderer (no innerHTML — zero XSS surface!)
  // ---------------------------------------------------------------------------
  function appendInline(parent, text) {
    var s = String(text || "");
    var pattern = /(\[[^\]]+\]\([^)]+\)|\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
    var lastIndex = 0;
    var match;
    while ((match = pattern.exec(s)) !== null) {
      if (match.index > lastIndex) {
        parent.appendChild(document.createTextNode(s.slice(lastIndex, match.index)));
      }
      var token = match[0];
      if (token.indexOf("**") === 0) {
        var strong = document.createElement("strong");
        strong.textContent = token.slice(2, -2);
        parent.appendChild(strong);
      } else if (token.indexOf("`") === 0) {
        var code = document.createElement("code");
        code.textContent = token.slice(1, -1);
        parent.appendChild(code);
      } else if (token.indexOf("*") === 0) {
        var em = document.createElement("em");
        em.textContent = token.slice(1, -1);
        parent.appendChild(em);
      } else if (token.indexOf("[") === 0) {
        var sep = token.indexOf("](");
        var label = token.slice(1, sep);
        var href = token.slice(sep + 2, -1).trim();
        if (SAFE_LINK_RE.test(href)) {
          var a = document.createElement("a");
          a.href = href;
          a.textContent = label;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          parent.appendChild(a);
        } else {
          parent.appendChild(document.createTextNode(label));
        }
      }
      lastIndex = pattern.lastIndex;
    }
    if (lastIndex < s.length) {
      parent.appendChild(document.createTextNode(s.slice(lastIndex)));
    }
  }

  function renderMarkdown(container, markdown) {
    container.textContent = "";
    var lines = String(markdown || "").replace(/\r\n/g, "\n").split("\n");
    var i = 0;
    while (i < lines.length) {
      var line = lines[i];
      if (/^```/.test(line.trim())) {
        var codeLines = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i].trim())) {
          codeLines.push(lines[i]);
          i++;
        }
        i++;
        var pre = document.createElement("pre");
        var codeEl = document.createElement("code");
        codeEl.textContent = codeLines.join("\n");
        pre.appendChild(codeEl);
        container.appendChild(pre);
        continue;
      }
      if (!line.trim()) {
        i++;
        continue;
      }
      if (line.includes("|") && /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(lines[i + 1] || "")) {
        var table = document.createElement("table");
        var thead = document.createElement("thead");
        var tbody = document.createElement("tbody");
        var first = i;
        while (i < lines.length && lines[i].includes("|")) {
          var tr = document.createElement("tr");
          lines[i].trim().replace(/^\||\|$/g, "").split("|").forEach(function (cell) {
            var cellEl = document.createElement(i === first ? "th" : "td");
            if (i === first) cellEl.setAttribute("scope", "col");
            appendInline(cellEl, cell.trim());
            tr.appendChild(cellEl);
          });
          if (i === first) {
            thead.appendChild(tr);
            i += 2;
          } else {
            tbody.appendChild(tr);
            i += 1;
          }
        }
        table.appendChild(thead);
        if (tbody.childNodes.length) table.appendChild(tbody);
        container.appendChild(table);
        continue;
      }
      var heading = line.match(/^(#{1,4})\s+(.+)$/);
      if (heading) {
        var tag = "h" + heading[1].length;
        var hEl = document.createElement(tag);
        appendInline(hEl, heading[2]);
        container.appendChild(hEl);
        i++;
        continue;
      }
      if (/^>\s?/.test(line)) {
        var bq = document.createElement("blockquote");
        appendInline(bq, line.replace(/^>\s?/, ""));
        container.appendChild(bq);
        i++;
        continue;
      }
      if (/^[-*]\s+/.test(line)) {
        var ul = document.createElement("ul");
        while (i < lines.length && /^[-*]\s+/.test(lines[i])) {
          var li = document.createElement("li");
          appendInline(li, lines[i].replace(/^[-*]\s+/, ""));
          ul.appendChild(li);
          i++;
        }
        container.appendChild(ul);
        continue;
      }
      if (/^\d+\.\s+/.test(line)) {
        var ol = document.createElement("ol");
        while (i < lines.length && /^\d+\.\s+/.test(lines[i])) {
          var oli = document.createElement("li");
          appendInline(oli, lines[i].replace(/^\d+\.\s+/, ""));
          ol.appendChild(oli);
          i++;
        }
        container.appendChild(ol);
        continue;
      }
      var p = document.createElement("p");
      var paraLines = [line];
      i++;
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^(```|#{1,4}\s|>\s?|[-*]\s|\d+\.\s)/.test(lines[i])
      ) {
        paraLines.push(lines[i]);
        i++;
      }
      appendInline(p, paraLines.join(" "));
      container.appendChild(p);
    }
  }

  // ---------------------------------------------------------------------------
  // Widget App State & Controller
  // ---------------------------------------------------------------------------
  var bootstrap = parseBootstrap();
  var isPreview = bootstrap.mode === "preview";
  var publicId = bootstrap.public_id || "";
  var apiBase = (bootstrap.api_base_url || window.location.origin).replace(/\/+$/, "");

  var state = {
    config: bootstrap.config || {},
    configVersion: bootstrap.config_version || 0,
    isOpen: isPreview ? true : Boolean(bootstrap.config && bootstrap.config.behavior && bootstrap.config.behavior.default_open),
    isExpanded: Boolean(bootstrap.config && bootstrap.config.layout && bootstrap.config.layout.default_expanded),
    isMobileFull: false,
    hostOrigin: "",
    sessionToken: null,
    messages: [],
    sending: false,
    errorBanner: "",
    lastFailedPrompt: "",
    citationsOpen: Object.create(null),
    feedback: Object.create(null),
    copiedId: "",
    menuOpenId: "",
    editingId: "",
    editingText: "",
    autoOpened: false,
  };
  var copiedTimer = null;

  if (isPreview) {
    var previewNow = new Date().toISOString();
    state.messages = [
      {
        id: "preview-u1",
        role: "user",
        content: "What topics can you help me with?",
        created_at: previewNow,
        sources: [],
      },
      {
        id: "preview-a1",
        role: "assistant",
        content:
          "I answer questions directly from your **connected knowledge base** with inline source citations.\n\n- Instant grounded answers\n- Multi-turn follow-up understanding\n- Safe Markdown & code formatting",
        created_at: previewNow,
        mode: "answers",
        sources: [
          { source: "Getting Started Guide.pdf", ordinal: 2, page: "3", snippet: "Connect your documents and publish your widget to embed instant answers on any website." },
        ],
      },
    ];
  }

  var root = document.getElementById("rag-widget-root");
  var messagesEl = null;
  var srStatusEl = null;
  var textareaEl = null;
  var sendBtnEl = null;
  var panelEl = null;
  var stickToBottom = true;
  var autoOpenTimer = null;

  function announceStatus(text) {
    if (srStatusEl) {
      srStatusEl.textContent = "";
      if (text) srStatusEl.textContent = String(text);
    }
  }

  function cfgAppearance() {
    return (state.config && state.config.appearance) || {};
  }
  function cfgLayout() {
    return (state.config && state.config.layout) || {};
  }
  function cfgBehavior() {
    return (state.config && state.config.behavior) || {};
  }

  function postToParent(payload) {
    if (isPreview) return;
    if (!window.parent || window.parent === window) return;
    var target = state.hostOrigin || "*";
    if (payload.type !== "ready" && !state.hostOrigin) return;
    try {
      window.parent.postMessage(
        Object.assign({ source: "rag-studio-widget", publicId: publicId }, payload),
        target
      );
    } catch (_) {}
  }

  function syncParentState() {
    var layout = cfgLayout();
    var beh = cfgBehavior();
    postToParent({
      type: "state",
      isOpen: state.isOpen,
      isExpanded: state.isExpanded,
      showLauncher: beh.show_launcher !== false,
      layout: layout,
    });
  }

  function applyThemeVars() {
    var a = cfgAppearance();
    var l = cfgLayout();
    var s = document.documentElement.style;
    var isDark = a.theme === "dark";
    var fontStack = a.font_stack || '"Space Grotesk", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif';
    var defaultPrimary = isDark ? "#b8f2c2" : "#243e36";
    var defaultSecondary = isDark ? "#a2dfb0" : "#36584b";
    var defaultLauncherBg = isDark ? "#b8f2c2" : "#243e36";
    var defaultHeaderBg = isDark ? "#1d332a" : "#243e36";
    var defaultUserBg = isDark ? "#2b493d" : "#e3f2e5";
    var defaultUserFg = isDark ? "#f4f3e8" : "#243e36";
    var defaultBotBg = isDark ? "#243e36" : "#e8eee7";
    var defaultBotFg = isDark ? "#f4f3e8" : "#243e36";
    var defaultChatBg = isDark ? "#162921" : "#f4f3e8";
    var defaultInputBg = isDark ? "#1d332a" : "#ffffff";
    var defaultInputFg = isDark ? "#f4f3e8" : "#243e36";
    var defaultInputBorder = isDark ? "#78a18b" : "#78897e";

    var primary = safeHex(a.primary_color, defaultPrimary);
    var launcherBg = safeHex(a.launcher_bg_color, defaultLauncherBg);
    var headerBg = safeHex(a.header_bg_color, defaultHeaderBg);
    var userBg = safeHex(a.user_message_bg_color, defaultUserBg);

    s.setProperty("--wgt-font", fontStack);
    s.setProperty("--wgt-primary", primary);
    s.setProperty("--wgt-primary-fg", pickOnColor(primary));
    s.setProperty("--wgt-secondary", safeHex(a.secondary_color, defaultSecondary));
    s.setProperty("--wgt-launcher-bg", launcherBg);
    s.setProperty("--wgt-launcher-fg", safeHex(a.launcher_icon_color, pickOnColor(launcherBg)));
    s.setProperty("--wgt-launcher-size", clamp(l.launcher_size, 44, 80, 58) + "px");
    s.setProperty("--wgt-header-bg", headerBg);
    s.setProperty("--wgt-header-fg", safeHex(a.header_text_color, pickOnColor(headerBg)));
    s.setProperty("--wgt-user-bg", userBg);
    s.setProperty("--wgt-user-fg", safeHex(a.user_message_text_color, a.user_message_bg_color ? pickOnColor(userBg) : defaultUserFg));
    s.setProperty("--wgt-bot-bg", safeHex(a.assistant_message_bg_color, defaultBotBg));
    s.setProperty("--wgt-bot-fg", safeHex(a.assistant_message_text_color, defaultBotFg));
    s.setProperty("--wgt-chat-bg", safeHex(a.chat_bg_color, defaultChatBg));
    s.setProperty("--wgt-input-bg", safeHex(a.input_bg_color, defaultInputBg));
    s.setProperty("--wgt-input-fg", safeHex(a.input_text_color, defaultInputFg));
    s.setProperty("--wgt-input-border", safeHex(a.input_border_color, defaultInputBorder));
    var radius = clamp(a.border_radius, 0, 28, 16);
    s.setProperty("--wgt-radius", radius + "px");
    s.setProperty("--wgt-radius-inner", Math.min(18, Math.round(radius * 0.75)) + "px");
    s.setProperty("--wgt-radius-btn", Math.min(12, Math.round(radius * 0.56)) + "px");
    s.setProperty("--wgt-radius-bubble", Math.min(20, Math.round(radius * 0.875)) + "px");

    document.documentElement.classList.toggle("theme-dark", isDark);
    root.classList.toggle("theme-dark", isDark);
    root.classList.toggle("pos-left", l.position === "bottom-left");
    // Rely on host viewport width sent by loader.js; iframe innerWidth is always <= 640px on desktop.
    var isMobileFull = !isPreview && state.isOpen && l.mobile_fullscreen !== false && Boolean(state.isMobileFull);
    document.body.classList.toggle("is-mobile-full", isMobileFull);
    if (panelEl) panelEl.setAttribute("aria-modal", isMobileFull ? "true" : "false");
  }

  function scheduleAutoOpen() {
    if (isPreview || state.autoOpened) return;
    if (autoOpenTimer) {
      clearTimeout(autoOpenTimer);
      autoOpenTimer = null;
    }
    var beh = cfgBehavior();
    if (!state.isOpen && beh.auto_open_enabled) {
      var delayMs = clamp(beh.auto_open_delay_sec, 1, 120, 5) * 1000;
      autoOpenTimer = setTimeout(function () {
        if (!state.isOpen && !state.autoOpened) {
          state.autoOpened = true;
          setOpen(true);
        }
      }, delayMs);
    }
  }

  function setOpen(nextOpen) {
    state.isOpen = Boolean(nextOpen);
    if (autoOpenTimer) {
      clearTimeout(autoOpenTimer);
      autoOpenTimer = null;
    }
    applyThemeVars();
    render();
    syncParentState();
    if (state.isOpen && textareaEl && !isPreview) {
      textareaEl.focus();
    } else if (!state.isOpen) {
      var launcher = document.querySelector(".wgt-launcher");
      if (launcher) launcher.focus();
    }
  }

  function formatDayDivider(rawTs) {
    if (!rawTs) return { key: "", label: "" };
    var d = new Date(rawTs);
    if (isNaN(d.getTime())) {
      d = new Date(String(rawTs).replace(" ", "T").replace(" UTC", "Z"));
    }
    if (isNaN(d.getTime())) return { key: "", label: "" };

    var now = new Date();
    var startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    var startMsg = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    var diffDays = Math.round((startMsg - startToday) / 86400000);
    var dayLabel;
    if (diffDays === 0) dayLabel = "Today";
    else if (diffDays === -1) dayLabel = "Yesterday";
    else if (diffDays === 1) dayLabel = "Tomorrow";
    else if (d.getFullYear() === now.getFullYear()) {
      dayLabel = d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
    } else {
      dayLabel = d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
    }
    var h = d.getHours();
    var m = d.getMinutes();
    var ampm = h < 12 ? "AM" : "PM";
    var h12 = h % 12 || 12;
    var timeLabel = h12 + ":" + (m < 10 ? "0" + m : m) + " " + ampm;
    var key = d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate();
    return { key: key, label: dayLabel + " " + timeLabel };
  }

  function copyWithFeedback(msgId, text) {
    var repaint = function () {
      if (msgId === "__conv__") render();
      else renderMessages();
    };
    var done = function () {
      state.copiedId = msgId;
      if (copiedTimer) clearTimeout(copiedTimer);
      repaint();
      copiedTimer = setTimeout(function () {
        if (state.copiedId === msgId) {
          state.copiedId = "";
          repaint();
        }
      }, 1800);
    };
    function failed() {
      state.errorBanner = "Copy failed. Select the text and copy it manually.";
      renderMessages();
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(String(text || "")).then(done).catch(failed);
    } else {
      try {
        var ta = document.createElement("textarea");
        ta.value = String(text || "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        if (document.execCommand("copy")) done();
        else failed();
      } catch (_) { failed(); }
      finally { if (ta) ta.remove(); }
    }
  }

  document.addEventListener("click", function (ev) {
    if (!state.menuOpenId) return;
    if (ev.target && ev.target.closest && ev.target.closest(".wgt-more-wrap")) return;
    state.menuOpenId = "";
    renderMessages();
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && state.menuOpenId) {
      ev.preventDefault();
      state.menuOpenId = "";
      renderMessages();
    }
  });

  function renderAssets(msg) {
    var a = cfgAppearance();
    if (a.show_images === false || !Array.isArray(msg.assets) || !msg.assets.length) return null;
    var wrap = document.createElement("div");
    wrap.className = "wgt-assets";
    var rendered = 0;
    for (var idx = 0; idx < msg.assets.length; idx++) {
      var asset = msg.assets[idx];
      if (!asset || typeof asset !== "object" || asset.unavailable) continue;
      var imgUrl = safeUrl(asset.url || asset.image_url || "");
      if (!imgUrl) continue;
      var card = document.createElement("a");
      card.className = "wgt-asset-card";
      card.href = imgUrl;
      card.target = "_blank";
      card.rel = "noopener noreferrer";
      var img = document.createElement("img");
      img.className = "wgt-asset-img";
      img.src = imgUrl;
      img.alt = String(asset.title || "Document visual");
      img.loading = "lazy";
      card.appendChild(img);
      var capText = String(asset.title || "Document visual");
      var pg = asset.page || asset.page_number;
      if (pg) capText += " (p. " + pg + ")";
      var cap = document.createElement("div");
      cap.className = "wgt-asset-caption";
      cap.textContent = capText;
      card.appendChild(cap);
      wrap.appendChild(card);
      rendered++;
    }
    return rendered ? wrap : null;
  }

  function formatConversationTxt() {
    var lines = [];
    var a = cfgAppearance();
    var beh = cfgBehavior();
    if (beh.show_welcome_message !== false && a.welcome_message) {
      lines.push("Assistant:\n" + String(a.welcome_message).trim());
    }
    for (var i = 0; i < state.messages.length; i++) {
      var m = state.messages[i];
      if (!m || m.pending || m.error) continue;
      var body = String(m.content || "").trim();
      if (!body) continue;
      var label = m.role === "user" ? "User:" : "Assistant:";
      lines.push(label + "\n" + body);
    }
    return lines.join("\n\n");
  }

  function copyConversationTxt() {
    var txt = formatConversationTxt();
    if (!txt) return;
    copyWithFeedback("__conv__", txt);
  }

  function renderCitations(msg) {
    var a = cfgAppearance();
    if (a.show_citations === false || !msg.sources || !msg.sources.length) return null;
    if (!state.citationsOpen[msg.id]) return null;
    var wrap = document.createElement("div");
    wrap.className = "wgt-citations";
    var list = document.createElement("div");
    list.className = "wgt-cite-list";
    for (var i = 0; i < msg.sources.length; i++) {
      var src = msg.sources[i];
      var item = document.createElement("div");
      item.className = "wgt-cite-item";
      var name = document.createElement("div");
      name.className = "wgt-cite-name";
      name.textContent = (src.source || "Document") + (src.page ? " · p. " + src.page : "");
      item.appendChild(name);
      if (src.snippet) {
        var snip = document.createElement("div");
        snip.className = "wgt-cite-snippet";
        snip.textContent = src.snippet;
        item.appendChild(snip);
      }
      list.appendChild(item);
    }
    wrap.appendChild(list);
    return wrap;
  }

  function renderDayDivider(label) {
    var div = document.createElement("div");
    div.className = "wgt-day-divider";
    var leftLine = document.createElement("span");
    leftLine.className = "wgt-day-line wgt-day-line-left";
    var txt = document.createElement("span");
    txt.className = "wgt-day-label";
    txt.textContent = label;
    var rightLine = document.createElement("span");
    rightLine.className = "wgt-day-line wgt-day-line-right";
    div.appendChild(leftLine);
    div.appendChild(txt);
    div.appendChild(rightLine);
    return div;
  }

  function renderUserActions(msg) {
    var bar = document.createElement("div");
    bar.className = "wgt-actions wgt-actions-user";
    var isCopied = state.copiedId === msg.id;

    var copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "wgt-act-btn" + (isCopied ? " is-copied" : "");
    copyBtn.title = isCopied ? "Copied" : "Copy question";
    copyBtn.setAttribute("aria-label", copyBtn.title);
    copyBtn.appendChild(createSvg(isCopied ? ICONS.checkCheck : ICONS.copy, 13));
    copyBtn.addEventListener("click", function () { copyWithFeedback(msg.id, msg.content); });
    bar.appendChild(copyBtn);

    var editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "wgt-act-btn";
    editBtn.title = "Edit as new question";
    editBtn.setAttribute("aria-label", "Edit as new question");
    editBtn.appendChild(createSvg(ICONS.pencil, 13));
    editBtn.addEventListener("click", function () {
      state.editingId = msg.id;
      state.editingText = msg.content || "";
      renderMessages();
    });
    bar.appendChild(editBtn);

    return bar;
  }

  function renderAssistantActions(msg, msgIdx, formattedTime) {
    var bar = document.createElement("div");
    bar.className = "wgt-actions wgt-actions-assistant";
    var isCopied = state.copiedId === msg.id;
    var fb = state.feedback[msg.id] || "";

    var copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "wgt-act-btn" + (isCopied ? " is-copied" : "");
    copyBtn.title = isCopied ? "Copied" : "Copy answer";
    copyBtn.setAttribute("aria-label", copyBtn.title);
    copyBtn.appendChild(createSvg(isCopied ? ICONS.checkCheck : ICONS.copy, 13));
    copyBtn.addEventListener("click", function () { copyWithFeedback(msg.id, msg.content); });
    bar.appendChild(copyBtn);

    var upBtn = document.createElement("button");
    upBtn.type = "button";
    upBtn.className = "wgt-act-btn" + (fb === "up" ? " is-up" : "");
    upBtn.title = "Helpful";
    upBtn.setAttribute("aria-label", "Helpful");
    upBtn.setAttribute("aria-pressed", fb === "up" ? "true" : "false");
    upBtn.appendChild(createSvg(ICONS.thumbsUp, 13));
    upBtn.addEventListener("click", function () {
      state.feedback[msg.id] = state.feedback[msg.id] === "up" ? "" : "up";
      renderMessages();
    });
    bar.appendChild(upBtn);

    var downBtn = document.createElement("button");
    downBtn.type = "button";
    downBtn.className = "wgt-act-btn" + (fb === "down" ? " is-down" : "");
    downBtn.title = "Needs improvement";
    downBtn.setAttribute("aria-label", "Needs improvement");
    downBtn.setAttribute("aria-pressed", fb === "down" ? "true" : "false");
    downBtn.appendChild(createSvg(ICONS.thumbsDown, 13));
    downBtn.addEventListener("click", function () {
      state.feedback[msg.id] = state.feedback[msg.id] === "down" ? "" : "down";
      renderMessages();
    });
    bar.appendChild(downBtn);

    var moreWrap = document.createElement("div");
    moreWrap.className = "wgt-more-wrap";
    var isOpen = state.menuOpenId === msg.id;

    var moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "wgt-act-btn" + (isOpen ? " is-active" : "");
    moreBtn.title = "More actions";
    moreBtn.setAttribute("aria-label", "More actions");
    moreBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
    moreBtn.appendChild(createSvg(ICONS.ellipsis, 14));
    moreBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      state.menuOpenId = isOpen ? "" : msg.id;
      renderMessages();
    });
    moreWrap.appendChild(moreBtn);

    if (isOpen) {
      var menu = document.createElement("div");
      menu.className = "wgt-more-menu";
      menu.setAttribute("role", "menu");

      var meta = document.createElement("div");
      meta.className = "wgt-menu-meta";

      var modeRow = document.createElement("div");
      modeRow.className = "wgt-menu-row";
      var modeLbl = document.createElement("span");
      modeLbl.className = "wgt-menu-key";
      modeLbl.textContent = "Mode";
      var modeBadge = document.createElement("span");
      modeBadge.className = "wgt-menu-badge";
      modeBadge.textContent = msg.mode === "retrieve" ? "Source Search" : "Smart Answer";
      modeRow.appendChild(modeLbl);
      modeRow.appendChild(modeBadge);
      meta.appendChild(modeRow);

      if (formattedTime) {
        var timeRow = document.createElement("div");
        timeRow.className = "wgt-menu-row";
        var timeLbl = document.createElement("span");
        timeLbl.className = "wgt-menu-key";
        timeLbl.textContent = "Time";
        var timeVal = document.createElement("span");
        timeVal.className = "wgt-menu-val";
        timeVal.textContent = formattedTime;
        timeRow.appendChild(timeLbl);
        timeRow.appendChild(timeVal);
        meta.appendChild(timeRow);
      }
      menu.appendChild(meta);

      var sep = document.createElement("div");
      sep.className = "wgt-menu-sep";
      menu.appendChild(sep);

      var retryItem = document.createElement("button");
      retryItem.type = "button";
      retryItem.className = "wgt-menu-item";
      retryItem.disabled = state.sending || isPreview || !!(textareaEl && textareaEl.value.trim());
      retryItem.appendChild(createSvg(ICONS.refresh, 13));
      retryItem.appendChild(document.createTextNode("Reuse question"));
      retryItem.addEventListener("click", function () {
        state.menuOpenId = "";
        var q = "";
        for (var j = msgIdx - 1; j >= 0; j--) {
          if (state.messages[j].role === "user") { q = state.messages[j].content; break; }
        }
        if (!q || isPreview) { renderMessages(); return; }
        renderMessages();
        if (textareaEl && !textareaEl.value.trim()) {
          textareaEl.value = q;
          textareaEl.dispatchEvent(new Event("input"));
        }
        if (textareaEl) textareaEl.focus();
      });
      menu.appendChild(retryItem);

      var a = cfgAppearance();
      if (a.show_citations !== false && msg.sources && msg.sources.length) {
        var citeItem = document.createElement("button");
        citeItem.type = "button";
        citeItem.className = "wgt-menu-item";
        var cOpen = Boolean(state.citationsOpen[msg.id]);
        var n = msg.sources.length;
        citeItem.appendChild(createSvg(ICONS.bookOpen, 13));
        citeItem.appendChild(document.createTextNode(cOpen ? "Hide " + n + (n === 1 ? " source" : " sources") : n + (n === 1 ? " source" : " sources")));
        citeItem.addEventListener("click", function () {
          state.menuOpenId = "";
          state.citationsOpen[msg.id] = !cOpen;
          renderMessages();
        });
        menu.appendChild(citeItem);
      }
      moreWrap.appendChild(menu);
    }

    bar.appendChild(moreWrap);
    return bar;
  }

  function renderMessages() {
    if (!messagesEl) return;
    var a = cfgAppearance();
    var beh = cfgBehavior();
    messagesEl.textContent = "";

    if (state.errorBanner) {
      var banner = document.createElement("div");
      banner.className = "wgt-status-banner";
      banner.setAttribute("role", "alert");
      banner.textContent = state.errorBanner;
      messagesEl.appendChild(banner);
    }

    // Welcome message
    if (beh.show_welcome_message !== false && a.welcome_message) {
      var wWrap = document.createElement("div");
      wWrap.className = "wgt-msg wgt-msg-assistant";
      var wBubble = document.createElement("div");
      wBubble.className = "wgt-bubble";
      renderMarkdown(wBubble, a.welcome_message);
      wWrap.appendChild(wBubble);
      messagesEl.appendChild(wWrap);
    }

    var hasUserMessage = state.messages.some(function (m) { return m.role === "user"; });
    var lastDayKey = "";

    for (var i = 0; i < state.messages.length; i++) {
      var msg = state.messages[i];
      var divInfo = formatDayDivider(msg.created_at);
      if (divInfo.key && divInfo.key !== lastDayKey) {
        messagesEl.appendChild(renderDayDivider(divInfo.label));
        lastDayKey = divInfo.key;
      }

      var row = document.createElement("div");
      row.className = "wgt-msg " + (msg.role === "user" ? "wgt-msg-user" : "wgt-msg-assistant") + (msg.error ? " wgt-msg-error" : "");
      if (msg.error) row.setAttribute("role", "alert");

      if (msg.role === "user" && state.editingId === msg.id) {
        var edBox = document.createElement("div");
        edBox.className = "wgt-edit-box";
        var edTa = document.createElement("textarea");
        edTa.className = "wgt-edit-ta";
        edTa.setAttribute("aria-label", "Edit message");
        edTa.rows = 3;
        edTa.value = state.editingText;
        edTa.addEventListener("input", function (ev) { state.editingText = ev.target.value; });
        var edBtns = document.createElement("div");
        edBtns.className = "wgt-edit-btns";
        var cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "wgt-retry-btn";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", function () {
          state.editingId = "";
          state.editingText = "";
          renderMessages();
        });
        var saveBtn = document.createElement("button");
        saveBtn.type = "button";
        saveBtn.className = "wgt-edit-save-btn";
        saveBtn.textContent = isPreview ? "Save" : "Send as new question";
        saveBtn.disabled = state.sending;
        (function (idx, mid) {
          saveBtn.addEventListener("click", function () {
            var nextText = String(state.editingText || "").trim();
            if (!nextText) return;
            state.editingId = "";
            state.editingText = "";
            if (isPreview) {
              state.messages[idx].content = nextText;
              renderMessages();
              return;
            }
            submitMessage(nextText);
          });
        })(i, msg.id);
        edBtns.appendChild(cancelBtn);
        edBtns.appendChild(saveBtn);
        edBox.appendChild(edTa);
        edBox.appendChild(edBtns);
        row.appendChild(edBox);
        messagesEl.appendChild(row);
        continue;
      }

      var bubble = document.createElement("div");
      bubble.className = "wgt-bubble";

      if (msg.pending && !msg.content) {
        var thinking = document.createElement("div");
        thinking.className = "wgt-thinking-row";
        thinking.setAttribute("role", "status");
        thinking.setAttribute("aria-live", "polite");
        thinking.appendChild(createTurnLoader(24));
        var lbl = document.createElement("span");
        lbl.className = "wgt-thinking-label";
        lbl.textContent = "Preparing your answer…";
        thinking.appendChild(lbl);
        bubble.appendChild(thinking);
      } else if (msg.error && !msg.content) {
        bubble.textContent = msg.error;
      } else if (msg.role === "user") {
        bubble.textContent = msg.content;
      } else {
        renderMarkdown(bubble, msg.content);
      }

      row.appendChild(bubble);

      var assetsEl = renderAssets(msg);
      if (assetsEl) row.appendChild(assetsEl);

      var cites = renderCitations(msg);
      if (cites) row.appendChild(cites);

      if (a.show_message_actions !== false && !msg.pending && !msg.error) {
        if (msg.role === "user") {
          row.appendChild(renderUserActions(msg));
        } else if (msg.content) {
          row.appendChild(renderAssistantActions(msg, i, divInfo.label));
        }
      }

      if (msg.error && state.lastFailedPrompt && i === state.messages.length - 1 && !isPreview) {
        var retry = document.createElement("button");
        retry.type = "button";
        retry.className = "wgt-retry-btn";
        retry.textContent = "Retry";
        retry.addEventListener("click", function () {
          var q = state.lastFailedPrompt;
          var msgs = state.messages.slice(0, -1);
          if (msgs.length && msgs[msgs.length - 1].role === "user" && msgs[msgs.length - 1].content === q) {
            msgs = msgs.slice(0, -1);
          }
          state.messages = msgs;
          submitMessage(q);
        });
        row.appendChild(retry);
      }
      messagesEl.appendChild(row);
    }

    // Conversation starters (when empty or preview)
    var starters = Array.isArray(a.suggested_starters) ? a.suggested_starters : [];
    if (starters.length && (!hasUserMessage || isPreview)) {
      var sWrap = document.createElement("div");
      sWrap.className = "wgt-starters";
      for (var s = 0; s < starters.length; s++) {
        (function (label) {
          var btn = document.createElement("button");
          btn.type = "button";
          btn.className = "wgt-starter-btn";
          btn.textContent = label;
          btn.addEventListener("click", function () {
            if (isPreview) {
              var pNow = new Date().toISOString();
              state.messages.push({ id: "pu-" + Date.now(), role: "user", content: label, created_at: pNow, sources: [] });
              state.messages.push({
                id: "pa-" + Date.now(),
                role: "assistant",
                content: "This is a **live preview**. Publish your widget to answer using your real RAG knowledge base.",
                created_at: pNow,
                mode: "answers",
                sources: [],
              });
              renderMessages();
              return;
            }
            submitMessage(label);
          });
          sWrap.appendChild(btn);
        })(starters[s]);
      }
      messagesEl.appendChild(sWrap);
    }

    if (stickToBottom) {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  }

  function render() {
    applyThemeVars();
    root.textContent = "";
    var a = cfgAppearance();
    var beh = cfgBehavior();

    if (!state.isOpen) {
      if (beh.show_launcher === false && !isPreview) return;
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "wgt-launcher";
      btn.setAttribute("aria-label", "Open " + (a.display_name || "chat assistant"));
      var iconKey = a.launcher_icon || "turn";
      btn.appendChild(createSvg(ICONS[iconKey] || ICONS.turn, null, iconKey === "turn" || !ICONS[iconKey] ? "0 0 100 100" : "0 0 24 24"));
      btn.addEventListener("click", function () {
        setOpen(true);
      });
      root.appendChild(btn);
      return;
    }

    var panel = document.createElement("div");
    panelEl = panel;
    panel.className = "wgt-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-labelledby", "wgt-panel-title");
    panel.setAttribute("aria-modal", document.body.classList.contains("is-mobile-full") ? "true" : "false");

    // Header
    var header = document.createElement("div");
    header.className = "wgt-header";
    var brand = document.createElement("div");
    brand.className = "wgt-header-brand";

    var avatar = document.createElement("div");
    avatar.className = "wgt-avatar";
    var imgUrl = safeUrl(a.avatar_url || a.logo_url);
    if (imgUrl) {
      var img = document.createElement("img");
      img.src = imgUrl;
      img.alt = "";
      img.addEventListener("error", function () {
        avatar.textContent = "";
        avatar.appendChild(createSvg(ICONS.turn, null, "0 0 100 100"));
      });
      avatar.appendChild(img);
    } else {
      avatar.appendChild(createSvg(ICONS.turn, null, "0 0 100 100"));
    }
    brand.appendChild(avatar);

    var tw = document.createElement("div");
    tw.className = "wgt-title-wrap";
    var titleEl = document.createElement("h2");
    titleEl.id = "wgt-panel-title";
    titleEl.className = "wgt-title";
    titleEl.textContent = a.display_name || "Assistant";
    titleEl.title = titleEl.textContent;
    tw.appendChild(titleEl);
    if (a.subtitle) {
      var subEl = document.createElement("div");
      subEl.className = "wgt-subtitle";
      subEl.textContent = a.subtitle;
      subEl.title = subEl.textContent;
      tw.appendChild(subEl);
    }
    brand.appendChild(tw);
    header.appendChild(brand);

    var actions = document.createElement("div");
    actions.className = "wgt-header-actions";

    var copyConvBtn = document.createElement("button");
    copyConvBtn.type = "button";
    copyConvBtn.className = "wgt-icon-btn";
    var convCopied = state.copiedId === "__conv__";
    copyConvBtn.title = convCopied ? "Conversation copied" : "Copy conversation (.txt)";
    copyConvBtn.setAttribute("aria-label", copyConvBtn.title);
    copyConvBtn.appendChild(createSvg(convCopied ? ICONS.checkCheck : ICONS.copy, 15));
    copyConvBtn.addEventListener("click", copyConversationTxt);
    actions.appendChild(copyConvBtn);

    if (!isPreview) {
      var resetBtn = document.createElement("button");
      resetBtn.type = "button";
      resetBtn.className = "wgt-icon-btn";
      resetBtn.title = "New conversation";
      resetBtn.setAttribute("aria-label", "Start new conversation");
      resetBtn.appendChild(createSvg(ICONS.refresh, 16));
      resetBtn.addEventListener("click", resetConversation);
      actions.appendChild(resetBtn);

      var expandBtn = document.createElement("button");
      expandBtn.type = "button";
      expandBtn.className = "wgt-icon-btn";
      expandBtn.title = state.isExpanded ? "Collapse window" : "Expand window";
      expandBtn.setAttribute("aria-label", expandBtn.title);
      expandBtn.appendChild(createSvg(state.isExpanded ? ICONS.shrink : ICONS.expand, 15));
      expandBtn.addEventListener("click", function () {
        state.isExpanded = !state.isExpanded;
        syncParentState();
        render();
      });
      actions.appendChild(expandBtn);
    }

    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "wgt-icon-btn";
    closeBtn.title = "Close chat";
    closeBtn.setAttribute("aria-label", "Close chat");
    closeBtn.appendChild(createSvg(ICONS.close, 17));
    closeBtn.addEventListener("click", function () {
      if (isPreview) {
        state.isOpen = false;
        render();
        return;
      }
      setOpen(false);
    });
    actions.appendChild(closeBtn);
    header.appendChild(actions);
    panel.appendChild(header);

    if (isPreview) {
      var previewBar = document.createElement("div");
      previewBar.className = "wgt-preview-banner";
      previewBar.textContent = "LIVE DRAFT PREVIEW · Not yet visible to visitors";
      panel.appendChild(previewBar);
    }

    // Messages (announce completions via srStatusEl instead of spamming every 80ms streamed chunk)
    messagesEl = document.createElement("div");
    messagesEl.className = "wgt-messages";
    messagesEl.setAttribute("role", "log");
    messagesEl.setAttribute("aria-label", "Conversation messages");
    messagesEl.addEventListener("scroll", function () {
      var gap = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight;
      stickToBottom = gap < 48;
    });
    panel.appendChild(messagesEl);

    srStatusEl = document.createElement("div");
    srStatusEl.className = "wgt-sr-only";
    srStatusEl.setAttribute("aria-live", "polite");
    srStatusEl.setAttribute("aria-atomic", "true");
    panel.appendChild(srStatusEl);

    // Footer composer
    var footer = document.createElement("div");
    footer.className = "wgt-footer";
    var composer = document.createElement("div");
    composer.className = "wgt-composer";

    textareaEl = document.createElement("textarea");
    textareaEl.className = "wgt-textarea";
    textareaEl.rows = 1;
    textareaEl.maxLength = 4000;
    textareaEl.placeholder = a.input_placeholder || "Ask a question…";
    textareaEl.setAttribute("aria-label", a.input_placeholder || "Message input");
    textareaEl.addEventListener("input", function () {
      textareaEl.style.height = "auto";
      textareaEl.style.height = Math.min(110, textareaEl.scrollHeight) + "px";
      if (sendBtnEl) sendBtnEl.disabled = state.sending || !textareaEl.value.trim();
    });
    textareaEl.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        var val = textareaEl.value.trim();
        if (val && !state.sending) {
          textareaEl.value = "";
          textareaEl.style.height = "auto";
          submitMessage(val);
        }
      }
    });
    composer.appendChild(textareaEl);

    sendBtnEl = document.createElement("button");
    sendBtnEl.type = "button";
    sendBtnEl.className = "wgt-send-btn";
    sendBtnEl.setAttribute("aria-label", "Send message");
    sendBtnEl.disabled = state.sending || !textareaEl.value.trim();
    sendBtnEl.appendChild(createSvg(ICONS.send, 15));
    sendBtnEl.addEventListener("click", function () {
      var val = (textareaEl.value || "").trim();
      if (val && !state.sending) {
        textareaEl.value = "";
        textareaEl.style.height = "auto";
        submitMessage(val);
      }
    });
    composer.appendChild(sendBtnEl);
    footer.appendChild(composer);

    if (a.show_branding !== false && a.branding_text) {
      var brandFoot = document.createElement("div");
      brandFoot.className = "wgt-branding";
      brandFoot.textContent = a.branding_text;
      footer.appendChild(brandFoot);
    }

    panel.appendChild(footer);
    root.appendChild(panel);
    renderMessages();
  }

  // ---------------------------------------------------------------------------
  // Session & RAG Messaging (Live Mode)
  // ---------------------------------------------------------------------------
  function saveToken(token) {
    state.sessionToken = token;
    var mode = cfgBehavior().persistence || "memory";
    if (mode === "memory") return;
    postToParent({ type: "storage-set", token: token, persistence: mode });
  }

  function clearToken() {
    state.sessionToken = null;
    postToParent({ type: "storage-clear" });
  }

  function ensureSession() {
    if (state.sessionToken) return Promise.resolve(state.sessionToken);
    if (!state.hostOrigin) {
      return Promise.reject(new Error("Embedding origin was not verified."));
    }
    return fetch(apiBase + "/v1/widget/public/" + encodeURIComponent(publicId) + "/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parent_origin: state.hostOrigin }),
    }).then(function (resp) {
      if (!resp.ok) {
        return resp.json().catch(function () { return {}; }).then(function (d) {
          var err = new Error(d.detail || "Unable to initialize chat session.");
          err.status = resp.status;
          throw err;
        });
      }
      return resp.json();
    }).then(function (data) {
      if (data.config) {
        state.config = data.config;
        state.configVersion = data.config_version || state.configVersion;
        applyThemeVars();
      }
      saveToken(data.session_token);
      return data.session_token;
    });
  }

  function hydrateExistingSession(token) {
    state.sessionToken = token;
    fetch(apiBase + "/v1/widget/sessions/current", {
      method: "GET",
      headers: { "X-Widget-Session": token },
    }).then(function (resp) {
      if (resp.status === 401) {
        clearToken();
        return null;
      }
      if (!resp.ok) {
        return resp.json().catch(function () { return {}; }).then(function (d) {
          state.errorBanner = d.detail || "This widget is currently unavailable.";
          renderMessages();
          return null;
        });
      }
      return resp.json();
    }).then(function (data) {
      if (!data) return;
      if (data.config) {
        state.config = data.config;
        state.configVersion = data.config_version || state.configVersion;
      }
      if (Array.isArray(data.messages)) {
        state.messages = data.messages;
      }
      render();
      syncParentState();
    }).catch(function () {});
  }

  function resetConversation() {
    if (isPreview || state.sending) return;
    if (!state.sessionToken) {
      state.messages = [];
      state.errorBanner = "";
      renderMessages();
      return;
    }
    fetch(apiBase + "/v1/widget/sessions/current/reset", {
      method: "POST",
      headers: { "X-Widget-Session": state.sessionToken },
    }).then(function (resp) {
      if (resp.status === 401) clearToken();
      state.messages = [];
      state.errorBanner = "";
      state.citationsOpen = Object.create(null);
      renderMessages();
    }).catch(function () {
      state.errorBanner = "Could not reset conversation. Please try again.";
      renderMessages();
    });
  }

  function submitMessage(text) {
    if (isPreview) {
      var pvNow = new Date().toISOString();
      state.messages.push({ id: "pu-" + Date.now(), role: "user", content: text, created_at: pvNow, sources: [] });
      state.messages.push({
        id: "pa-" + Date.now(),
        role: "assistant",
        content: "Live preview reply: once published, questions are answered directly from your linked documents.",
        created_at: pvNow,
        mode: "answers",
        sources: [],
      });
      renderMessages();
      return;
    }

    state.sending = true;
    state.errorBanner = "";
    state.lastFailedPrompt = "";
    stickToBottom = true;
    if (sendBtnEl) sendBtnEl.disabled = true;

    var nowIso = new Date().toISOString();
    state.messages.push({ id: "u-" + Date.now(), role: "user", content: text, created_at: nowIso, sources: [] });
    var botMsg = { id: "a-" + Date.now(), role: "assistant", content: "", created_at: nowIso, mode: "answers", sources: [], pending: true };
    state.messages.push(botMsg);
    renderMessages();

    var useStream = cfgBehavior().enable_streaming !== false;
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    var timeoutId = controller
      ? setTimeout(function () {
          try { controller.abort(); } catch (_) {}
        }, 120000)
      : null;

    ensureSession().then(function (token) {
      var fetchOpts = {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Widget-Session": token,
          "Accept": useStream ? "text/event-stream" : "application/json",
        },
        body: JSON.stringify({ message: text, stream: useStream }),
      };
      if (controller) fetchOpts.signal = controller.signal;
      return fetch(apiBase + "/v1/widget/sessions/current/messages", fetchOpts).then(function (resp) {
        if (resp.status === 401) {
          clearToken();
          throw new Error("Your session expired. Click Retry to start a new chat.");
        }
        if (!resp.ok) {
          return resp.json().catch(function () { return {}; }).then(function (d) {
            throw new Error(d.detail || "Unable to get a response right now.");
          });
        }
        var ctype = (resp.headers.get("content-type") || "").toLowerCase();
        if (ctype.indexOf("text/event-stream") !== -1 && resp.body && resp.body.getReader) {
          return readSseStream(resp.body.getReader(), botMsg);
        }
        return resp.json().then(function (data) {
          botMsg.pending = false;
          botMsg.id = data.id || botMsg.id;
          botMsg.content = data.answer || "";
          botMsg.sources = data.sources || [];
          botMsg.assets = data.assets || [];
        });
      });
    }).catch(function (err) {
      botMsg.pending = false;
      botMsg.error = (err && err.name === "AbortError")
        ? "Request timed out. Please retry."
        : (err && err.message ? err.message : "Network error. Please retry.");
      botMsg.content = "";
    }).finally(function () {
      if (botMsg.error) state.lastFailedPrompt = text;
      if (timeoutId) clearTimeout(timeoutId);
      state.sending = false;
      if (sendBtnEl) sendBtnEl.disabled = !textareaEl || !textareaEl.value.trim();
      renderMessages();
      if (botMsg.error) announceStatus(botMsg.error);
      else if (botMsg.content) announceStatus("Assistant replied.");
    });
  }

  function readSseStream(reader, botMsg) {
    var decoder = new TextDecoder();
    var buffer = "";
    var updateTimer;
    var completed = false;

    function scheduleBubbleUpdate() {
      if (updateTimer) return;
      updateTimer = setTimeout(function () {
        updateTimer = null;
        if (!messagesEl || !state.sending) return;
        var bubbles = messagesEl.querySelectorAll(".wgt-msg-assistant .wgt-bubble");
        var bubble = bubbles[bubbles.length - 1];
        if (bubble) bubble.textContent = botMsg.content;
        if (stickToBottom) messagesEl.scrollTo({ top: messagesEl.scrollHeight, behavior: "instant" });
      }, 80);
    }

    function processBlock(block) {
      var eventName = "message";
      var dataLines = [];
      var lines = block.split("\n");
      for (var i = 0; i < lines.length; i++) {
        var line = lines[i].replace(/\r$/, "");
        if (line.indexOf("event:") === 0) {
          eventName = line.slice(6).trim();
        } else if (line.indexOf("data:") === 0) {
          dataLines.push(line.slice(5).replace(/^ /, ""));
        }
      }
      var dataLine = dataLines.join("\n");
      if (!dataLine) return;
      var payload;
      try { payload = JSON.parse(dataLine); } catch (_) { return; }

      if (eventName === "progress") {
        // Content-free status update emitted while server validates the buffered response.
        botMsg.pending = true;
      } else if (eventName === "meta") {
        if (Array.isArray(payload.sources)) botMsg.sources = payload.sources;
        if (Array.isArray(payload.assets)) botMsg.assets = payload.assets;
      } else if (eventName === "token") {
        botMsg.pending = false;
        botMsg.content += payload.text || "";
        scheduleBubbleUpdate();
      } else if (eventName === "done") {
        completed = true;
        botMsg.pending = false;
        if (payload.id) botMsg.id = payload.id;
        if (typeof payload.answer === "string") botMsg.content = payload.answer;
        if (Array.isArray(payload.sources)) botMsg.sources = payload.sources;
        if (Array.isArray(payload.assets)) botMsg.assets = payload.assets;
      } else if (eventName === "error") {
        completed = true;
        botMsg.content = "";
        botMsg.pending = false;
        botMsg.error = payload.detail || "Response generation failed.";
      }
    }

    function pump() {
      return reader.read().then(function (res) {
        if (res.done) {
          buffer += decoder.decode();
          if (buffer.trim()) processBlock(buffer);
          if (!completed) throw new Error("Response interrupted. Please retry.");
          botMsg.pending = false;
          return;
        }
        buffer += decoder.decode(res.value, { stream: true });
        buffer = buffer.replace(/\r\n/g, "\n");
        var idx;
        while ((idx = buffer.indexOf("\n\n")) !== -1) {
          var block = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          processBlock(block);
        }
        return pump();
      });
    }
    return pump().finally(function () { clearTimeout(updateTimer); });
  }

  // ---------------------------------------------------------------------------
  // Strict postMessage Listener (Live & Preview Modes)
  // ---------------------------------------------------------------------------
  window.addEventListener("message", function (event) {
    if (event.source !== window.parent) return;
    var data = event.data;
    if (!data || typeof data !== "object") return;

    if (isPreview) {
      var allowedDash = bootstrap.dashboard_origins || [];
      if (allowedDash.indexOf(event.origin) === -1) return;
      if (data.source === "rag-studio-preview" && data.type === "config") {
        if (data.config && typeof data.config === "object") {
          state.config = data.config;
        }
        if (typeof data.isOpen === "boolean") {
          state.isOpen = data.isOpen;
        }
        render();
      }
      return;
    }

    // Live mode
    if (data.source !== "rag-studio-loader") return;
    if (data.type === "host-init") {
      if (!isAllowedHostOrigin(event.origin, bootstrap)) {
        state.errorBanner = "This website origin is not authorized for this chat widget.";
        postToParent({ type: "error", fatal: true });
        return;
      }
      state.hostOrigin = event.origin;
      if (typeof data.isMobileFull === "boolean") {
        state.isMobileFull = data.isMobileFull;
        applyThemeVars();
      }
      if (data.storedToken && typeof data.storedToken === "string") {
        hydrateExistingSession(data.storedToken);
      }
      return;
    }

    if (!state.hostOrigin || event.origin !== state.hostOrigin) return;
    if (data.type === "open") setOpen(true);
    else if (data.type === "close") setOpen(false);
    else if (data.type === "toggle") setOpen(!state.isOpen);
    else if (data.type === "viewport") {
      state.isMobileFull = Boolean(data.isMobileFull);
      applyThemeVars();
    }
  });

  window.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && !e.defaultPrevented && state.isOpen && !isPreview) {
      setOpen(false);
    }
  });

  window.addEventListener("resize", function () {
    applyThemeVars();
  });

  // ---------------------------------------------------------------------------
  // Initial Boot
  // ---------------------------------------------------------------------------
  render();
  if (!isPreview) {
    postToParent({
      type: "ready",
      isOpen: state.isOpen,
      showLauncher: cfgBehavior().show_launcher !== false,
      persistence: cfgBehavior().persistence || "memory",
      layout: cfgLayout(),
      title: cfgAppearance().display_name || "Chat Assistant",
    });
    scheduleAutoOpen();
  }
})();
