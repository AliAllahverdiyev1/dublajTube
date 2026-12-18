/* DublajTube İstemci Tarafı Çekirdek JavaScript Yardımcıları */

(function () {
  "use strict";

  const THEME_STORAGE_KEY = "dublajtube_theme";

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(THEME_STORAGE_KEY, theme);
    const themeLabel = document.getElementById("theme-toggle-label");
    if (themeLabel) {
      themeLabel.textContent = theme === "light" ? "Koyu Tema" : "Açık Tema";
    }
  }

  // İlk yüklemede tema uygula (varsayılan: koyu tema)
  const savedTheme = localStorage.getItem(THEME_STORAGE_KEY) || "dark";
  applyTheme(savedTheme);

  window.toggleTheme = function () {
    const current = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(current === "dark" ? "light" : "dark");
  };

  window.getCookie = function (name) {
    const prefix = name + "=";
    const parts = document.cookie.split(";");
    for (let i = 0; i < parts.length; i++) {
      const c = parts[i].trim();
      if (c.startsWith(prefix)) {
        return decodeURIComponent(c.substring(prefix.length));
      }
    }
    return "";
  };

  window.getCsrfToken = function () {
    const cookieName = document.body.dataset.csrfCookie || "dublajtube_csrf";
    const fromCookie = window.getCookie(cookieName);
    if (fromCookie) return fromCookie;
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  };

  window.showToast = function (message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast toast-${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 3600);
  };

  window.apiFetch = async function (url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = new Headers(options.headers || {});
    if (method !== "GET" && method !== "HEAD") {
      headers.set("X-CSRF-Token", window.getCsrfToken());
    }
    if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }

    const response = await fetch(url, {
      ...options,
      method,
      headers,
      credentials: "same-origin",
    });

    let data = null;
    const ct = response.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await response.json();
    }

    if (!response.ok) {
      const msg = (data && data.detail) || `İşlem başarısız oldu (${response.status}).`;
      const err = new Error(msg);
      err.status = response.status;
      err.data = data;
      throw err;
    }
    return data;
  };

  document.addEventListener("DOMContentLoaded", () => {
    // Mobil / tablet yan menü aç-kapa
    const sidebar = document.getElementById("app-sidebar");
    const backdrop = document.getElementById("sidebar-backdrop");
    const sidebarBtn = document.getElementById("sidebar-toggle-btn");

    function closeSidebar() {
      if (sidebar) sidebar.classList.remove("open");
      if (backdrop) backdrop.classList.remove("open");
    }

    if (sidebarBtn && sidebar) {
      sidebarBtn.addEventListener("click", () => {
        sidebar.classList.toggle("open");
        if (backdrop) backdrop.classList.toggle("open");
      });
    }
    if (backdrop) {
      backdrop.addEventListener("click", closeSidebar);
    }

    // Profil açılır menüsü
    const profileTrigger = document.getElementById("profile-menu-trigger");
    const profileDropdown = document.getElementById("profile-dropdown");
    if (profileTrigger && profileDropdown) {
      profileTrigger.addEventListener("click", (e) => {
        e.stopPropagation();
        profileDropdown.classList.toggle("open");
      });
      document.addEventListener("click", () => {
        profileDropdown.classList.remove("open");
      });
    }

    // Çıkış yap butonu
    const logoutBtn = document.getElementById("logout-btn");
    if (logoutBtn) {
      logoutBtn.addEventListener("click", async () => {
        try {
          await window.apiFetch("/api/auth/logout", { method: "POST" });
          window.showToast("Çıkış yapıldı.", "success");
          setTimeout(() => {
            window.location.href = "/";
          }, 400);
        } catch (err) {
          window.showToast(err.message, "error");
        }
      });
    }
  });
})();
