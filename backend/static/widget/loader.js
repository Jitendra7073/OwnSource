/*!
 * Queriport Embeddable Widget Loader v1
 * Lightweight, dependency-free, async, SPA-safe cross-origin iframe bootstrapper.
 * Never exposes secrets; failures are isolated so the host page always stays intact.
 */
(function () {
  "use strict";

  var ID_RE = /^wgt_[A-Za-z0-9]{12,40}$/;
  var GLOBAL_KEY = "RagStudioWidget";

  function safeParseUrl(raw) {
    try {
      return new URL(raw, window.location.href);
    } catch (_) {
      return null;
    }
  }

  function storageFor(mode) {
    try {
      if (mode === "session") return window.sessionStorage;
      if (mode === "local") return window.localStorage;
    } catch (_) {
      return null;
    }
    return null;
  }

  function storageKey(publicId) {
    return "rag_wgt_sess_" + publicId;
  }

  function readStoredToken(publicId, mode) {
    var store = storageFor(mode);
    if (!store) return null;
    try {
      var val = store.getItem(storageKey(publicId));
      return typeof val === "string" && val.indexOf("wgs_") === 0 ? val : null;
    } catch (_) {
      return null;
    }
  }

  function writeStoredToken(publicId, mode, token) {
    var store = storageFor(mode);
    if (!store) return false;
    try {
      if (typeof token === "string" && token.indexOf("wgs_") === 0 && token.length <= 256) {
        store.setItem(storageKey(publicId), token);
        return true;
      }
      store.removeItem(storageKey(publicId));
      return true;
    } catch (_) {
      return false;
    }
  }

  function clampNum(val, min, max, fallback) {
    var n = Number(val);
    if (!Number.isFinite(n)) return fallback;
    return Math.min(max, Math.max(min, Math.round(n)));
  }

  function getApi() {
    var existing = window[GLOBAL_KEY];
    if (existing && existing.__ragStudioV1) return existing;

    var instances = Object.create(null);

    function resolveTarget(publicId) {
      if (publicId && instances[publicId]) return [instances[publicId]];
      var list = [];
      for (var key in instances) {
        if (Object.prototype.hasOwnProperty.call(instances, key)) {
          list.push(instances[key]);
        }
      }
      return list;
    }

    function sendCommand(publicId, command) {
      var targets = resolveTarget(publicId);
      for (var i = 0; i < targets.length; i++) {
        var inst = targets[i];
        try {
          if (inst.iframe && inst.iframe.contentWindow) {
            inst.iframe.contentWindow.postMessage(
              { source: "rag-studio-loader", type: command, publicId: inst.publicId },
              inst.widgetOrigin
            );
          }
        } catch (_) {}
      }
    }

    function destroyInstance(publicId) {
      var targets = publicId ? (instances[publicId] ? [publicId] : []) : Object.keys(instances);
      for (var i = 0; i < targets.length; i++) {
        var id = targets[i];
        var inst = instances[id];
        if (!inst) continue;
        try {
          window.removeEventListener("message", inst.onMessage);
          window.removeEventListener("resize", inst.onResize);
          if (inst.resizeRaf) cancelAnimationFrame(inst.resizeRaf);
          if (inst.autoOpenTimer) clearTimeout(inst.autoOpenTimer);
          if (inst.iframe && inst.iframe.parentNode) {
            inst.iframe.parentNode.removeChild(inst.iframe);
          }
        } catch (_) {}
        delete instances[id];
      }
    }

    function applyGeometry(inst) {
      var iframe = inst.iframe;
      if (!iframe) return;
      var layout = inst.layout || {};
      var position = layout.position === "bottom-left" ? "left" : "right";
      var other = position === "left" ? "right" : "left";
      var offsetX = clampNum(layout.offset_x, 0, 200, 20);
      var offsetY = clampNum(layout.offset_y, 0, 200, 20);
      var launcherSize = clampNum(layout.launcher_size, 44, 80, 58);
      var zIndex = clampNum(layout.z_index, 100, 2147483600, 2147483000);
      var winW = clampNum(layout.window_width, 300, 560, 390);
      var winH = clampNum(layout.window_height, 380, 820, 600);
      var mobileFull = layout.mobile_fullscreen !== false;
      var vw = window.innerWidth || 1024;
      var vh = window.innerHeight || 768;
      var isMobile = vw <= 640;
      var FRAME_PAD = 18;
      var nextMobileFull = Boolean(isMobile && mobileFull);

      var s = iframe.style;
      s.setProperty("position", "fixed", "important");
      s.setProperty("border", "0", "important");
      s.setProperty("margin", "0", "important");
      s.setProperty("padding", "0", "important");
      s.setProperty("background", "transparent", "important");
      s.setProperty("color-scheme", "normal", "important");
      s.setProperty("z-index", String(zIndex), "important");
      s.setProperty("max-width", "100vw", "important");
      s.setProperty("max-height", "100vh", "important");
      s.setProperty("box-shadow", "none", "important");
      s.setProperty("overflow", "hidden", "important");

      if (inst.isOpen) {
        s.setProperty("display", "block", "important");
        if (nextMobileFull) {
          s.setProperty("top", "0px", "important");
          s.setProperty("bottom", "0px", "important");
          s.setProperty("left", "0px", "important");
          s.setProperty("right", "0px", "important");
          s.setProperty("width", "100vw", "important");
          s.setProperty("height", "100vh", "important");
          s.setProperty("height", "100dvh", "important");
        } else {
          var padX = FRAME_PAD * 2;
          var padY = FRAME_PAD * 2;
          var edgeX = Math.max(0, offsetX - FRAME_PAD);
          var edgeY = Math.max(0, offsetY - FRAME_PAD);
          var finalW = Math.min(vw - edgeX, winW + padX);
          var finalH = Math.min(vh - edgeY, winH + padY);
          if (inst.isExpanded && !isMobile) {
            finalW = Math.min(vw - edgeX, Math.max(winW + padX, 560 + padX));
            finalH = Math.min(vh - edgeY, Math.max(winH + padY, 720 + padY));
          }
          s.setProperty("top", "auto", "important");
          s.setProperty("bottom", edgeY + "px", "important");
          s.setProperty(position, edgeX + "px", "important");
          s.setProperty(other, "auto", "important");
          s.setProperty("width", Math.max(280, finalW) + "px", "important");
          s.setProperty("height", Math.max(320, finalH) + "px", "important");
        }
      } else {
        if (inst.showLauncher === false) {
          s.setProperty("display", "none", "important");
          inst.lastMobileFull = nextMobileFull;
          return;
        }
        var box = launcherSize + FRAME_PAD * 2;
        s.setProperty("display", "block", "important");
        s.setProperty("top", "auto", "important");
        s.setProperty("bottom", Math.max(0, offsetY - FRAME_PAD) + "px", "important");
        s.setProperty(position, Math.max(0, offsetX - FRAME_PAD) + "px", "important");
        s.setProperty(other, "auto", "important");
        s.setProperty("width", box + "px", "important");
        s.setProperty("height", box + "px", "important");
      }

      if (inst.ready && inst.lastMobileFull !== nextMobileFull && inst.iframe.contentWindow) {
        try {
          inst.iframe.contentWindow.postMessage(
            {
              source: "rag-studio-loader",
              type: "viewport",
              publicId: inst.publicId,
              isMobileFull: nextMobileFull,
            },
            inst.widgetOrigin
          );
        } catch (_) {}
      }
      inst.lastMobileFull = nextMobileFull;
    }

    function mountWidget(publicId, widgetBaseUrl) {
      if (!ID_RE.test(publicId)) return;
      if (instances[publicId]) return; // Prevent duplicate initialization for same widget ID.

      var parsedBase = safeParseUrl(widgetBaseUrl);
      if (!parsedBase) return;
      var widgetOrigin = parsedBase.origin;
      var frameUrl = widgetOrigin + "/widget/v1/frame/" + encodeURIComponent(publicId);

      var iframe = document.createElement("iframe");
      iframe.src = frameUrl;
      iframe.title = "Chat Assistant";
      iframe.loading = "eager";
      iframe.setAttribute("allowtransparency", "true");
      iframe.setAttribute(
        "sandbox",
        "allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox"
      );
      iframe.setAttribute("referrerpolicy", "strict-origin");
      iframe.setAttribute("data-rag-widget-id", publicId);

      var inst = {
        publicId: publicId,
        widgetOrigin: widgetOrigin,
        iframe: iframe,
        isOpen: false,
        isExpanded: false,
        showLauncher: true,
        persistence: "memory",
        layout: {},
        autoOpenTimer: null,
        resizeRaf: 0,
        ready: false,
        lastMobileFull: null,
      };

      inst.onResize = function () {
        if (inst.resizeRaf) return;
        inst.resizeRaf = requestAnimationFrame(function () {
          inst.resizeRaf = 0;
          applyGeometry(inst);
        });
      };

      inst.onMessage = function (event) {
        // Strict source + origin check isolates multiple widgets sharing the same platform origin.
        if (!inst.iframe || event.source !== inst.iframe.contentWindow) return;
        if (event.origin !== inst.widgetOrigin) return;
        var data = event.data;
        if (!data || typeof data !== "object" || data.source !== "rag-studio-widget") return;

        if (data.type === "ready") {
          if (data.layout && typeof data.layout === "object") inst.layout = data.layout;
          if (typeof data.showLauncher === "boolean") inst.showLauncher = data.showLauncher;
          if (typeof data.persistence === "string") inst.persistence = data.persistence;
          if (typeof data.title === "string" && data.title) {
            inst.iframe.title = data.title.slice(0, 80);
          }
          inst.isOpen = Boolean(data.isOpen);
          applyGeometry(inst);
          inst.ready = true;

          // Deliver validated host origin and any persisted opaque visitor session token.
          var token = readStoredToken(publicId, inst.persistence);
          try {
            inst.iframe.contentWindow.postMessage(
              {
                source: "rag-studio-loader",
                type: "host-init",
                publicId: publicId,
                hostOrigin: window.location.origin,
                storedToken: token,
                isMobileFull: Boolean(inst.lastMobileFull),
              },
              inst.widgetOrigin
            );
          } catch (_) {}
          return;
        }

        if (data.type === "state") {
          if (data.layout && typeof data.layout === "object") inst.layout = data.layout;
          if (typeof data.showLauncher === "boolean") inst.showLauncher = data.showLauncher;
          if (typeof data.isOpen === "boolean") inst.isOpen = data.isOpen;
          if (typeof data.isExpanded === "boolean") inst.isExpanded = data.isExpanded;
          applyGeometry(inst);
          return;
        }

        if (data.type === "storage-set") {
          var mode = typeof data.persistence === "string" ? data.persistence : inst.persistence;
          inst.persistence = mode;
          writeStoredToken(publicId, mode, data.token);
          return;
        }

        if (data.type === "storage-clear") {
          writeStoredToken(publicId, "local", null);
          writeStoredToken(publicId, "session", null);
          return;
        }

        if (data.type === "error") {
          if (data.fatal) {
            inst.showLauncher = false;
            inst.isOpen = false;
            applyGeometry(inst);
          }
        }
      };

      instances[publicId] = inst;
      applyGeometry(inst);
      window.addEventListener("message", inst.onMessage);
      window.addEventListener("resize", inst.onResize);

      try {
        (document.body || document.documentElement).appendChild(iframe);
      } catch (_) {
        destroyInstance(publicId);
      }
    }

    var api = {
      __ragStudioV1: true,
      _mount: mountWidget,
      open: function (publicId) {
        sendCommand(publicId, "open");
      },
      close: function (publicId) {
        sendCommand(publicId, "close");
      },
      toggle: function (publicId) {
        sendCommand(publicId, "toggle");
      },
      destroy: function (publicId) {
        destroyInstance(publicId);
      },
      list: function () {
        return Object.keys(instances);
      },
    };
    window[GLOBAL_KEY] = api;
    return api;
  }

  function initFromScripts() {
    try {
      var api = getApi();
      var scripts = document.querySelectorAll("script[data-widget-id]");
      for (var i = 0; i < scripts.length; i++) {
        var el = scripts[i];
        var publicId = (el.getAttribute("data-widget-id") || "").trim();
        var src = el.getAttribute("src") || "";
        if (!publicId || !src || !ID_RE.test(publicId)) continue;
        api._mount(publicId, src);
      }
    } catch (_) {
      // Never break host website.
    }
  }

  try {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", initFromScripts, { once: true });
    } else {
      initFromScripts();
    }
  } catch (_) {}
})();
