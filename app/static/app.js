const state = {
  user: null,
  page: "analyze",
  analysis: null,
  overall: 0,
  flags: [],
  resumeText: "",
  jdText: "",
  confirmableItems: [],
  confirmations: {},
  parsedResume: null,
  generatedResume: null,
  coverLetter: null,
  rewriteResult: null,
  history: [],
  authTab: "login",
  magicSent: false,
  plan: "free",
  planExpiresAt: null,
};

const IMPORTANCE_WEIGHT = { high: 3, medium: 2, low: 1 };
const SEVERITY_PENALTY = { high: 15, medium: 8, low: 3 };
const SEVERITY_ICON = { high: "🔴", medium: "🟠", low: "🟢" };

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

async function api(path, { method = "GET", body, formData } = {}) {
  const options = { method, credentials: "same-origin" };
  if (formData) {
    options.body = formData;
  } else if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }

  const res = await fetch(path, options);
  const contentType = res.headers.get("content-type") || "";

  if (contentType.includes("application/json")) {
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (res.status === 401 && !path.startsWith("/auth/")) {
        state.user = null;
        showLogin();
      }
      throw new Error(data.detail || "Request failed");
    }
    return data;
  }

  if (!res.ok) throw new Error("Request failed");
  return res;
}

async function downloadFile(path, body, _filename) {
  // The download itself happens in a hidden frame, where errors can't be seen.
  // Ask for the file once first, so any problem is shown to the person.
  const check = new FormData();
  check.append("data", JSON.stringify(body));
  await api(path, { method: "POST", formData: check });

  return new Promise((resolve) => {
    let iframe = document.getElementById("optima-download-frame");
    if (!iframe) {
      iframe = document.createElement("iframe");
      iframe.id = "optima-download-frame";
      iframe.name = "optima-download-frame";
      iframe.style.display = "none";
      document.body.appendChild(iframe);
    }

    const form = document.createElement("form");
    form.method = "POST";
    form.action = path;
    form.target = "optima-download-frame";
    form.style.display = "none";

    const input = document.createElement("input");
    input.type = "hidden";
    input.name = "data";
    input.value = JSON.stringify(body);
    form.appendChild(input);

    document.body.appendChild(form);
    form.submit();
    setTimeout(() => {
      form.remove();
      resolve();
    }, 500);
  });
}

function safeFileName(name) {
  return String(name || "resume").replace(/[^a-z0-9]+/gi, "_").replace(/^_+|_+$/g, "") || "resume";
}

function requirementsScore(result) {
  const requirements = result?.requirements || [];
  const total = requirements.reduce((sum, r) => sum + (IMPORTANCE_WEIGHT[r.importance] || 0), 0);
  if (!total) return 0;
  const met = requirements.reduce((sum, r) => sum + (r.found ? (IMPORTANCE_WEIGHT[r.importance] || 0) : 0), 0);
  return Math.round((100 * met) / total);
}

function scoreBand(score) {
  if (score >= 80) return "Strong match";
  if (score >= 60) return "Good match, with gaps to fix";
  if (score >= 40) return "Needs significant work";
  return "Weak match for this role";
}

function readinessScore(flags) {
  const penalty = (flags || []).reduce((sum, f) => sum + (SEVERITY_PENALTY[f.severity] || 0), 0);
  return Math.max(0, 100 - penalty);
}

function setPage(page) {
  state.page = page;
  if (page === "history") loadHistory();
  renderPage();
}

function showLogin() {
  state.user = null;
  document.getElementById("app").innerHTML = renderLogin();
  bindLogin();
}

function showApp() {
  document.getElementById("app").innerHTML = `
    <div class="container">
      <div class="nav">
        <div><strong>Optima</strong> <span class="muted small">AI Resume Analyzer</span></div>
        <div class="links">
          <button data-page="analyze">Analyze</button>
          <button data-page="rewrite">Rewrite</button>
          <button data-page="build">Build resume</button>
          <button data-page="history">History</button>
          <button data-page="premium">Premium</button>
          <button data-page="privacy">Privacy</button>
          <span class="muted small" id="who"></span>
          <button class="secondary" id="logout">Log out</button>
        </div>
      </div>
      <div id="page"></div>
    </div>`;
  bindApp();
  renderPage();
}

