"use strict";

/* ---------- Small helpers ---------- */

const app = document.getElementById("app");
const $ = (selector, from = document) => from.querySelector(selector);

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

/* Browser storage can be full or switched off, so it must never break the page. */
const box = (store) => ({
  get(key) { try { return JSON.parse(store().getItem("optima-" + key)); } catch (_) { return null; } },
  set(key, value) { try { store().setItem("optima-" + key, JSON.stringify(value)); } catch (_) {} },
  drop(key) { try { store().removeItem("optima-" + key); } catch (_) {} },
});
const kept = box(() => localStorage);     // survives signing in and paying
const visit = box(() => sessionStorage);  // gone when the tab closes

async function api(path, { method = "GET", body, form } = {}) {
  let reply;
  try {
    reply = await fetch(path, {
      method,
      credentials: "same-origin",
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: form || (body ? JSON.stringify(body) : undefined),
    });
  } catch (_) {
    throw Object.assign(new Error("We can't reach Optima. Check your internet and try again."), { status: 0 });
  }
  const isJson = (reply.headers.get("content-type") || "").includes("application/json");
  const data = isJson ? await reply.json().catch(() => ({})) : null;
  if (!reply.ok) {
    const message = typeof data?.detail === "string" ? data.detail : "Something went wrong. Please try again.";
    if (reply.status === 401) me = null;
    throw Object.assign(new Error(message), { status: reply.status });
  }
  return data;
}

function show(html) {
  app.innerHTML = html;
  drawFrame();
  window.scrollTo(0, 0);
  app.focus({ preventScroll: true });
}

function showError(error, id = "error") {
  const place = document.getElementById(id);
  if (!place) return;
  place.textContent = error.message;
  place.classList.remove("hidden");
  place.scrollIntoView({ block: "nearest" });
}
const errorBox = (id = "error") => `<p class="error hidden" id="${id}" role="alert"></p>`;
const hideError = (id = "error") => document.getElementById(id)?.classList.add("hidden");

function ask(title, text, yes) {
  const dialog = document.getElementById("ask");
  $("#ask-title").textContent = title;
  $("#ask-text").textContent = text;
  $("#ask-yes").textContent = yes;
  return new Promise((resolve) => {
    $("#ask-yes").onclick = () => { dialog.returnValue = "yes"; dialog.close("yes"); };
    $("#ask-no").onclick = () => dialog.close("no");
    dialog.onclose = () => resolve(dialog.returnValue === "yes");
    dialog.returnValue = "no";
    dialog.showModal();
  });
}

function go(route) {
  if (location.hash === "#" + route) render();
  else location.hash = route;
}

const shortDate = (value) => new Date(value).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
const jobName = (job) => [job.job_title || "CV", job.company].filter(Boolean).join(" at ");

/* ---------- What we remember ---------- */

let me = null;          // the signed-in person, or null
let settings = {};
let job = null;         // the job on screen
let turn = 0;           // goes up on every screen change, so old replies can't draw over new screens

const DRAFT_LIFE = 24 * 60 * 60 * 1000;
function getDraft() {
  const draft = kept.get("draft");
  if (!draft || Date.now() - draft.at > DRAFT_LIFE) { kept.drop("draft"); return {}; }
  return draft;
}
function setDraft(changes) { kept.set("draft", { ...getDraft(), ...changes, at: Date.now() }); }

async function loadMe() {
  try { me = await api("/api/me"); } catch (error) { if (error.status !== 401) throw error; me = null; }
}

/* ---------- Header and footer ---------- */

function drawFrame() {
  $("#nav").innerHTML = me ? `<a href="#/my-cvs">My CVs</a>` : `<a href="#/prices">Prices</a><a href="#/sign-in">Sign in</a>`;
  $("#foot").innerHTML = `
    <a href="#/prices">Prices</a><a href="#/privacy">Privacy</a>
    ${settings.support_email ? `<a href="mailto:${esc(settings.support_email)}">Contact us</a>` : ""}`;
}

/* ---------- Screen 1: upload a CV ---------- */

