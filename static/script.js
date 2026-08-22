document.addEventListener("DOMContentLoaded", function () {

  /* ── 1. Ripple effect on all .btn elements ─────────────────────── */
  document.querySelectorAll(".btn").forEach(btn => {
    btn.addEventListener("click", function (e) {
      const ripple = document.createElement("span");
      ripple.className = "ripple";
      const rect = btn.getBoundingClientRect();
      const size = Math.max(rect.width, rect.height);
      ripple.style.cssText = `
        width: ${size}px;
        height: ${size}px;
        left: ${e.clientX - rect.left - size / 2}px;
        top: ${e.clientY - rect.top - size / 2}px;
      `;
      btn.appendChild(ripple);
      ripple.addEventListener("animationend", () => ripple.remove());
    });
  });

  /* ── 2. Submit button loading state ────────────────────────────── */
  document.querySelectorAll("form").forEach(form => {
    form.addEventListener("submit", function () {
      const submitBtn = form.querySelector('button[type="submit"], .btn-primary');
      if (submitBtn) {
        submitBtn.classList.add("loading");
        submitBtn.disabled = true;
        setTimeout(() => {
          submitBtn.classList.remove("loading");
          submitBtn.disabled = false;
        }, 5000); // safety reset
      }
    });
  });

  /* ── 3. Input focus — label float highlight ────────────────────── */
  document.querySelectorAll("input, select, textarea").forEach(el => {
    el.addEventListener("focus", () => {
      el.closest(".form-group")?.classList.add("focused");
    });
    el.addEventListener("blur", () => {
      el.closest(".form-group")?.classList.remove("focused");
    });
  });

  /* ── 4. Animate stat values (count-up) ─────────────────────────── */
  function animateCount(el) {
    const raw = el.textContent.replace(/[^0-9.]/g, "");
    const target = parseFloat(raw);
    if (isNaN(target) || target === 0) return;
    const prefix = el.textContent.includes("₹") ? "₹" : "";
    const suffix = el.textContent.includes(" L") ? " L" : "";
    const hasDecimal = raw.includes(".");
    const duration = 900;
    const step = target / (duration / 16);
    let current = 0;
    const timer = setInterval(() => {
      current = Math.min(current + step, target);
      el.textContent = prefix + (hasDecimal ? current.toFixed(2) : Math.floor(current).toLocaleString()) + suffix;
      if (current >= target) clearInterval(timer);
    }, 16);
  }
  document.querySelectorAll(".stat-value").forEach(animateCount);

  /* ── 5. Scroll-triggered fade-in for cards ──────────────────────── */
  const observer = new IntersectionObserver((entries) => {
    entries.forEach(entry => {
      if (entry.isIntersecting) {
        entry.target.classList.add("in-view");
        observer.unobserve(entry.target);
      }
    });
  }, { threshold: 0.1, rootMargin: "0px 0px -40px 0px" });

  document.querySelectorAll(".glass-card, .pump-card, .stat-card").forEach(el => {
    observer.observe(el);
  });

  /* ── 6. Flash message dismiss on click ─────────────────────────── */
  document.querySelectorAll(".alert").forEach(alert => {
    alert.style.cursor = "pointer";
    alert.title = "Click to dismiss";
    alert.addEventListener("click", () => {
      alert.style.transition = "opacity 0.3s, transform 0.3s";
      alert.style.opacity = "0";
      alert.style.transform = "translateX(-20px)";
      setTimeout(() => alert.remove(), 320);
    });
    // Auto-dismiss after 5s
    setTimeout(() => {
      if (!alert.isConnected) return;
      alert.style.transition = "opacity 0.5s";
      alert.style.opacity = "0";
      setTimeout(() => alert.remove(), 520);
    }, 5000);
  });

  /* ── 7. Navbar active link highlight ──────────────────────────── */
  const path = window.location.pathname;
  document.querySelectorAll(".nav-links a").forEach(link => {
    try {
      const url = new URL(link.href);
      if (url.pathname === path) link.classList.add("active");
    } catch (_) { }
  });

  /* ── 8. Select dropdowns — animate on change ────────────────────── */
  document.querySelectorAll("select").forEach(sel => {
    sel.addEventListener("change", () => {
      sel.style.transition = "border-color 0.15s";
      sel.style.borderColor = "var(--primary)";
      setTimeout(() => { sel.style.borderColor = ""; }, 400);
    });
  });

});