function renderPage() {
  const pageEl = document.getElementById("page");
  if (!pageEl) return;
  const who = document.getElementById("who");
  if (who && state.user) who.textContent = state.user.email || "";

  document.querySelectorAll(".nav [data-page]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.page === state.page);
  });

  if (state.page === "analyze") {
    pageEl.innerHTML = renderAnalyze();
    bindAnalyze();
  } else if (state.page === "results") {
    pageEl.innerHTML = renderResults();
    bindResults();
  } else if (state.page === "rewrite") {
    pageEl.innerHTML = renderRewrite();
    bindRewrite();
  } else if (state.page === "build") {
    pageEl.innerHTML = renderBuild();
    bindBuild();
  } else if (state.page === "history") {
    pageEl.innerHTML = renderHistory();
  } else if (state.page === "premium") {
    pageEl.innerHTML = renderPremium();
    bindPremium();
  } else if (state.page === "privacy") {
    pageEl.innerHTML = renderPrivacy();
    bindPrivacy();
  } else {
    pageEl.innerHTML = renderAnalyze();
    bindAnalyze();
  }
}

/* ---------------- Auth ---------------- */

function renderLogin() {
  return `
  <div class="container">
    <div class="card" style="max-width: 560px; margin: 48px auto;">
      <h1>Optima</h1>
      <p class="muted">Log in or create a free account to analyze your resume.</p>

      <a class="btn secondary" href="/auth/google" style="display:block;text-align:center;margin-bottom:16px;">
        Continue with Google
      </a>

      <div class="tabs">
        <button id="tab-login" class="${state.authTab === "login" ? "active" : ""}">Log in</button>
        <button id="tab-signup" class="${state.authTab === "signup" ? "active" : ""}">Sign up</button>
      </div>

      <div id="auth-error" class="alert error hidden"></div>
      <div id="auth-success" class="alert success hidden"></div>

      <form id="auth-form">
        <label for="email">Email</label>
        <input id="email" type="email" required autocomplete="email" />
        <label for="password">Password</label>
        <input id="password" type="password" required minlength="8" autocomplete="${state.authTab === "login" ? "current-password" : "new-password"}" />
        <button type="submit" id="auth-submit">${state.authTab === "login" ? "Log in" : "Create account"}</button>
      </form>

      <hr style="border:none;border-top:1px solid var(--border);margin:20px 0;" />
      <h3>Magic link / code</h3>
      <p class="muted small">We'll email you a login link or a code, depending on your Supabase email template.</p>
      <div id="magic-error" class="alert error hidden"></div>
      <div id="magic-success" class="alert success hidden"></div>
      <form id="magic-send-form">
        <label for="magic-email">Email</label>
        <input id="magic-email" type="email" required />
        <button type="submit" class="secondary" id="magic-send-btn">Send magic link</button>
      </form>
      <form id="magic-verify-form" class="hidden">
        <label for="magic-token">Code from email</label>
        <input id="magic-token" type="text" placeholder="Enter code" />
        <button type="submit" id="magic-verify-btn">Verify code</button>
      </form>
    </div>
  </div>`;
}

function bindLogin() {
  document.getElementById("tab-login").addEventListener("click", () => { state.authTab = "login"; state.magicSent = false; document.getElementById("app").innerHTML = renderLogin(); bindLogin(); });
  document.getElementById("tab-signup").addEventListener("click", () => { state.authTab = "signup"; state.magicSent = false; document.getElementById("app").innerHTML = renderLogin(); bindLogin(); });

  document.getElementById("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = document.getElementById("email").value.trim();
    const password = document.getElementById("password").value;
    const err = document.getElementById("auth-error");
    const ok = document.getElementById("auth-success");
    err.classList.add("hidden"); ok.classList.add("hidden");
    document.getElementById("auth-submit").disabled = true;
    try {
      const path = state.authTab === "login" ? "/auth/login" : "/auth/signup";
      const res = await api(path, { method: "POST", body: { email, password } });
      try {
        const me = await api("/auth/me");
        state.user = me;
        ok.textContent = res.message || "Logged in";
        ok.classList.remove("hidden");
        setTimeout(showApp, 400);
      } catch (_) {
        ok.textContent = res.message || "Account created. Check your email to confirm it, then log in.";
        ok.classList.remove("hidden");
        document.getElementById("auth-submit").disabled = false;
      }
    } catch (ex) {
      err.textContent = ex.message;
      err.classList.remove("hidden");
      document.getElementById("auth-submit").disabled = false;
    }
  });

  document.getElementById("magic-send-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = document.getElementById("magic-email").value.trim();
    const err = document.getElementById("magic-error");
    const ok = document.getElementById("magic-success");
    err.classList.add("hidden"); ok.classList.add("hidden");
    document.getElementById("magic-send-btn").disabled = true;
    try {
      const res = await api("/auth/magic-link", { method: "POST", body: { email } });
      ok.textContent = res.message || "Sent";
      ok.classList.remove("hidden");
      state.magicSent = true;
      document.getElementById("magic-verify-form").classList.remove("hidden");
    } catch (ex) {
      err.textContent = ex.message;
      err.classList.remove("hidden");
    } finally {
      document.getElementById("magic-send-btn").disabled = false;
    }
  });

  document.getElementById("magic-verify-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = document.getElementById("magic-email").value.trim();
    const token = document.getElementById("magic-token").value.trim();
    const err = document.getElementById("magic-error");
    err.classList.add("hidden");
    try {
      await api("/auth/magic-link/verify", { method: "POST", body: { email, token, type: "email" } });
      const me = await api("/auth/me");
      state.user = me;
      showApp();
    } catch (ex) {
      err.textContent = ex.message;
      err.classList.remove("hidden");
    }
  });
}