function homeScreen() {
  const replacing = me?.cv;
  show(`
    <div class="stack-lg">
      <div class="stack">
        <h1>${replacing ? "Choose your new CV." : "Get a CV made for the job you want."}</h1>
        <p class="soft">Give us your CV and the job advert. We rewrite your CV for that job, and we never make things up.</p>
      </div>
      <div class="stack">
        ${errorBox()}
        <input type="file" id="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document" aria-label="Your CV file" tabindex="-1" />
        <button id="upload">Upload my CV</button>
        <p class="small soft">PDF or Word. ${me ? "" : "Your first one is free. After that, from ₦1,500."}</p>
        <button class="link" id="type">No file? Paste your CV as text</button>
        <form id="paste" class="stack hidden">
          <label for="cv-text">Paste your whole CV here</label>
          <textarea id="cv-text"></textarea>
          <button type="submit">Next</button>
        </form>
      </div>
      ${replacing ? "" : `
      <section class="stack" aria-label="Example">
        <h2>What we do to your CV</h2>
        <div class="example">
          <div><b>The job asks for</b>Customer support, Zendesk</div>
          <div><b>Before</b>I was in charge of picking calls and answering customers, about 60 every day. We used Zendesk.</div>
          <div><b>After</b>Resolved about 60 <mark>customer support</mark> calls a day, recording each one in <mark>Zendesk</mark>.</div>
        </div>
        <p class="small soft">An example. Same facts, said the way employers look for them.</p>
      </section>
      <ol class="steps">
        <li>Upload your CV</li>
        <li>Paste the job advert</li>
        <li>Answer a few quick questions</li>
        <li>Download your new CV</li>
      </ol>`}
    </div>`);

  const next = (cvText, cvName) => { setDraft({ cvText, cvName }); go(replacing ? "/save-cv" : "/job"); };

  $("#upload").onclick = () => $("#file").click();
  $("#file").onchange = async (event) => {
    const file = event.target.files[0];
    if (!file) return;
    const button = $("#upload");
    hideError();
    button.disabled = true;
    button.textContent = "Reading your CV…";
    try {
      const form = new FormData();
      form.append("file", file);
      const read = await api("/api/read-cv", { method: "POST", form });
      next(read.text, read.file_name);
    } catch (error) {
      button.disabled = false;
      button.textContent = "Upload my CV";
      event.target.value = "";
      showError(error);
    }
  };
  $("#type").onclick = () => { $("#paste").classList.remove("hidden"); $("#type").classList.add("hidden"); $("#cv-text").focus(); };
  $("#paste").onsubmit = (event) => {
    event.preventDefault();
    const text = $("#cv-text").value.trim();
    if (text.length < 200) return showError(new Error("That looks too short. Please add your work and education."));
    next(text, "Pasted CV");
  };
}

async function saveCvScreen() {
  const draft = getDraft();
  if (!me || !draft.cvText) return go("/");
  waiting(["Saving your CV…"]);
  try {
    await saveDraftCv();
    go("/job");
  } catch (error) { failed(error, saveCvScreen); }
}

async function saveDraftCv() {
  const { cvText, cvName } = getDraft();
  if (!cvText) return;
  await api("/api/cv", { method: "PUT", body: { text: cvText, file_name: cvName || "" } });
  setDraft({ cvText: undefined, cvName: undefined }); // it's saved now, so don't leave it on this device
  await loadMe();
}

/* ---------- Screen 2: the job ---------- */

function jobScreen() {
  const draft = getDraft();
  if (!draft.cvText && !me?.cv) return go("/");
  const cvName = draft.cvText ? draft.cvName : me.cv.file_name;
  show(`
    <form class="stack" id="job-form">
      <h1><label for="job" style="font:inherit">Paste the job advert here.</label></h1>
      <p class="soft">Copy all of it, not just the title.</p>
      ${errorBox()}
      <textarea id="job" placeholder="Paste the advert"></textarea>
      <button type="submit">Next</button>
      <p class="small soft">Using your CV: ${esc(cvName)}. <a href="#/change-cv">Use a different one</a></p>
      ${me && me.jobs_left > 0 ? `<p class="small soft">You have ${me.jobs_left} ${me.jobs_left === 1 ? "job" : "jobs"} left.</p>` : ""}
    </form>`);
  $("#job").value = draft.job || "";
  $("#job").oninput = () => setDraft({ job: $("#job").value });
  $("#job-form").onsubmit = (event) => {
    event.preventDefault();
    const text = $("#job").value.trim();
    if (/^(https?:\/\/|www\.)\S+$/i.test(text)) return showError(new Error("We can't open links yet. Open the advert, copy all the words, and paste them here."));
    if (text.length < 150) return showError(new Error("That looks too short. Please paste the whole job advert."));
    setDraft({ job: text, ready: true });
    visit.drop("after-sign-in");
    go(me ? "/start" : "/sign-in");
  };
}

/* ---------- Screen 3: sign in ---------- */

