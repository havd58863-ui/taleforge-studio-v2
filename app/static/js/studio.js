(() => {
  const body = document.body;
  const themeButton = document.querySelector("[data-theme-toggle]");
  const storedTheme = localStorage.getItem("taleforge-theme");
  if (storedTheme === "light" || storedTheme === "dark") {
    document.documentElement.dataset.theme = storedTheme;
  }
  if (themeButton) {
    const syncThemeButton = () => {
      const light = document.documentElement.dataset.theme === "light";
      themeButton.textContent = light ? "☀" : "☾";
      themeButton.title = light ? "الوضع الداكن" : "الوضع الفاتح";
    };
    syncThemeButton();
    themeButton.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
      document.documentElement.dataset.theme = next;
      localStorage.setItem("taleforge-theme", next);
      syncThemeButton();
    });
  }
  const projectId = body.dataset.projectId;
  const panel = document.querySelector("[data-job-panel]");
  let timer = null;
  let connectionTimer = null;

  const $ = (selector, root = document) => root.querySelector(selector);
  const banner = document.createElement("div");
  banner.className = "connection-banner";
  banner.hidden = true;
  banner.textContent = "انقطع الاتصال بالخادم — نحاول إعادة الاتصال تلقائياً…";
  document.body.appendChild(banner);

  function setConnection(online, message = "") {
    banner.hidden = online;
    if (message) banner.textContent = message;
    document.body.classList.toggle("is-offline", !online);
  }

  async function heartbeat() {
    try {
      const response = await fetch("/api/health", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setConnection(true);
    } catch (error) {
      setConnection(false, "انقطع الاتصال — المهمة محفوظة على القرص وسنعيد المحاولة تلقائياً.");
    } finally {
      clearTimeout(connectionTimer);
      connectionTimer = setTimeout(heartbeat, 15000);
    }
  }
  heartbeat();
  window.addEventListener("online", heartbeat);
  window.addEventListener("offline", () => setConnection(false));
  const setText = (selector, value) => {
    const node = $(selector);
    if (node) node.textContent = value;
  };

  async function jsonFetch(url, options = {}) {
    const response = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.message || data.error || `HTTP ${response.status}`);
    return data;
  }

  function renderJob(job) {
    if (!panel || !job) return;
    setText("[data-job-title]", `${job.action} · ${job.id}`);
    setText("[data-job-state]", job.status);
    const progress = $("[data-job-progress]");
    if (progress) progress.style.width = `${Math.max(0, Math.min(100, Number(job.progress) || 0))}%`;
    setText("[data-job-message]", job.message || "running…");
    const log = $("[data-job-log]");
    if (log) {
      const lines = (job.log_tail || []).slice(-30).join("\n");
      log.textContent = lines || job.message || "queued…";
      log.scrollTop = log.scrollHeight;
    }
    document.querySelectorAll("[data-job-action], [data-regenerate]").forEach((button) => {
      button.disabled = ["queued", "running"].includes(job.status);
    });
  }

  function terminal(job) {
    return ["succeeded", "failed", "interrupted"].includes(job.status);
  }

  async function poll(jobId) {
    clearTimeout(timer);
    try {
      const data = await jsonFetch(`/studio/api/jobs/${jobId}`);
      renderJob(data.job);
      if (terminal(data.job)) {
        if (data.job.status === "succeeded") {
          setTimeout(() => window.location.reload(), 1100);
        }
        return;
      }
    } catch (error) {
      setText("[data-job-state]", "reconnecting");
      setConnection(false, "انقطع الاتصال أثناء المهمة — نعيد المحاولة كل 5 ثوانٍ. التقدم محفوظ.");
      timer = setTimeout(() => poll(jobId), 5000);
      return;
    }
    timer = setTimeout(() => poll(jobId), 3000);
  }

  async function startJob(action, page = null) {
    if (!projectId) return;
    const demo = Boolean($("[data-demo]")?.checked);
    const endpoint = page
      ? `/studio/api/projects/${projectId}/regenerate`
      : `/studio/api/projects/${projectId}/jobs`;
    const payload = page ? { page, demo } : { action, demo };
    try {
      document.querySelectorAll("[data-job-action], [data-regenerate]").forEach((button) => { button.disabled = true; });
      setText("[data-job-title]", `${action} · queued`);
      setText("[data-job-state]", "queued");
      const data = await jsonFetch(endpoint, { method: "POST", body: JSON.stringify(payload) });
      renderJob(data.job);
      poll(data.job.id);
    } catch (error) {
      setText("[data-job-state]", "error");
      setText("[data-job-log]", String(error.message || error));
      document.querySelectorAll("[data-job-action], [data-regenerate]").forEach((button) => { button.disabled = false; });
    }
  }

  document.querySelectorAll("[data-job-action]").forEach((button) => {
    button.addEventListener("click", () => startJob(button.dataset.jobAction));
  });
  document.querySelectorAll("[data-regenerate]").forEach((button) => {
    button.addEventListener("click", () => startJob("art", Number(button.dataset.page)));
  });

  const DEFAULTS = {
    title: "Luna and the Lantern Forest",
    premise: "A curious child learns that courage is choosing kindness even when she is afraid.",
    setting: "A whispering forest of lanterns at dawn",
    central_conflict: "Luna must relight the darkest lantern before the forest paths close.",
    characters: "Luna | protagonist | curious girl, curly brown hair, forest-green dress, small brass lantern\nPip | companion | palm-sized lantern spirit, amber glow, translucent wings",
  };

  document.querySelectorAll("[data-fill-defaults]").forEach((button) => {
    button.addEventListener("click", () => {
      const form = button.closest("form");
      if (!form) return;
      Object.entries(DEFAULTS).forEach(([name, value]) => {
        const field = form.elements.namedItem(name);
        if (field && !field.value) field.value = value;
      });
      const story = form.elements.namedItem("story_text");
      if (story && !story.value) {
        story.value = [
          "Luna lives at the edge of a forest where every path is lit by a shared lantern.",
          "One evening she finds a lantern that has stayed dark for as long as anyone remembers.",
          "A small hum inside it asks her to hold the light, and she decides to try.",
          "She carries her own brass lantern into the tall grass and learns that sharing is a kind of courage.",
        ].join("\n\n");
      }
    });
  });

  document.querySelectorAll("[data-ajax-form]").forEach((form) => {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = form.querySelector("button[type=submit]");
      if (button) button.disabled = true;
      try {
        const response = await fetch(form.action, { method: "POST", body: new FormData(form) });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.message || data.error || `HTTP ${response.status}`);
        window.location.reload();
      } catch (error) {
        setConnection(false, String(error.message || error));
        if (button) button.disabled = false;
      }
    });
  });

  const dashboardProject = $("[data-dashboard-project]");
  document.querySelectorAll("[data-dashboard-upload]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!dashboardProject || !dashboardProject.value) return;
      event.preventDefault();
      form.action = form.dataset.dashboardUpload.replace("__ID__", dashboardProject.value);
      form.submit();
    });
  });

  document.querySelectorAll(".page-card textarea").forEach((textarea) => {
    const update = () => {
      const header = textarea.closest(".page-card")?.querySelector("header");
      let counter = header?.querySelector("[data-word-count]");
      if (!counter && header) {
        counter = document.createElement("span");
        counter.className = "tiny muted";
        counter.dataset.wordCount = "";
        header.appendChild(counter);
      }
      if (counter) counter.textContent = `${textarea.value.trim().split(/\s+/).filter(Boolean).length} words`;
    };
    textarea.addEventListener("input", update);
  });

  if (projectId) {
    jsonFetch(`/studio/api/projects/${projectId}/jobs`)
      .then((data) => {
        const running = (data.items || []).find((job) => ["queued", "running"].includes(job.status));
        if (running) poll(running.id);
      })
      .catch(() => {});
  }
})();