/* ---------------- App shell ---------------- */

function bindApp() {
  document.querySelectorAll(".nav [data-page]").forEach((btn) => {
    btn.addEventListener("click", () => setPage(btn.dataset.page));
  });
  document.getElementById("logout").addEventListener("click", async () => {
    try { await api("/auth/logout", { method: "POST" }); } catch (_) {}
    state.user = null;
    showLogin();
  });
}

/* ---------------- Analyze ---------------- */

function renderAnalyze() {
  return `
  <div class="card">
    <h2>Analyze your resume</h2>
    <p class="muted">Upload your resume and paste a job description. Optima scores the match and shows what to fix.</p>
    <div id="analyze-error" class="alert error hidden"></div>
    <form id="analyze-form">
      <label for="resume">Resume (PDF or DOCX, max 5 MB)</label>
      <input id="resume" type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document" required />
      <label for="jd">Job description</label>
      <textarea id="jd" rows="10" maxlength="8000" required placeholder="Paste the full job description here"></textarea>
      <label for="job-label">Job title or company (optional)</label>
      <input id="job-label" type="text" maxlength="100" placeholder="e.g. Customer Support Specialist at Acme" />
      <button type="submit" id="analyze-btn">Analyze match</button>
    </form>
  </div>`;
}

function bindAnalyze() {
  document.getElementById("analyze-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = document.getElementById("analyze-error");
    err.classList.add("hidden");
    const file = document.getElementById("resume").files[0];
    const jd = document.getElementById("jd").value;
    const label = document.getElementById("job-label").value;
    if (!file || !jd.trim()) return;

    const formData = new FormData();
    formData.append("resume", file);
    formData.append("job_description", jd);
    formData.append("job_label", label);

    const btn = document.getElementById("analyze-btn");
    btn.disabled = true;
    btn.textContent = "Analyzing...";
    try {
      const data = await api("/api/analyze", { method: "POST", formData });
      state.analysis = data.result;
      state.overall = data.overall_score;
      state.flags = data.flags || [];
      state.resumeText = data.resume_text || "";
      state.jdText = jd;
      state.confirmableItems = data.result?.confirmable_items || [];
      state.confirmations = {};
      state.parsedResume = null;
      state.generatedResume = null;
      state.coverLetter = null;
      state.page = "results";
      renderPage();
      window.scrollTo({ top: 0 });
    } catch (ex) {
      err.textContent = ex.message;
      err.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Analyze match";
    }
  });
}

/* ---------------- Results ---------------- */

function renderResults() {
  if (!state.analysis) {
    return `<div class="card"><p class="muted">No analysis yet. <button class="secondary" onclick="setPage('analyze')">Run an analysis</button></p></div>`;
  }
  const result = state.analysis;
  const missing = (result.requirements || []).filter((r) => !r.found);
  const reqScore = requirementsScore(result);

  return `
  <div class="card">
    <h2>Your results</h2>
    ${state.warning ? `<div class="alert info">${esc(state.warning)}</div>` : ""}
    <div class="grid cols-4">
      <div class="metric"><div class="value">${state.overall}/100</div><div class="label">Overall match</div></div>
      <div class="metric"><div class="value">${reqScore}%</div><div class="label">Requirements met</div></div>
      <div class="metric"><div class="value">${result.ats_score ?? "—"}</div><div class="label">ATS score</div></div>
      <div class="metric"><div class="value">${scoreBand(state.overall)}</div><div class="label">Band</div></div>
    </div>
    <div class="progress"><div style="width:${state.overall}%"></div></div>

    <h3>Strengths</h3>
    <ul>${(result.strengths || []).map((s) => `<li>${esc(s)}</li>`).join("") || "<li class='muted'>None listed</li>"}</ul>

    <h3>Top fixes</h3>
    <ul>${(result.top_fixes || []).map((s) => `<li>${esc(s)}</li>`).join("") || "<li class='muted'>None listed</li>"}</ul>

    <h3>Missing requirements</h3>
    ${missing.length ? missing.map((r) => `
      <div class="confirm-item">
        <span class="badge ${esc(r.importance)}">${esc(r.importance)}</span>
        <strong>${esc(r.name)}</strong>
        <p class="muted small">${esc(r.suggestion || "")}</p>
      </div>`).join("") : `<p class="muted">Every requirement was found in your resume.</p>`}

    ${renderFlags(state.flags)}

    <div id="results-error" class="alert error hidden"></div>
    <div id="results-success" class="alert success hidden"></div>

    ${state.confirmableItems.length ? renderConfirmations() : `<p class="muted">No missing requirements to confirm.</p>`}

    <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:12px;">
      <button id="generate-resume">Generate tailored resume</button>
      <button class="secondary" id="new-analysis">Start new analysis</button>
    </div>
  </div>

  ${state.generatedResume ? renderGeneratedResume() : ""}
  ${state.parsedResume && state.generatedResume ? (state.coverLetter ? renderCoverLetter() : renderCoverLetterSection()) : ""}
  `;
}