function signInScreen() {
  if (me) return afterSignIn();
  const saving = Boolean(getDraft().ready);
  const failedBefore = visit.get("sign-in-failed");
  visit.drop("sign-in-failed");
  show(`
    <div class="stack">
      <h1>${saving ? "Where should we save your CV?" : "Sign in"}</h1>
      ${saving ? `<p class="soft">So you can come back to it, and use it again for the next job.</p>` : ""}
      <p class="error ${failedBefore ? "" : "hidden"}" id="error" role="alert">${failedBefore ? "That didn't work. Please try signing in again." : ""}</p>
      <a class="button" href="/auth/google">Continue with Google</a>
      <form id="email-form" class="stack">
        <label for="email">Or use your email</label>
        <input id="email" type="email" autocomplete="email" inputmode="email" required placeholder="you@example.com" />
        <button type="submit" class="plain">Email me a code</button>
      </form>
      <p class="small soft">By continuing you agree to how we <a href="#/privacy">look after your data</a>.</p>
    </div>`);
  $("#email-form").onsubmit = async (event) => {
    event.preventDefault();
    const email = $("#email").value.trim();
    const button = $("#email-form button");
    hideError();
    button.disabled = true;
    try {
      await api("/auth/magic-link", { method: "POST", body: { email } });
      codeScreen(email);
    } catch (error) { button.disabled = false; showError(error); }
  };
}

function codeScreen(email) {
  show(`
    <form class="stack" id="code-form">
      <h1>Check your email.</h1>
      <p class="soft">We sent a code to <b>${esc(email)}</b>. If you don't see it, look in your spam folder.</p>
      ${errorBox()}
      <label for="code">Type the code</label>
      <input id="code" class="code" inputmode="numeric" autocomplete="one-time-code" maxlength="10" required />
      <button type="submit">Next</button>
      <button type="button" class="link" id="again">Use a different email or get a new code</button>
    </form>`);
  $("#code").focus();
  $("#again").onclick = signInScreen;
  $("#code-form").onsubmit = async (event) => {
    event.preventDefault();
    const button = $("#code-form button");
    hideError();
    button.disabled = true;
    try {
      await api("/auth/magic-link/verify", { method: "POST", body: { email, token: $("#code").value.replace(/\s/g, "") } });
      await loadMe();
      afterSignIn();
    } catch (error) { button.disabled = false; showError(error); }
  };
}

function afterSignIn() {
  if (kept.get("payment")) return paymentScreen();
  const wanted = visit.get("after-sign-in");
  visit.drop("after-sign-in");
  if (wanted) return go(wanted);
  if (getDraft().ready) return go("/start");
  go(getDraft().cvText || me.cv ? "/job" : "/");
}

/* ---------- Waiting, and when things go wrong ---------- */

let waitTimer;
function waiting(messages) {
  clearInterval(waitTimer);
  let i = 0;
  show(`<div class="wait" role="status"><div class="bar"><i></i></div><h1 id="wait-text">${esc(messages[0])}</h1></div>`);
  if (messages.length > 1) {
    waitTimer = setInterval(() => {
      const text = $("#wait-text");
      if (!text || i >= messages.length - 1) return clearInterval(waitTimer);
      text.textContent = messages[++i];
    }, 7000);
  }
}

function failed(error, retry) {
  if (error.status === 401) return go("/sign-in");
  show(`
    <div class="stack">
      <h1>That didn't work.</h1>
      <p>${esc(error.message)}</p>
      <button id="retry">Try again</button>
      <a class="button plain" href="#/">Go back</a>
    </div>`);
  $("#retry").onclick = retry;
}

/* ---------- Reading the job ---------- */

async function startScreen() {
  const mine = turn;
  const draft = getDraft();
  if (!me) return go("/sign-in");
  if (!draft.job) return go("/job");
  waiting(["Reading your CV…", "Reading the job advert…", "Checking what matches…", "Nearly there…"]);
  try {
    await saveDraftCv();
    const made = await api("/api/jobs", { method: "POST", body: { job_text: draft.job } });
    kept.drop("draft");
    if (mine !== turn) return;
    job = made;
    history.replaceState(null, "", "#/cv/" + made.id); // so Back doesn't start the same job twice
    turn++;
    openJob();
  } catch (error) {
    if (mine !== turn) return;
    if (error.status === 402) { visit.set("why-pay", error.message); return go("/prices"); }
    if (error.status === 409 || error.status === 422) { visit.set("why-home", error.message); return go("/change-cv"); }
    if (error.status === 400) { setDraft({ ready: false }); go("/job"); return setTimeout(() => showError(error)); }
    failed(error, startScreen);
  }
}

/* ---------- Screens 4 and 5: questions, then the CV ---------- */

async function jobPage(id) {
  const mine = turn;
  if (!me) { visit.set("after-sign-in", "/cv/" + id); return go("/sign-in"); }
  if (job?.id !== id) {
    waiting(["Opening your CV…"]);
    try { job = await api("/api/jobs/" + id); } catch (error) {
      if (mine === turn) failed(error, () => jobPage(id));
      return;
    }
    if (mine !== turn) return;
  }
  openJob();
}

function openJob() {
  if (job.status === "ready") return cvScreen();
  if (job.status === "writing") return waitForCv();
  const saved = visit.get("answers-" + job.id) || [];
  if (job.place_warning && !visit.get("place-ok-" + job.id)) return placeScreen();
  questionScreen(Math.min(saved.length, job.questions.length));
}