/* ══════════════════════════════════════════════════════════════════
   GLOBAL FUNCTIONS — accessible from inline scripts and SocketIO
   ══════════════════════════════════════════════════════════════════ */

/**
 * Show a toast notification.
 * @param {string} message - The message to display
 * @param {string} type    - 'success' | 'error' | 'info' | 'warning'
 * @param {number} duration - Auto-dismiss after ms (default 4500)
 */
function showToast(message, type = "info", duration = 4500) {
  const container = document.getElementById("toast-container");
  if (!container) return;

  const toast = document.createElement("div");
  toast.className = `toast ${type}`;
  toast.textContent = message;
  toast.addEventListener("click", () => dismissToast(toast));
  container.appendChild(toast);

  // Auto-dismiss
  setTimeout(() => dismissToast(toast), duration);
}

function dismissToast(toast) {
  if (!toast || !toast.isConnected) return;
  toast.classList.add("toast-out");
  setTimeout(() => toast.remove(), 320);
}


/**
 * Play a short notification sound using the Web Audio API.
 */
function playNotificationSound() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();

    osc.connect(gain);
    gain.connect(ctx.destination);

    // Two-tone notification beep
    osc.type = "sine";
    osc.frequency.setValueAtTime(880, ctx.currentTime);
    osc.frequency.setValueAtTime(1100, ctx.currentTime + 0.12);
    gain.gain.setValueAtTime(0.15, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);

    osc.start(ctx.currentTime);
    osc.stop(ctx.currentTime + 0.35);
  } catch (e) {
    // Web Audio not available — silently ignore
  }
}

/* ══════════════════════════════════════════════════════════════════
   UI Interactions (Hamburger, Theme, Modals)
   ══════════════════════════════════════════════════════════════════ */
document.addEventListener("DOMContentLoaded", function () {
  
  // -- Hamburger Menu --
  const hamburger = document.getElementById("hamburger");
  const navLinks = document.getElementById("navLinks");
  if (hamburger && navLinks) {
    hamburger.addEventListener("click", () => {
      hamburger.classList.toggle("active");
      navLinks.classList.toggle("open");
    });
  }

  // -- Theme Toggle --
  const themeToggleArea = document.createElement("div");
  themeToggleArea.innerHTML = `<button id="themeToggle" class="theme-toggle" title="Toggle Light/Dark Mode">🌓</button>`;
  document.body.appendChild(themeToggleArea.firstElementChild);

  const themeBtn = document.getElementById("themeToggle");
  const currentTheme = localStorage.getItem("theme");
  
  // Set initial state
  if (currentTheme === "light") {
    document.body.classList.add("light-mode");
    themeBtn.textContent = "🌙";
  } else {
    themeBtn.textContent = "☀️";
  }

  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      document.body.classList.toggle("light-mode");
      if (document.body.classList.contains("light-mode")) {
        localStorage.setItem("theme", "light");
        themeBtn.textContent = "🌙";
      } else {
        localStorage.setItem("theme", "dark");
        themeBtn.textContent = "☀️";
      }
    });
  }

  // -- QR Modal Close --
  const closeQrBtn = document.getElementById("closeQrModal");
  if (closeQrBtn) {
    closeQrBtn.addEventListener("click", () => {
      const modal = document.getElementById("qrModalOverlay");
      if (modal) modal.remove();
    });
  }
});