function renderConfirmations() {
  return `
  <h3>Confirm missing skills / experience</h3>
  <p class="muted small">Only confirm what you can genuinely speak to. "Partially" is phrased conservatively.</p>
  ${state.confirmableItems.map((item, i) => {
    const saved = state.confirmations[i] || {};
    const response = saved.response || item.response || "no";
    return `
    <div class="confirm-item">
      <span class="badge ${esc(item.importance)}">${esc(item.importance)}</span>
      <strong>${esc(item.name)}</strong>
      <p class="muted small">${esc(item.jd_source || item.name)} · ${esc(item.category || "")}</p>
      <p class="small">${esc(item.suggestion || "")}</p>
      <div class="row">
        ${["yes", "partially", "no"].map((opt) => `
          <label><input type="radio" name="resp_${i}" value="${opt}" ${response === opt ? "checked" : ""} /> ${opt[0].toUpperCase() + opt.slice(1)}</label>
        `).join("")}
      </div>
      <label class="small muted" for="evidence_${i}">Evidence (used for Yes / Partially)</label>
      <textarea id="evidence_${i}" rows="2" placeholder="e.g. 2 years using React at my current job">${esc(saved.evidence ?? item.evidence ?? "")}</textarea>
    </div>`;
  }).join("")}`;
}

function renderFlags(flags) {
  if (!flags || !flags.length) return `<p class="muted">No remote-application flags found.</p>`;
  const score = readinessScore(flags);
  return `
  <h3>Remote application check</h3>
  <p><strong>Readiness:</strong> ${score}/100</p>
  <div class="progress"><div style="width:${score}%"></div></div>
  ${flags.map((f) => `
    <div class="confirm-item">
      <span class="badge ${esc(f.severity)}">${SEVERITY_ICON[f.severity] || ""} ${esc(f.severity)}</span>
      <strong>${esc(f.title)}</strong>
      <p class="small"><strong>Why:</strong> ${esc(f.why)}</p>
      <p class="small"><strong>Fix:</strong> ${esc(f.fix)}</p>
    </div>`).join("")}`;
}

function collectConfirmations() {
  state.confirmableItems.forEach((item, i) => {
    const checked = document.querySelector(`input[name="resp_${i}"]:checked`);
    const evidence = document.getElementById(`evidence_${i}`)?.value || "";
    state.confirmations[i] = {
      response: checked ? checked.value : "no",
      evidence,
    };
  });
}

function confirmedPayload() {
  return state.confirmableItems.map((item, i) => {
    const c = state.confirmations[i] || {};
    const response = c.response || item.response || "no";
    const isConfirmed = response === "yes" || response === "partially";
    return {
      name: item.name,
      jd_source: item.jd_source || item.name,
      category: item.category || "domain",
      importance: item.importance || "medium",
      suggestion: item.suggestion || "",
      response,
      evidence: isConfirmed ? (c.evidence || item.evidence || "") : "",
      is_confirmed: isConfirmed,
    };
  });
}

async function ensureParsedResume() {
  if (state.parsedResume) return state.parsedResume;
  const res = await api("/api/parse-resume", { method: "POST", body: { resume_text: state.resumeText } });
  state.parsedResume = res.parsed_resume;
  return state.parsedResume;
}

function renderGeneratedResume() {
  const r = state.generatedResume;
  return `
  <div class="card">
    <h2>Tailored resume</h2>
    <p class="muted small">Generated from your original resume plus confirmed items only.</p>
    <pre>${esc(JSON.stringify(r, null, 2))}</pre>
    <div style="display:flex;gap:10px;flex-wrap:wrap;">
      <button id="dl-resume-docx">Download .docx</button>
      <button class="secondary" id="dl-resume-pdf">Download .pdf</button>
    </div>
  </div>`;
}