function placeScreen() {
  show(`
    <div class="stack">
      <h1>This job may not hire where you live.</h1>
      <p>It looks like you need to be in <b>${esc(job.place_warning.places)}</b>. The advert says:</p>
      <p class="note">“${esc(job.place_warning.quote)}”</p>
      <button id="other">Try a different job</button>
      <button class="plain" id="carry-on">Carry on anyway</button>
      <p class="small soft">This hasn't used up one of your jobs.</p>
    </div>`);
  $("#other").onclick = () => go("/job");
  $("#carry-on").onclick = () => { visit.set("place-ok-" + job.id, true); openJob(); };
}

function questionScreen(index) {
  const key = "answers-" + job.id;
  const answers = visit.get(key) || [];
  const total = job.questions.length;
  if (index >= total) return writeCv(answers);

  const keep = (answer, detail = "") => {
    answers[index] = { answer, detail };
    visit.set(key, answers.slice(0, index + 1));
    questionScreen(index + 1);
  };
  const back = `${index > 0 ? `<button class="link" id="back">Back</button>` : ""}`;

  show(`
    <div class="stack-lg">
      ${index === 0 && job.wanted ? `<p class="note">You match <b>${job.matched} of ${job.wanted}</b> things they want. ${total === 1 ? "One quick question." : `${total} quick questions.`}</p>` : ""}
      <div class="stack">
        <p class="soft small">Question ${index + 1} of ${total}</p>
        <h1>${esc(job.questions[index])}</h1>
      </div>
      <div class="answers">
        <button class="plain" data-answer="yes">Yes</button>
        <button class="plain" data-answer="little">A little</button>
        <button class="plain" data-answer="no">No</button>
      </div>
      <p class="small soft">Only say Yes to things you could talk about in an interview.</p>
      ${back}
    </div>`);
  $("#back") && ($("#back").onclick = () => questionScreen(index - 1));
  document.querySelectorAll("[data-answer]").forEach((button) => {
    button.onclick = () => (button.dataset.answer === "no" ? keep("no") : detail(button.dataset.answer));
  });

  function detail(answer) {
    show(`
      <form class="stack" id="detail-form">
        <p class="soft small">${esc(job.questions[index])} <b>${answer === "yes" ? "Yes" : "A little"}</b></p>
        <h1><label for="detail" style="font:inherit">${answer === "yes" ? "Great. Where was this?" : "Where was this?"}</label></h1>
        <p class="soft">One line is enough. For example: “At my last job, for about 2 years.”</p>
        <input id="detail" maxlength="600" autocomplete="off" />
        <button type="submit">Next</button>
        <button type="button" class="plain" id="skip">Skip</button>
        <button type="button" class="link" id="undo">Back</button>
      </form>`);
    $("#detail").focus();
    $("#detail-form").onsubmit = (event) => { event.preventDefault(); keep(answer, $("#detail").value.trim()); };
    $("#skip").onclick = () => keep(answer);
    $("#undo").onclick = () => questionScreen(index);
  }
}

const WRITING = ["Matching your CV to the job…", "Writing your new CV…", "Checking every fact…", "Nearly there…"];

async function writeCv(answers) {
  const mine = turn;
  const id = job.id;
  waiting(WRITING);
  try {
    job = await api(`/api/jobs/${id}/write`, { method: "POST", body: { answers } });
    if (mine !== turn) return;
    if (job.status === "writing") return waitForCv();
    finished();
  } catch (error) {
    if (mine !== turn) return;
    if (error.status === 402) { visit.set("why-pay", error.message); visit.set("return-to", "/cv/" + id); return go("/prices"); }
    if (error.status === 409) return go("/change-cv");
    // The internet may have dropped while the CV was still being written, so look before giving up.
    if (error.status === 0 || error.status === 504) return waitForCv(error);
    failed(error, () => writeCv(answers));
  }
}

async function waitForCv(lastError) {
  const mine = turn;
  const id = job.id;
  if (!$(".wait")) waiting(WRITING);
  for (let tries = 0; tries < 70 && mine === turn; tries++) {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    if (mine !== turn) return;
    let latest;
    try { latest = await api("/api/jobs/" + id); } catch (error) { lastError = error; if (error.status) break; continue; }
    if (mine !== turn) return;
    job = latest;
    if (job.status === "ready") return finished();
    if (job.status === "questions") break;
  }
  if (mine !== turn) return;
  const answers = visit.get("answers-" + id) || [];
  failed(lastError || new Error("This is taking longer than it should. Your answers are saved."),
    () => (answers.length >= job.questions.length ? writeCv(answers) : openJob()));
}

