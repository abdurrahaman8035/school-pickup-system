/**
 * SafePik Progressive Web App (PWA) & Offline Support Manager
 * Handles Service Worker registration, PWA installation prompt,
 * live network status detection, Offline QR Pass Vault, and Offline Gate Action Queue.
 */
(function () {
  "use strict";

  const PASS_VAULT_KEY = "safepik_offline_qr_passes_v1";
  const ACTION_QUEUE_KEY = "safepik_offline_action_queue_v1";
  let deferredInstallPrompt = null;

  const I18N_MESSAGES = {
    en: {
      offlineBanner: "You are currently offline — viewing cached mode. Saved QR passes & queued actions remain available.",
      backOnline: "Connection restored — you are back online!",
      syncedItems: "Synced queued offline gate actions.",
      viewOfflineCenter: "Offline Passes & Queue",
      installApp: "Install App",
      passSavedOffline: "Saved for Offline Gate Use",
      queuedOffline: "Saved to Offline Gate Queue — will auto-sync when online."
    },
    fr: {
      offlineBanner: "Vous êtes hors ligne — mode cache actif. Vos laissez-passer QR enregistrés restent disponibles.",
      backOnline: "Connexion rétablie — vous êtes de nouveau en ligne !",
      syncedItems: "Actions de portail hors ligne synchronisées.",
      viewOfflineCenter: "Passes hors ligne",
      installApp: "Installer l'application",
      passSavedOffline: "Enregistré pour utilisation hors ligne",
      queuedOffline: "Enregistré dans la file hors ligne — synchronisation automatique dès le retour réseau."
    },
    ar: {
      offlineBanner: "أنت حالياً غير متصل بالإنترنت — وضع التصفح دون اتصال مفعل. تصاريح QR المحفوظة متاحة.",
      backOnline: "تمت استعادة الاتصال بالإنترنت!",
      syncedItems: "تمت مزامنة عمليات البوابة المحفوظة.",
      viewOfflineCenter: "تصاريح بدون إنترنت",
      installApp: "تثبيت التطبيق",
      passSavedOffline: "محفوظ للاستخدام بدون إنترنت",
      queuedOffline: "تم الحفظ في قائمة الانتظار دون اتصال — ستتم المزامنة تلقائياً عند عودة الشبكة."
    }
  };

  function getLang() {
    const htmlLang = (document.documentElement.getAttribute("lang") || "en").toLowerCase().slice(0, 2);
    return I18N_MESSAGES[htmlLang] ? htmlLang : "en";
  }

  function t(key) {
    const lang = getLang();
    return (I18N_MESSAGES[lang] && I18N_MESSAGES[lang][key]) || I18N_MESSAGES.en[key] || key;
  }

  /* =========================================================
     1. Offline QR Pass Vault (Parent QR Passes)
     ========================================================= */
  function getSavedPasses() {
    try {
      const raw = localStorage.getItem(PASS_VAULT_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
      return [];
    }
  }

  function savePassToVault(passObj) {
    if (!passObj || (!passObj.svgMarkup && !passObj.qrDataUri)) return false;
    try {
      const list = getSavedPasses();
      const idKey = passObj.id || (passObj.passId ? `pass_${passObj.passId}` : `${passObj.studentName || "child"}_${passObj.purpose || "PASS"}`);
      const filtered = list.filter((p) => p.id !== idKey && (!passObj.passId || String(p.passId) !== String(passObj.passId)));
      filtered.unshift({
        id: idKey,
        passId: passObj.passId || "",
        studentName: passObj.studentName || "Student",
        admissionNumber: passObj.admissionNumber || "",
        className: passObj.className || "",
        schoolName: passObj.schoolName || "SafePik School",
        purpose: passObj.purpose || "PICKUP",
        expiresAt: passObj.expiresAt || "",
        savedAt: new Date().toISOString(),
        svgMarkup: passObj.svgMarkup || "",
        qrDataUri: passObj.qrDataUri || "",
        pageUrl: passObj.pageUrl || (window.location.pathname + window.location.search)
      });
      // Keep up to 25 most recent passes
      localStorage.setItem(PASS_VAULT_KEY, JSON.stringify(filtered.slice(0, 25)));
      return true;
    } catch (e) {
      return false;
    }
  }

  function deletePassFromVault(passId) {
    try {
      const list = getSavedPasses();
      const filtered = list.filter((p) => p.id !== passId && String(p.passId) !== String(passId));
      localStorage.setItem(PASS_VAULT_KEY, JSON.stringify(filtered));
      window.dispatchEvent(new CustomEvent("safepik:passes-synced", { detail: { passes: filtered } }));
      return true;
    } catch (e) {
      return false;
    }
  }

  function clearSavedPasses() {
    try {
      localStorage.removeItem(PASS_VAULT_KEY);
      window.dispatchEvent(new CustomEvent("safepik:passes-synced", { detail: { passes: [] } }));
    } catch (e) {}
  }

  /**
   * Automatically detect QR Pass cards on parent QR pages and cache them for offline gate presentation.
   */
  function autoCaptureCurrentPageQRPasses() {
    if (!window.location.pathname.includes("/parent/qr")) return;
    let capturedCount = 0;

    // 1. Check for #qrImage (base64 data URI QR pass)
    const qrImg = document.getElementById("qrImage");
    if (qrImg && qrImg.getAttribute("src")) {
      const infoEl = document.getElementById("passChildrenInfo");
      const nameHeader = document.getElementById("studentNameHeader");
      const studentName =
        (infoEl && infoEl.getAttribute("data-student-names")) ||
        (nameHeader && nameHeader.textContent.trim()) ||
        "Child QR Pass";
      const passId = (infoEl && infoEl.getAttribute("data-pass-id")) || "";
      const className = (infoEl && infoEl.getAttribute("data-class-name")) || "";
      const admissionNumber = (infoEl && infoEl.getAttribute("data-admission-number")) || "";
      const schoolName = (infoEl && infoEl.getAttribute("data-school-name")) || "";
      const expiresSeconds = parseInt((infoEl && infoEl.getAttribute("data-expires-seconds")) || "600", 10);
      const purposeBadge = document.querySelector(".purpose-badge");
      const purposeAttr = (infoEl && infoEl.getAttribute("data-purpose")) || "";
      const purpose =
        purposeAttr ||
        (purposeBadge && purposeBadge.textContent.toUpperCase().includes("DROP")
          ? "DROP_OFF"
          : "PICKUP");

      const idKey = passId ? `pass_${passId}` : `${studentName.replace(/\s+/g, "_")}_${purpose}`;
      const expiresDate = new Date(Date.now() + Math.max(60, expiresSeconds) * 1000).toISOString();

      const saved = savePassToVault({
        id: idKey,
        passId: passId,
        studentName: studentName.replace(/\s+/g, " ").trim(),
        className: className,
        admissionNumber: admissionNumber,
        schoolName: schoolName,
        purpose: purpose,
        qrDataUri: qrImg.getAttribute("src"),
        expiresAt: expiresDate,
        pageUrl: window.location.pathname + window.location.search
      });
      if (saved) capturedCount++;
    }

    // 2. Also check for inline SVG QR codes if present
    const svgElements = document.querySelectorAll("svg");
    svgElements.forEach((svg, idx) => {
      const rectCount = svg.querySelectorAll("rect, path").length;
      if (rectCount < 15) return;

      const card = svg.closest(".card") || document.body;
      const headingEl = card.querySelector("h2, h3, h4, h5, .fw-bold");
      const studentName = headingEl ? headingEl.textContent.trim() : `Child Pass #${idx + 1}`;
      const purposeText = document.body.innerText.includes("DROP") ? "DROP_OFF" : "PICKUP";

      const saved = savePassToVault({
        id: `${studentName.replace(/\s+/g, "_")}_${purposeText}`,
        studentName: studentName,
        purpose: purposeText,
        svgMarkup: svg.outerHTML,
        expiresAt: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
        pageUrl: window.location.pathname + window.location.search
      });

      if (saved) {
        capturedCount++;
      }
    });

    if (capturedCount > 0) {
      const badgeHost = document.querySelector(".qr-offline-ready-badge");
      if (badgeHost) {
        badgeHost.classList.remove("d-none");
      }
    }
  }

  /* =========================================================
     2. Offline Gate Action Queue (Staff Scanner / Check-Ins)
     ========================================================= */
  function getQueue() {
    try {
      const raw = localStorage.getItem(ACTION_QUEUE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
      return [];
    }
  }

  function saveQueue(items) {
    try {
      localStorage.setItem(ACTION_QUEUE_KEY, JSON.stringify(items || []));
      updateQueueBadgeCount();
    } catch (e) {}
  }

  function enqueueAction(action) {
    const queue = getQueue();
    const item = {
      id: "q_" + Date.now() + "_" + Math.random().toString(36).slice(2, 7),
      url: action.url,
      method: action.method || "POST",
      headers: action.headers || { "Content-Type": "application/json" },
      body: action.body,
      label: action.label || "Gate Action",
      createdAt: new Date().toISOString()
    };
    queue.push(item);
    saveQueue(queue);

    if ("serviceWorker" in navigator && "SyncManager" in window) {
      navigator.serviceWorker.ready
        .then((reg) => reg.sync.register("safepik-offline-queue"))
        .catch(() => null);
    }
    showToast(t("queuedOffline"), "warning");
    return item;
  }

  async function syncQueue() {
    if (!navigator.onLine) return { synced: 0, remaining: getQueue().length };
    const queue = getQueue();
    if (!queue.length) return { synced: 0, remaining: 0 };

    const remaining = [];
    let syncedCount = 0;

    for (const item of queue) {
      try {
        const res = await fetch(item.url, {
          method: item.method || "POST",
          headers: item.headers || { "Content-Type": "application/json" },
          body: item.body,
          credentials: "same-origin"
        });
        if (res.ok || (res.status >= 400 && res.status < 500)) {
          syncedCount++;
        } else {
          remaining.push(item);
        }
      } catch (err) {
        remaining.push(item);
      }
    }

    saveQueue(remaining);
    if (syncedCount > 0) {
      showToast(`${t("syncedItems")} (${syncedCount})`, "success");
    }
    return { synced: syncedCount, remaining: remaining.length };
  }

  function updateQueueBadgeCount() {
    const count = getQueue().length;
    document.querySelectorAll(".pwa-queue-count-badge").forEach((el) => {
      el.textContent = String(count);
      el.classList.toggle("d-none", count === 0);
    });
  }

  /* =========================================================
     3. Toast & Network Status Banner UI
     ========================================================= */
  function showToast(message, variant) {
    let container = document.getElementById("safepikPwaToastContainer");
    if (!container) {
      container = document.createElement("div");
      container.id = "safepikPwaToastContainer";
      container.style.cssText =
        "position:fixed;bottom:1.25rem;left:50%;transform:translateX(-50%);z-index:1095;max-width:92vw;width:420px;pointer-events:none;";
      document.body.appendChild(container);
    }

    const bgMap = {
      success: "#10b981",
      warning: "#f59e0b",
      danger: "#f43f5e",
      info: "#4f46e5"
    };

    const toast = document.createElement("div");
    toast.style.cssText = `background:${bgMap[variant] || "#0f172a"};color:#fff;padding:0.75rem 1rem;border-radius:10px;box-shadow:0 10px 25px rgba(15,23,42,0.25);margin-top:0.5rem;font-size:0.875rem;font-weight:600;display:flex;align-items:center;justify-content:space-between;gap:0.6rem;pointer-events:auto;`;
    toast.innerHTML = `<span><i class="bi bi-wifi me-2"></i>${message}</span>`;
    container.appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transition = "opacity 0.25s ease";
      setTimeout(() => toast.remove(), 260);
    }, 4000);
  }

  function updateNetworkUI() {
    const isOnline = navigator.onLine;
    const banner = document.getElementById("safepikOfflineBanner");
    const statusDots = document.querySelectorAll(".pwa-network-dot");
    const statusLabels = document.querySelectorAll(".pwa-network-label");

    if (banner) {
      const msgSpan = banner.querySelector(".offline-banner-text");
      if (msgSpan) msgSpan.textContent = t("offlineBanner");
      banner.classList.toggle("d-none", isOnline);
    }

    statusDots.forEach((dot) => {
      dot.classList.toggle("bg-success", isOnline);
      dot.classList.toggle("bg-warning", !isOnline);
    });

    statusLabels.forEach((lbl) => {
      lbl.textContent = isOnline ? "Online" : "Offline";
    });

    document.documentElement.setAttribute("data-network-state", isOnline ? "online" : "offline");
  }

  /* =========================================================
     4. PWA Installation Prompt ("Install App" Button & Login Phone Sheet)
     ========================================================= */
  function isStandaloneMode() {
    return (
      window.matchMedia("(display-mode: standalone)").matches ||
      window.navigator.standalone === true
    );
  }

  function isMobileDevice() {
    return (
      /android|iphone|ipad|ipod|mobile/i.test(window.navigator.userAgent || "") ||
      window.innerWidth <= 768
    );
  }

  function showLoginMobileInstallSheet() {
    if (isStandaloneMode()) return;
    try {
      if (sessionStorage.getItem("safepik_login_install_sheet_dismissed") === "1") {
        return;
      }
    } catch (e) {}
    const sheet = document.getElementById("loginMobileInstallSheet");
    if (sheet) {
      sheet.classList.remove("d-none");
    }
  }

  function hideLoginMobileInstallSheet(persistDismiss) {
    const sheet = document.getElementById("loginMobileInstallSheet");
    if (sheet) {
      sheet.classList.add("d-none");
    }
    if (persistDismiss) {
      try {
        sessionStorage.setItem("safepik_login_install_sheet_dismissed", "1");
      } catch (e) {}
    }
  }

  function updateInstallButtons(show) {
    if (isStandaloneMode()) {
      show = false;
      const loginCard = document.getElementById("loginPwaInstallCard");
      const loginTopBtn = document.getElementById("loginTopInstallPwaBtn");
      if (loginCard) loginCard.classList.add("d-none");
      if (loginTopBtn) loginTopBtn.classList.add("d-none");
      hideLoginMobileInstallSheet(false);
    }
    document.querySelectorAll(".pwa-install-btn").forEach((btn) => {
      btn.classList.toggle("d-none", !show);
    });
  }

  async function promptInstall() {
    hideLoginMobileInstallSheet(false);
    if (deferredInstallPrompt) {
      deferredInstallPrompt.prompt();
      const choice = await deferredInstallPrompt.userChoice.catch(() => null);
      if (choice && choice.outcome === "accepted") {
        deferredInstallPrompt = null;
        updateInstallButtons(false);
      }
      return;
    }

    // Highlight relevant phone OS guide inside #pwaInstallInstructionsModal
    const isIos = /iphone|ipad|ipod/i.test(window.navigator.userAgent || "");
    const iosBox = document.getElementById("pwaIosInstallGuide");
    const androidBox = document.getElementById("pwaAndroidInstallGuide");
    if (iosBox && androidBox) {
      iosBox.style.borderColor = isIos ? "#4f46e5" : "";
      iosBox.style.backgroundColor = isIos ? "#eef2ff" : "";
      androidBox.style.borderColor = !isIos ? "#4f46e5" : "";
      androidBox.style.backgroundColor = !isIos ? "#eef2ff" : "";
    }

    // Fallback instructions modal/toast for iOS Safari or browsers where prompt was already used
    const modalEl = document.getElementById("pwaInstallInstructionsModal");
    if (modalEl && window.bootstrap && window.bootstrap.Modal) {
      const m = window.bootstrap.Modal.getOrCreateInstance(modalEl);
      m.show();
    } else {
      showToast(
        "To install SafePik: open your browser menu (⋮ or Share) and select 'Add to Home Screen' / 'Install App'.",
        "info"
      );
    }
  }

  /* =========================================================
     5. Service Worker Registration & Lifecycle
     ========================================================= */
  /* =========================================================
     5. Auto-Sync on Every Page Open (PWA / Parent Phone)
     ========================================================= */
  const PARENT_SYNC_KEY = "safepik_parent_children_sync_v1";

  async function autoSyncOnPageOpen() {
    autoCaptureCurrentPageQRPasses();

    if (!navigator.onLine) {
      return { synced: false, offline: true };
    }

    // 1. Replay any queued offline actions
    await syncQueue();

    // 2. Sync parent children state & refresh cached parent pages on every page open
    const path = window.location.pathname || "";
    const isParentContext = path.startsWith("/parent") || path === "/offline";

    if (isParentContext) {
      try {
        const res = await fetch("/parent/children", {
          method: "GET",
          headers: { Accept: "application/json" },
          credentials: "same-origin",
          cache: "no-store"
        });
        if (res.ok) {
          const childrenData = await res.json();
          localStorage.setItem(
            PARENT_SYNC_KEY,
            JSON.stringify({
              syncedAt: new Date().toISOString(),
              children: childrenData
            })
          );
          const syncBadge = document.getElementById("pwaAutoSyncStatus");
          if (syncBadge) {
            const timeStr = new Date().toLocaleTimeString([], { timeZone: "Africa/Lagos", hour: "2-digit", minute: "2-digit" });
            syncBadge.innerHTML = `<i class="bi bi-check2-circle me-1"></i><span>Auto-Synced (${timeStr})</span>`;
          }
          window.dispatchEvent(new CustomEvent("safepik:passes-synced", { detail: { children: childrenData } }));
        }
      } catch (e) {}

      if ("serviceWorker" in navigator && navigator.serviceWorker.controller) {
        navigator.serviceWorker.controller.postMessage({
          type: "CACHE_URLS",
          urls: ["/parent/dashboard", "/parent/guardians", "/parent/history", "/offline"]
        });
      }
    }

    return { synced: true, offline: false };
  }

  function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;

    window.addEventListener("load", () => {
      navigator.serviceWorker
        .register("/sw.js", { scope: "/" })
        .then((registration) => {
          if (navigator.onLine && registration.active) {
            const warmUrls = ["/offline", "/manifest.json"];
            if (window.location.pathname.startsWith("/parent")) {
              warmUrls.push("/parent/dashboard", "/parent/guardians", "/parent/history");
            }
            registration.active.postMessage({
              type: "CACHE_URLS",
              urls: warmUrls
            });
          }
        })
        .catch(() => null);
    });

    navigator.serviceWorker.addEventListener("message", (event) => {
      if (event.data && event.data.type === "SYNC_OFFLINE_QUEUE") {
        autoSyncOnPageOpen();
      }
    });
  }

  /* =========================================================
     6. Initialize Events & Expose Global API
     ========================================================= */
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredInstallPrompt = e;
    updateInstallButtons(true);
    showLoginMobileInstallSheet();
  });

  window.addEventListener("appinstalled", () => {
    deferredInstallPrompt = null;
    updateInstallButtons(false);
    hideLoginMobileInstallSheet(true);
    const loginCard = document.getElementById("loginPwaInstallCard");
    if (loginCard) loginCard.classList.add("d-none");
    showToast("SafePik installed successfully!", "success");
  });

  window.addEventListener("online", () => {
    updateNetworkUI();
    showToast(t("backOnline"), "success");
    autoSyncOnPageOpen();
  });

  window.addEventListener("offline", () => {
    updateNetworkUI();
  });

  // Trigger auto-sync whenever user navigates back/forward or re-opens PWA on phone
  window.addEventListener("pageshow", () => {
    autoSyncOnPageOpen();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      autoSyncOnPageOpen();
    }
  });

  document.addEventListener("DOMContentLoaded", () => {
    updateNetworkUI();
    updateQueueBadgeCount();
    autoSyncOnPageOpen();

    if (isStandaloneMode()) {
      updateInstallButtons(false);
    } else if (isMobileDevice()) {
      updateInstallButtons(true);
      showLoginMobileInstallSheet();
    }

    // Bind install buttons (navbar, sidebar, and login page triggers)
    document.querySelectorAll(".pwa-install-btn, .pwa-login-install-trigger").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        promptInstall();
      });
    });

    // Bind dismiss buttons on login mobile install sheet
    ["loginSheetDismissBtn", "loginSheetLaterBtn"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) {
        el.addEventListener("click", (e) => {
          e.preventDefault();
          hideLoginMobileInstallSheet(true);
        });
      }
    });

    // Clear user-specific caches when logging out
    document.querySelectorAll('a[href*="/auth/logout"], form[action*="/auth/logout"]').forEach((el) => {
      el.addEventListener("click", () => {
        clearSavedPasses();
        if ("serviceWorker" in navigator && navigator.serviceWorker.controller) {
          navigator.serviceWorker.controller.postMessage({ type: "CLEAR_CACHES" });
        }
      });
    });
  });

  registerServiceWorker();

  window.SafePikPWA = {
    getSavedPasses: getSavedPasses,
    savePassToVault: savePassToVault,
    deletePass: deletePassFromVault,
    clearSavedPasses: clearSavedPasses,
    getQueue: getQueue,
    enqueueAction: enqueueAction,
    syncQueue: syncQueue,
    autoSync: autoSyncOnPageOpen,
    promptInstall: promptInstall,
    isStandalone: isStandaloneMode
  };
})();