function renderCoverLetter() {
  const cl = state.coverLetter;
  return `
  <div class="card">
    <h2>Cover letter</h2>
    <textarea id="cover-letter-text" rows="14">${esc(cl.full_text || "")}</textarea>
    <p class="muted small">Word count: ${(cl.full_text || "").split(/\s+/).filter(Boolean).length}</p>
    <button id="dl-cover-letter">Download cover letter (.docx)</button>
  </div>`;
}

function bindResults() {
  document.getElementById("new-analysis")?.addEventListener("click", () => {
    state.analysis = null; state.overall = 0; state.flags = []; state.resumeText = ""; state.jdText = "";
    state.confirmableItems = []; state.confirmations = {}; state.parsedResume = null;
    state.generatedResume = null; state.coverLetter = null; state.rewriteResult = null;
    setPage("analyze");
  });

  document.querySelectorAll('input[name^="resp_"], textarea[id^="evidence_"]').forEach((el) => {
    el.addEventListener("change", () => collectConfirmations());
    el.addEventListener("input", () => collectConfirmations());
  });
  collectConfirmations();

  document.getElementById("generate-resume")?.addEventListener("click", async () => {
    const err = document.getElementById("results-error");
    const ok = document.getElementById("results-success");
    err?.classList.add("hidden"); ok?.classList.add("hidden");
    const btn = document.getElementById("generate-resume");
    btn.disabled = true; btn.textContent = "Generating...";
    try {
      collectConfirmations();
      const parsed = await ensureParsedResume();
      const res = await api("/api/generate-resume", {
        method: "POST",
        body: {
          parsed_resume: parsed,
          job_description: state.jdText,
          confirmed_items: confirmedPayload(),
        },
      });
      state.generatedResume = res.resume;
      ok.textContent = "Resume generated. Download it below or generate a cover letter.";
      ok.classList.remove("hidden");
      renderPage();
    } catch (ex) {
      err.textContent = ex.message;
      err.classList.remove("hidden");
      btn.disabled = false; btn.textContent = "Generate tailored resume";
    }
  });

  document.getElementById("dl-resume-docx")?.addEventListener("click", async () => {
    try {
      const name = safeFileName(state.generatedResume?.full_name || "resume");
      await downloadFile("/api/export/resume/form?format=docx", state.generatedResume, `${name}_Resume.docx`);
    } catch (ex) { alert(ex.message); }
  });
  document.getElementById("dl-resume-pdf")?.addEventListener("click", async () => {
    try {
      const name = safeFileName(state.generatedResume?.full_name || "resume");
      await downloadFile("/api/export/resume/form?format=pdf", state.generatedResume, `${name}_Resume.pdf`);
    } catch (ex) { alert(ex.message); }
  });

  document.getElementById("gen-cover-letter")?.addEventListener("click", async () => {
    const err = document.getElementById("results-error");
    err?.classList.add("hidden");
    const btn = document.getElementById("gen-cover-letter");
    btn.disabled = true; btn.textContent = "Generating...";
    try {
      collectConfirmations();
      const tone = document.getElementById("cl-tone")?.value || "professional";
      const hiring = document.getElementById("cl-hiring")?.value || "";
      const why = document.getElementById("cl-why")?.value || "";
      const res = await api("/api/generate-cover-letter", {
        method: "POST",
        body: {
          parsed_resume: state.parsedResume,
          job_description: state.jdText,
          confirmed_items: confirmedPayload(),
          tone,
          hiring_manager: hiring,
          why_company: why,
        },
      });
      state.coverLetter = res.cover_letter;
      renderPage();
    } catch (ex) {
      err.textContent = ex.message;
      err.classList.remove("hidden");
      btn.disabled = false; btn.textContent = "Generate cover letter";
    }
  });

  // Keep edits, so the download and the screen always match.
  document.getElementById("cover-letter-text")?.addEventListener("input", (e) => {
    state.coverLetter.full_text = e.target.value;
  });

  document.getElementById("dl-cover-letter")?.addEventListener("click", async () => {
    try {
      if (!state.coverLetter.full_text.trim()) throw new Error("Your cover letter is empty. Add some text, then download it again.");
      const company = safeFileName(state.coverLetter?.company_name || "cover_letter");
      await downloadFile("/api/export/cover-letter/form", state.coverLetter, `${company}_Cover_Letter.docx`);
    } catch (ex) { alert(ex.message); }
  });
}