function finished() {
  visit.drop("answers-" + job.id);
  loadMe().then(drawFrame).catch(() => {});
  cvScreen(true);
}

/* ---------- Saving edits ---------- */

let saveTimer, pending = {}, saving = Promise.resolve();

function saveSoon(changes) {
  Object.assign(pending, changes);
  setSaved("Saving…");
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveNow, 900);
}
function saveNow() {
  clearTimeout(saveTimer);
  if (!Object.keys(pending).length) return saving;
  const body = pending, id = job.id;
  pending = {};
  saving = saving.catch(() => {}).then(() => api("/api/jobs/" + id, { method: "PATCH", body })).then(
    () => setSaved("Saved"),
    (error) => { if (job?.id === id) pending = { ...body, ...pending }; setSaved("Not saved yet. " + error.message); throw error; });
  saving.catch(() => {});
  return saving;
}
function setSaved(text) { const place = $("#saved"); if (place) place.textContent = text; }

/* ---------- Screen 5: the CV ---------- */

function cvScreen(isNew) {
  const cv = job.resume;
  const full = (list) => (list || []).filter((line) => line.trim());
  cv.jobs.forEach((j) => { j.bullets = full(j.bullets); });
  cv.certifications = full(cv.certifications);
  cv.projects = full(cv.projects);

  const line = (path, value, hint, tag = "span") =>
    `<${tag} data-path="${path}" data-hint="${esc(hint)}" contenteditable="true" role="textbox" aria-label="${esc(hint)}" spellcheck="true">${esc(value)}</${tag}>`;
  const dot = ` <span class="dot">·</span> `;
  const list = (name, items, hint) => items.length ? `<h2>${name[0].toUpperCase() + name.slice(1)}</h2><ul>${items.map((x, i) => `<li>${line(`${name}.${i}`, x, hint)}</li>`).join("")}</ul>` : "";

  show(`
    <div class="stack-lg">
      <div class="stack">
        <h1>${isNew ? "Your CV is ready." : "Your CV"}</h1>
        <p class="soft">${esc(jobName(job))}. Tap any words to change them. <span id="saved" role="status"></span></p>
      </div>
      <div class="two">
        <button data-get="cv.pdf">Download PDF</button>
        <button class="plain" data-get="cv.docx">Download Word</button>
      </div>
      ${errorBox()}
      <article class="page" aria-label="Your CV">
        ${line("full_name", cv.full_name, "Add your name", "div").replace("<div", `<div class="name"`)}
        ${line("headline", cv.headline, "Add your job title", "div")}
        <p class="contact">${[["email", "Add email"], ["phone", "Add phone"], ["location", "Add city and country"], ["linkedin", "Add LinkedIn"]].map(([f, hint]) => line(f, cv[f], hint)).join(dot)}</p>
        <h2>About me</h2>
        ${line("summary", cv.summary, "Add two lines about yourself", "div")}
        ${cv.jobs.length ? `<h2>Work</h2>` : ""}
        ${cv.jobs.map((j, i) => `
          <p class="job">${line(`jobs.${i}.title`, j.title, "Job title")}, ${line(`jobs.${i}.company`, j.company, "Employer")}</p>
          <p>${line(`jobs.${i}.start`, j.start, "Start date")} – ${line(`jobs.${i}.end`, j.end, "End date")}${j.location ? dot + line(`jobs.${i}.location`, j.location, "Place") : ""}</p>
          <ul>${j.bullets.map((b, k) => `<li>${line(`jobs.${i}.bullets.${k}`, b, "Empty line. It won't be in your CV")}</li>`).join("")}</ul>`).join("")}
        ${cv.education.length ? `<h2>Education</h2>` : ""}
        ${cv.education.map((s, i) => `<p>${line(`education.${i}.qualification`, s.qualification, "Course")}, ${line(`education.${i}.institution`, s.institution, "School")}${dot}${line(`education.${i}.year`, s.year, "Year")}</p>`).join("")}
        <h2>Skills</h2>
        ${line("skills", cv.skills.join(", "), "Add your skills, with commas between them", "div")}
        ${list("certifications", cv.certifications, "Empty line. It won't be in your CV")}
        ${list("projects", cv.projects, "Empty line. It won't be in your CV")}
      </article>
      ${job.changes.length ? `<section class="stack"><h2>What we changed</h2><ul class="changes">${job.changes.map((c) => `<li>${esc(c)}</li>`).join("")}</ul></section>` : ""}
      <p class="note">Please read it once before you send it. It should all be true.</p>
      <section id="letter" class="stack"></section>
      <a class="button plain" href="#/job">Make a CV for another job</a>
    </div>`);

  document.querySelectorAll("[data-path]").forEach((element) => {
    element.onkeydown = (event) => { if (event.key === "Enter") { event.preventDefault(); element.blur(); } };
    element.onpaste = (event) => {
      event.preventDefault();
      const text = event.clipboardData.getData("text/plain").replace(/\s+/g, " ");
      document.execCommand("insertText", false, text);
    };
    element.oninput = () => {
      if (!element.textContent.trim()) element.textContent = ""; // lets the hint show again
      setPath(cv, element.dataset.path, element.textContent.replace(/\s+/g, " ").trim());
      saveSoon({ resume: cv });
    };
  });
  bindDownloads();
  drawLetter();
}