function renderCoverLetterSection() {
  return `
  <div class="card">
    <h2>Cover letter</h2>
    <div class="grid cols-2">
      <div>
        <label for="cl-tone">Tone</label>
        <select id="cl-tone">
          <option value="professional">Professional</option>
          <option value="warm">Warm</option>
          <option value="confident">Confident</option>
        </select>
      </div>
      <div>
        <label for="cl-hiring">Hiring manager name (optional)</label>
        <input id="cl-hiring" type="text" maxlength="100" />
      </div>
    </div>
    <label for="cl-why">Why this company? (optional)</label>
    <textarea id="cl-why" rows="3" maxlength="500"></textarea>
    <button id="gen-cover-letter">Generate cover letter</button>
  </div>`;
}

/* ---------------- Rewrite ---------------- */

function renderRewrite() {
  return `
  <div class="card">
    <h2>Bullet rewriter</h2>
    <p class="muted">Turn a weak bullet into stronger versions. Placeholders like [X%] keep it honest.</p>
    <div id="rewrite-error" class="alert error hidden"></div>
    <form id="rewrite-form">
      <label for="bullet">Resume bullet</label>
      <textarea id="bullet" rows="4" maxlength="500" required placeholder="Paste one bullet point"></textarea>
      <label for="job-context">Target job title (optional)</label>
      <input id="job-context" type="text" maxlength="100" />
      <button type="submit" id="rewrite-btn">Rewrite</button>
    </form>
    <div id="rewrite-result"></div>
  </div>`;
}

function bindRewrite() {
  document.getElementById("rewrite-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = document.getElementById("rewrite-error");
    const out = document.getElementById("rewrite-result");
    err.classList.add("hidden"); out.innerHTML = "";
    const bullet = document.getElementById("bullet").value.trim();
    const job_context = document.getElementById("job-context").value.trim();
    const btn = document.getElementById("rewrite-btn");
    btn.disabled = true; btn.textContent = "Rewriting...";
    try {
      const res = await api("/api/rewrite", { method: "POST", body: { bullet, job_context } });
      state.rewriteResult = res.result;
      out.innerHTML = renderRewriteResult(res.result);
      bindRewriteResult();
    } catch (ex) {
      err.textContent = ex.message;
      err.classList.remove("hidden");
    } finally {
      btn.disabled = false; btn.textContent = "Rewrite";
    }
  });
}

function renderRewriteResult(result) {
  return `
    <h3>What's weak</h3>
    <ul>${(result.problems || []).map((p) => `<li>${esc(p)}</li>`).join("")}</ul>
    <h3>Stronger versions</h3>
    ${(result.rewrites || []).map((r, i) => `
      <div class="confirm-item">
        <strong>${esc(r.approach)}</strong>
        <pre id="rewrite-${i}">${esc(r.text)}</pre>
        <button class="secondary" data-copy="rewrite-${i}">Copy</button>
      </div>`).join("")}
    <h3>Questions to find your real numbers</h3>
    <ul>${(result.metric_questions || []).map((q) => `<li>${esc(q)}</li>`).join("")}</ul>`;
}

function bindRewriteResult() {
  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const text = document.getElementById(btn.dataset.copy)?.innerText || "";
      try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; } catch (_) {}
    });
  });
}

/* ---------------- Build resume (manual) ---------------- */

function renderBuild() {
  return `
  <div class="card">
    <h2>Build a resume manually</h2>
    <p class="muted">Quick export for a simple resume. For a tailored resume, use Analyze → Generate.</p>
    <div id="build-error" class="alert error hidden"></div>
    <form id="build-form">
      <div class="grid cols-2">
        <div><label for="b-name">Full name</label><input id="b-name" required /></div>
        <div><label for="b-email">Email</label><input id="b-email" type="email" required /></div>
        <div><label for="b-phone">Phone</label><input id="b-phone" /></div>
        <div><label for="b-location">Location</label><input id="b-location" /></div>
        <div><label for="b-linkedin">LinkedIn</label><input id="b-linkedin" /></div>
        <div><label for="b-headline">Headline</label><input id="b-headline" /></div>
      </div>
      <label for="b-summary">Professional summary</label>
      <textarea id="b-summary" rows="4"></textarea>
      <label for="b-skills">Skills (comma separated)</label>
      <input id="b-skills" />
      <div style="display:flex;gap:10px;flex-wrap:wrap;">
        <button type="submit" class="secondary" id="dl-build-docx">Download .docx</button>
        <button type="button" class="secondary" id="dl-build-pdf">Download .pdf</button>
      </div>
    </form>
  </div>`;
}

function buildResumeData() {
  return {
    full_name: document.getElementById("b-name").value.trim(),
    headline: document.getElementById("b-headline").value.trim(),
    email: document.getElementById("b-email").value.trim(),
    phone: document.getElementById("b-phone").value.trim(),
    location: document.getElementById("b-location").value.trim(),
    linkedin: document.getElementById("b-linkedin").value.trim(),
    summary: document.getElementById("b-summary").value.trim(),
    jobs: [],
    education: [],
    skills: document.getElementById("b-skills").value.split(",").map((s) => s.trim()).filter(Boolean),
  };
}

function bindBuild() {
  const validate = () => {
    const name = document.getElementById("b-name").value.trim();
    const email = document.getElementById("b-email").value.trim();
    if (!name || !email) {
      const err = document.getElementById("build-error");
      err.textContent = "Please enter at least your name and email.";
      err.classList.remove("hidden");
      return false;
    }
    return true;
  };
  document.getElementById("build-form").addEventListener("submit", (e) => e.preventDefault());
  document.getElementById("dl-build-docx").addEventListener("click", async () => {
    if (!validate()) return;
    try { await downloadFile("/api/export/resume/form?format=docx", buildResumeData(), "resume.docx"); } catch (ex) { alert(ex.message); }
  });
  document.getElementById("dl-build-pdf").addEventListener("click", async () => {
    if (!validate()) return;
    try { await downloadFile("/api/export/resume/form?format=pdf", buildResumeData(), "resume.pdf"); } catch (ex) { alert(ex.message); }
  });
}

/* ---------------- Premium / payments ---------------- */

const PLAN_FEATURES = "Unlimited resume analyses, tailored resumes & cover letters, and bullet rewrites while your plan is active.";

function renderPremium() {
  const isPro = state.plan === "pro";
  const expiry = state.planExpiresAt ? new Date(state.planExpiresAt).toLocaleDateString() : "";
  return `
  <div class="card">
    <h2>Premium</h2>
    <p class="muted">Pay with Paystack (cards, bank transfer). Plans are time-limited and include unlimited usage while active.</p>
    <div id="premium-error" class="alert error hidden"></div>
    <div id="premium-status" class="alert ${isPro ? "success" : "info"}">
      ${isPro
        ? `You are on <strong>Premium</strong>${expiry ? ` — active until <strong>${esc(expiry)}</strong>` : ""}. Enjoy unlimited access.`
        : "You are on the <strong>Free</strong> plan: 3 analyses per month, 1 tailored resume and 1 cover letter per month, 30 bullet rewrites per month."}
    </div>
    <div id="plans-grid" class="grid cols-2"><p class="muted">Loading plans...</p></div>
  </div>`;
}

async function bindPremium() {
  const grid = document.getElementById("plans-grid");
  try {
    const res = await api("/api/payments/plans");
    const plans = res.plans || [];
    const symbol = plans[0]?.currency === "USD" ? "$" : "₦";
    const regionNote = res.region === "africa"
      ? "Prices shown in Naira via Paystack."
      : "Prices shown in US Dollars via Polar.";
    grid.innerHTML = `
      <p class="muted small" style="grid-column:1/-1;">${esc(regionNote)}</p>` +
      plans.map((plan) => `
      <div class="confirm-item" style="text-align:center;">
        <h3 style="margin-top:0;">${esc(plan.label)}</h3>
        <div style="font-size:28px;font-weight:700;">${symbol}${Number(plan.price).toLocaleString()}</div>
        <p class="muted small">${esc(PLAN_FEATURES)}</p>
        <button data-plan="${esc(plan.code)}" ${state.plan === "pro" ? 'class="secondary"' : ""}>
          ${state.plan === "pro" ? "Extend plan" : "Choose plan"}
        </button>
      </div>`).join("");
    grid.querySelectorAll("[data-plan]").forEach((btn) => {
      btn.addEventListener("click", () => buyPlan(btn.dataset.plan, btn));
    });
  } catch (ex) {
    grid.innerHTML = `<div class="alert error">${esc(ex.message)}</div>`;
  }
}

async function buyPlan(planCode, btn) {
  const err = document.getElementById("premium-error");
  err?.classList.add("hidden");
  if (btn) { btn.disabled = true; btn.textContent = "Redirecting to Paystack..."; }
  try {
    const res = await api("/api/payments/initialize", { method: "POST", body: { plan_code: planCode } });
    window.location.href = res.payment_url;
  } catch (ex) {
    if (err) { err.textContent = ex.message; err.classList.remove("hidden"); }
    if (btn) { btn.disabled = false; btn.textContent = "Choose plan"; }
  }
}

/* ---------------- History & privacy ---------------- */

async function loadHistory() {
  try {
    const res = await api("/api/history");
    state.history = res.analyses || [];
    const el = document.getElementById("history-list");
    if (el) el.innerHTML = renderHistoryList();
    const count = document.getElementById("history-count");
    if (count) count.textContent = `${state.history.length} saved`;
  } catch (ex) {
    const el = document.getElementById("history-list");
    if (el) el.innerHTML = `<div class="alert error">${esc(ex.message)}</div>`;
  }
}