function setPath(target, path, value) {
  if (path === "skills") { target.skills = value.split(",").map((s) => s.trim()).filter(Boolean); return; }
  const keys = path.split(".");
  const last = keys.pop();
  keys.reduce((part, key) => part[key], target)[last] = value;
}

function bindDownloads() {
  document.querySelectorAll("[data-get]").forEach((button) => {
    button.onclick = async () => {
      const where = button.dataset.get.startsWith("letter") ? "letter-error" : "error";
      const words = button.textContent;
      const url = `/api/jobs/${job.id}/download/${button.dataset.get}`;
      hideError(where);
      button.disabled = true;
      button.textContent = "Getting it ready…";
      try {
        await saveNow();
        await api(url);       // shows any problem here, instead of on a blank page
        location.href = url;  // then the browser downloads it in its own way
      } catch (error) { showError(error, where); }
      button.disabled = false;
      button.textContent = words;
    };
  });
}

function drawLetter() {
  const place = $("#letter");
  if (job.letter_text == null) {
    place.innerHTML = `${errorBox("letter-error")}<button id="write-letter">Write my cover letter</button><p class="small soft">It comes with this job. No extra cost.</p>`;
    $("#write-letter").onclick = async () => {
      const button = $("#write-letter"), id = job.id;
      hideError("letter-error");
      button.disabled = true;
      button.textContent = "Writing your letter…";
      try {
        await saveNow();
        const latest = await api(`/api/jobs/${id}/letter`, { method: "POST" });
        if (job?.id !== id) return;
        job.letter_text = latest.letter_text;
        if ($("#letter")) { drawLetter(); $("#letter").scrollIntoView({ behavior: "smooth" }); }
      } catch (error) {
        button.disabled = false;
        button.textContent = "Write my cover letter";
        showError(error, "letter-error");
      }
    };
    return;
  }
  place.innerHTML = `
    <h2><label for="letter-text" style="font:inherit">Your cover letter</label></h2>
    <textarea id="letter-text" rows="16"></textarea>
    ${errorBox("letter-error")}
    <div class="two">
      <button data-get="letter.pdf">Download PDF</button>
      <button class="plain" data-get="letter.docx">Download Word</button>
    </div>`;
  $("#letter-text").value = job.letter_text;
  $("#letter-text").oninput = (event) => { job.letter_text = event.target.value; saveSoon({ letter_text: job.letter_text }); };
  bindDownloads();
}

/* ---------- My CVs ---------- */

async function myCvsScreen() {
  const mine = turn;
  if (!me) { visit.set("after-sign-in", "/my-cvs"); return go("/sign-in"); }
  waiting(["Opening your CVs…"]);
  let jobs;
  try { [{ jobs }] = await Promise.all([api("/api/jobs"), loadMe()]); } catch (error) {
    if (mine === turn) failed(error, myCvsScreen);
    return;
  }
  if (mine !== turn) return;
  const left = `${me.jobs_left} ${me.jobs_left === 1 ? "job" : "jobs"} left`;
  show(`
    <div class="stack-lg">
      <h1>My CVs</h1>
      ${errorBox()}
      <a class="button" href="#/${me.cv ? "job" : ""}">Make a CV for a job</a>
      <section>
        ${jobs.map((j) => `
          <div class="row">
            <b>${esc(jobName(j))}</b>
            <p class="small soft">${shortDate(j.created_at)}${j.status === "ready" ? "" : " · Not finished"}</p>
            <div class="actions">
              <a class="link" href="#/cv/${esc(j.id)}">${j.status === "ready" ? "Open" : "Finish"}</a>
              <button class="link red" data-delete="${esc(j.id)}">Delete</button>
            </div>
          </div>`).join("") || `<p class="soft">Nothing here yet.</p>`}
      </section>
      <section class="stack">
        <h2>The CV we use for every job</h2>
        ${me.cv ? `
          <p>${esc(me.cv.file_name)} <span class="soft">· saved ${shortDate(me.cv.updated_at)}</span></p>
          <div class="actions" style="display:flex;gap:22px"><a class="link" href="#/change-cv">Change it</a><button class="link red" id="delete-cv">Delete it</button></div>`
        : `<p class="soft">You haven't saved one.</p>`}
      </section>
      <section class="stack">
        <h2>Your account</h2>
        <p>${esc(me.email)}<br /><span class="soft">${me.plan === "pro" ? `Your pass ends ${shortDate(me.expires_at)}. ${left}.` : `No pass. ${left}.`}</span></p>
        <a class="button plain" href="#/prices">${me.plan === "pro" ? "Add another pass" : "Get a pass"}</a>
        <div>
          <button class="link" id="sign-out">Sign out</button><br />
          <button class="link red" id="delete-all">Delete all my CVs and letters</button><br />
          <button class="link red" id="delete-account">Delete my account</button>
        </div>
      </section>
    </div>`);

  const remove = async (question, path, after) => {
    if (!(await ask(...question))) return;
    hideError();
    try { await api(path, { method: "DELETE" }); await after(); } catch (error) { showError(error); }
  };
  document.querySelectorAll("[data-delete]").forEach((button) => {
    button.onclick = () => remove(["Delete this CV?", "The CV and its cover letter will be gone for good.", "Delete"],
      "/api/jobs/" + button.dataset.delete, () => { if (job?.id === button.dataset.delete) job = null; return myCvsScreen(); });
  });
  $("#delete-cv") && ($("#delete-cv").onclick = () => remove(
    ["Delete your saved CV?", "You'll need to upload it again for your next job. The CVs you already made will stay.", "Delete"], "/api/cv", myCvsScreen));
  $("#delete-all").onclick = () => remove(
    ["Delete everything?", "Your saved CV, every CV we made and every cover letter will be gone for good. Your account and any pass will stay.", "Delete everything"],
    "/api/data", () => { job = null; kept.drop("draft"); return myCvsScreen(); });
  $("#delete-account").onclick = () => remove(
    ["Delete your account?", "All your CVs and letters will be gone for good. You'll also lose any time left on your pass.", "Delete my account"],
    "/api/account", signedOut);
  $("#sign-out").onclick = async () => { try { await api("/auth/logout", { method: "POST" }); } catch (_) {} signedOut(); };
}

function signedOut() {
  me = null; job = null; pending = {};
  kept.drop("draft"); kept.drop("payment");
  try { sessionStorage.clear(); } catch (_) {}
  go("/");
}

/* ---------- Prices and paying ---------- */

async function pricesScreen(currency) {
  const mine = turn;
  const why = visit.get("why-pay");
  let plans;
  try { plans = await api("/api/payments/plans"); } catch (error) { if (mine === turn) failed(error, () => pricesScreen(currency)); return; }
  if (mine !== turn) return;
  currency = currency || plans.first;
  const sign = currency === "USD" ? "$" : "₦";
  const both = Object.keys(plans.prices).length > 1;
  show(`
    <div class="stack-lg">
      <div class="stack">
        <h1>${why ? "Get a pass to carry on." : "Prices"}</h1>
        <p class="soft">${why ? esc(why) + (getDraft().job ? " The advert you pasted is saved." : "") : "Your first job is free: the CV, the cover letter and the downloads."}</p>
      </div>
      ${both ? `<div class="switch"><button data-currency="NGN" aria-pressed="${currency === "NGN"}">Pay in naira</button><button data-currency="USD" aria-pressed="${currency === "USD"}">Pay in dollars</button></div>` : ""}
      ${errorBox()}
      ${plans.prices[currency].map((plan) => `
        <div class="pass stack">
          <h2>${esc(plan.label)}</h2>
          <p class="price">${sign}${Number(plan.price).toLocaleString("en")}</p>
          <p>Up to ${plan.jobs} jobs. Each one gets its own CV and cover letter.</p>
          <button data-plan="${esc(plan.code)}">Get ${esc(plan.label)}</button>
        </div>`).join("")}
      <p class="small soft">You pay once. It does not renew by itself.</p>
    </div>`);
  document.querySelectorAll("[data-currency]").forEach((b) => { b.onclick = () => { turn++; pricesScreen(b.dataset.currency); }; });
  document.querySelectorAll("[data-plan]").forEach((button) => {
    button.onclick = async () => {
      if (!me) { visit.set("after-sign-in", "/prices"); return go("/sign-in"); }
      const words = button.textContent;
      hideError();
      button.disabled = true;
      button.textContent = "Opening payment page…";
      try {
        const { payment_url } = await api("/api/payments/initialize", { method: "POST", body: { plan_code: button.dataset.plan, currency } });
        location.href = payment_url;
      } catch (error) {
        button.disabled = false;
        button.textContent = words;
        if (error.status === 401) { visit.set("after-sign-in", "/prices"); return go("/sign-in"); }
        showError(error);
      }
    };
  });
}
/* Coming back from a payment page can show the old screen with its button still switched off. */
window.addEventListener("pageshow", (event) => { if (event.persisted) render(); });

async function paymentScreen() {
  const mine = ++turn;
  const reference = kept.get("payment");
  waiting(["Checking your payment…"]);
  let title = "Thank you. Your pass is ready.", text = "", worked = true;
  try {
    await api("/api/payments/verify?reference=" + encodeURIComponent(reference));
    kept.drop("payment");
    visit.drop("why-pay");
    await loadMe();
    text = `It ends ${shortDate(me.expires_at)}. You have ${me.jobs_left} jobs left.`;
  } catch (error) {
    if (error.status === 401) return go("/sign-in"); // the reference is kept, so this carries on after signing in
    worked = false;
    title = "We couldn't confirm that payment.";
    text = error.message;
    if (error.status === 400) kept.drop("payment");
  }
  if (mine !== turn) return;
  show(`
    <div class="stack">
      <h1>${title}</h1>
      <p>${esc(text)}</p>
      <button id="next">${worked ? "Carry on" : kept.get("payment") ? "Check again" : "Back to prices"}</button>
    </div>`);
  $("#next").onclick = () => {
    if (!worked) return kept.get("payment") ? paymentScreen() : go("/prices");
    const back = visit.get("return-to");
    visit.drop("return-to");
    job = null;
    go(back || (getDraft().ready ? "/start" : me.cv ? "/job" : "/"));
  };
}

/* ---------- Privacy ---------- */

function privacyScreen() {
  show(`
    <div class="stack">
      <h1>How we look after your data</h1>
      <h2>What we keep</h2>
      <ul>
        <li>Your email address</li>
        <li>The words in the CV you give us. We don't keep the file itself</li>
        <li>The job adverts you paste, your answers, and the CVs and cover letters we make</li>
        <li>A record of your payments. We never see your card number</li>
      </ul>
      <h2>What we use it for</h2>
      <p>To make your CVs and cover letters, and to let you open and download them again.</p>
      <h2>Who else handles it</h2>
      <ul>
        <li><b>OpenAI</b> receives your CV, the advert and your answers, to help write your CV and letter</li>
        <li><b>Supabase</b> stores your data and signs you in</li>
        <li><b>Render</b> runs this website</li>
        <li><b>Paystack</b> and <b>Polar</b> take payments</li>
        <li><b>ipapi.co</b> may be sent your internet address, to choose naira or dollars</li>
      </ul>
      <h2>How to delete it</h2>
      <p>Open <a href="#/my-cvs">My CVs</a>. You can delete one CV, all of them, or your whole account. It happens straight away. Otherwise we keep it until you delete it.</p>
      <h2>On a shared computer</h2>
      <p>Until you sign in, your CV waits in this browser for up to a day. Signing out clears it.</p>
      ${settings.support_email ? `<p>Questions? Write to <a href="mailto:${esc(settings.support_email)}">${esc(settings.support_email)}</a>.</p>` : ""}
    </div>`);
}

/* ---------- Choosing the screen ---------- */

function render() {
  turn++;
  clearInterval(waitTimer);
  if (Object.keys(pending).length) saveNow();
  const route = location.hash.replace(/^#/, "") || "/";
  const cv = route.match(/^\/cv\/([\w-]+)$/);
  if (cv) return jobPage(cv[1]);
  switch (route) {
    case "/": return me?.cv && !getDraft().cvText ? jobScreen() : homeScreen();
    case "/change-cv": {
      homeScreen();
      const why = visit.get("why-home");
      visit.drop("why-home");
      if (why) showError(new Error(why));
      return;
    }
    case "/save-cv": return saveCvScreen();
    case "/job": return jobScreen();
    case "/sign-in": return signInScreen();
    case "/start": return startScreen();
    case "/my-cvs": return myCvsScreen();
    case "/prices": return pricesScreen();
    case "/privacy": return privacyScreen();
    default: return go("/");
  }
}
window.addEventListener("hashchange", () => {
  if (!["#/prices"].includes(location.hash)) visit.drop("why-pay");
  render();
});
window.addEventListener("beforeunload", (event) => { if (Object.keys(pending).length) event.preventDefault(); });

async function boot() {
  const query = new URLSearchParams(location.search);
  const reference = query.get("reference");
  if (reference) kept.set("payment", reference);
  if (query.get("signin") === "failed") visit.set("sign-in-failed", true);
  if (location.pathname !== "/" || location.search) history.replaceState(null, "", "/" + (query.get("signin") ? "#/sign-in" : location.hash));

  waiting(["Opening Optima…"]);
  try {
    [settings] = await Promise.all([api("/api/settings"), loadMe()]);
  } catch (error) { return failed(error, boot); }
  if (reference || (me && kept.get("payment"))) return paymentScreen();
  if (me && !location.hash && (getDraft().ready || visit.get("after-sign-in"))) return afterSignIn(); // back from Google
  render();
}
boot();