function renderHistoryList() {
  if (!state.history.length) return `<p class="muted">No saved analyses yet.</p>`;
  return state.history.map((row) => {
    const result = row.result || {};
    const when = (row.created_at || "").slice(0, 10);
    const label = row.job_label || "Untitled job";
    return `
    <div class="history-item">
      <strong>${esc(when)} — ${esc(label)} — ${esc(row.overall_score)}/100</strong>
      <details>
        <summary class="muted small">View details</summary>
        <p class="small"><strong>Strengths:</strong></p>
        <ul>${(result.strengths || []).map((s) => `<li>${esc(s)}</li>`).join("")}</ul>
        <p class="small"><strong>Top fixes:</strong></p>
        <ul>${(result.top_fixes || []).map((s) => `<li>${esc(s)}</li>`).join("")}</ul>
        ${(row.flags || []).length ? `<p class="small"><strong>Flags:</strong> ${(row.flags || []).map((f) => esc(f.title)).join(", ")}</p>` : ""}
      </details>
    </div>`;
  }).join("");
}

function renderHistory() {
  return `
  <div class="card">
    <h2>Your past analyses <span class="muted small" id="history-count"></span></h2>
    <div id="history-list"><p class="muted">Loading...</p></div>
  </div>`;
}

function renderPrivacy() {
  return `
  <div class="card">
    <h2>Privacy</h2>
    <p>Optima does not store your resume or job description. After each analysis we save only the results (scores, suggestions and flags) so you can see your history. We also keep a simple count of how many analyses you've run this month.</p>
    <p>You can delete your saved history at any time.</p>
    <div id="privacy-error" class="alert error hidden"></div>
    <div id="privacy-success" class="alert success hidden"></div>
    <label><input type="checkbox" id="privacy-confirm" style="width:auto;" /> I understand this permanently deletes my saved analyses</label>
    <button class="danger" id="delete-history" disabled>Delete my history</button>
  </div>`;
}

function bindPrivacy() {
  const confirm = document.getElementById("privacy-confirm");
  const btn = document.getElementById("delete-history");
  confirm.addEventListener("change", () => { btn.disabled = !confirm.checked; });
  btn.addEventListener("click", async () => {
    const err = document.getElementById("privacy-error");
    const ok = document.getElementById("privacy-success");
    err.classList.add("hidden"); ok.classList.add("hidden");
    try {
      await api("/api/history", { method: "DELETE" });
      state.history = [];
      ok.textContent = "Your saved history has been deleted.";
      ok.classList.remove("hidden");
      confirm.checked = false; btn.disabled = true;
      const el = document.getElementById("history-list");
      if (el) el.innerHTML = `<p class="muted">No saved analyses yet.</p>`;
    } catch (ex) {
      err.textContent = ex.message;
      err.classList.remove("hidden");
    }
  });
}

/* ---------------- Boot ---------------- */

async function handlePaymentReturn(reference) {
  const app = document.getElementById("app");
  app.innerHTML = `
  <div class="container">
    <div class="card" style="max-width:560px;margin:48px auto;">
      <h1>Confirming payment…</h1>
      <p class="muted">Please wait while we verify your payment with Paystack.</p>
    </div>
  </div>`;

  let ok = false;
  let message = "";
  try {
    await api("/api/payments/verify?reference=" + encodeURIComponent(reference));
    ok = true;
    message = "Payment confirmed — your Premium plan is now active. Enjoy unlimited access!";
  } catch (ex) {
    message = ex.message || "We couldn't confirm your payment. If money was taken from your account, please contact support.";
  }

  app.innerHTML = `
  <div class="container">
    <div class="card" style="max-width:560px;margin:48px auto;">
      <h1>${ok ? "Payment successful" : "Payment not confirmed"}</h1>
      <div class="alert ${ok ? "success" : "error"}">${esc(message)}</div>
      <button id="payment-done">Continue to Optima</button>
    </div>
  </div>`;
  document.getElementById("payment-done").addEventListener("click", boot);
}

async function boot() {
  const params = new URLSearchParams(window.location.search);
  const reference = params.get("reference");
  if (reference) {
    // Paystack sends users back with ?reference=... — strip it so a refresh doesn't re-verify.
    history.replaceState(null, "", window.location.pathname);
    await handlePaymentReturn(reference);
    return;
  }

  try {
    const me = await api("/auth/me");
    state.user = me;
    state.plan = me.plan || "free";
    state.planExpiresAt = me.plan_expires_at || null;
    showApp();
  } catch (_) {
    showLogin();
  }
}

boot();
