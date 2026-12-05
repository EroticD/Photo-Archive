/* SPDX-License-Identifier: GPL-3.0-or-later
 * Copyright (C) 2026 Photo Archive contributors
 */

/* Photo archive — admin.
   No framework and no build step: talks to the API on the same origin,
   uploads with XHR (for per-file progress), tags with debounce and publishes. */

(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  const PATCH_DELAY = 600;
  const MAX_UPLOAD_BYTES = 80 * 1024 * 1024;
  const UPLOAD_CONCURRENCY = 3;
  const RECEIPTS_KEY = "bb-admin-receipts";

  class ApiError extends Error {
    constructor(message, status) {
      super(message);
      this.name = "ApiError";
      this.status = status || 0;
    }
  }

  const state = {
    authed: false,
    user: null,
    albums: [],
    albumBySlug: new Map(),
    items: [],
    cards: new Map(),
    receipts: [],
    publishing: false,
  };

  const el = {};

  let activeUploads = 0;
  const uploadQueue = [];
  let siteTitle = "Photo archive";

  const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });

  /* ---------- small helpers ---------- */

  const fmtSize = (bytes) => {
    const n = Number(bytes);
    if (!n || n < 0) return "";
    if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} kB`;
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  };

  const fmtDims = (w, h) => (w && h ? `${w} × ${h}` : "");

  const fmtTime = (iso) => {
    const d = iso ? new Date(iso) : new Date();
    return Number.isNaN(d.getTime()) ? "" : timeFmt.format(d);
  };

  const stemOf = (name) => String(name || "").replace(/\.[^./\\]+$/, "");

  const albumTitle = (slug) => {
    const album = state.albumBySlug.get(slug);
    return album ? album.title : slug || "";
  };

  const parseTags = (value) => {
    const seen = new Set();
    const out = [];
    for (const part of String(value || "").split(",")) {
      const tag = part.trim().replace(/\s+/g, " ");
      if (!tag) continue;
      const key = tag.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(tag);
    }
    return out;
  };

  const hexToRgba = (hex, alpha) => {
    const raw = hex.replace("#", "");
    const full = raw.length === 3 ? raw.split("").map((c) => c + c).join("") : raw;
    const num = parseInt(full.slice(0, 6), 16);
    if (Number.isNaN(num)) return `rgba(150, 185, 211, ${alpha})`;
    return `rgba(${(num >> 16) & 255}, ${(num >> 8) & 255}, ${num & 255}, ${alpha})`;
  };

  const defaultMessage = (status) => {
    switch (status) {
      case 400: return "The request was missing something the server needed.";
      case 401: return "Wrong email or password.";
      case 404: return "Could not find the photo — it may already have been published or deleted.";
      case 413: return "The file is too large. Maximum 80 MB.";
      case 415: return "This file type is not supported. Use JPEG, PNG, WebP or TIFF.";
      case 429: return "Too many attempts. Try again in a minute.";
      default: return status >= 500 ? "Something went wrong on the server. Try again." : `Something went wrong (HTTP ${status}).`;
    }
  };

  function toast(message) {
    el.toast.textContent = message;
    el.toast.classList.add("is-on");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.toast.classList.remove("is-on"), 2800);
  }

  function announce(message) {
    el.live.textContent = "";
    // The small delay makes screen readers pick up repeated messages.
    setTimeout(() => { el.live.textContent = message; }, 40);
  }

  /* ---------- API ---------- */

  async function api(path, { method = "GET", headers, body, auth = true, ...rest } = {}) {
    let res;
    try {
      res = await fetch(path, {
        method,
        headers,
        body,
        credentials: "same-origin",
        cache: "no-store",
        ...rest,
      });
    } catch {
      throw new ApiError("Could not reach the server. Check your network and try again.", 0);
    }

    let data = null;
    const type = res.headers.get("content-type") || "";
    if (type.includes("application/json")) {
      try { data = await res.json(); } catch { data = null; }
    }

    if (res.status === 401 && auth) {
      showLogin("Your session has expired. Log in again.");
    }
    if (!res.ok) {
      const message = data && typeof data.error === "string" && data.error ? data.error : defaultMessage(res.status);
      throw new ApiError(message, res.status);
    }
    return data || {};
  }

  /* ---------- startup ---------- */

  async function boot() {
    el.boot = $("#boot-view");
    el.login = $("#login-view");
    el.app = $("#app-view");
    el.main = $("#adm-main");
    el.brand = $("#adm-brand");
    el.brandName = $("#adm-brand-name");
    el.logout = $("#logout");
    el.user = $("#adm-user");
    el.loginForm = $("#login-form");
    el.email = $("#email");
    el.password = $("#password");
    el.loginError = $("#login-error");
    el.loginBtn = $("#login-btn");
    el.album = $("#album");
    el.drop = $("#drop");
    el.file = $("#file");
    el.uploads = $("#uploads");
    el.uploadSummary = $("#upload-summary");
    el.pending = $("#pending");
    el.pendingEmpty = $("#pending-empty");
    el.pendingCount = $("#pending-count");
    el.publishAll = $("#publish-all");
    el.cards = el.pending;
    el.receiptsSection = $("#receipts-section");
    el.receipts = $("#receipts");
    el.receiptsCount = $("#receipts-count");
    el.clearReceipts = $("#clear-receipts");
    el.statPending = $("#stat-pending");
    el.statPublished = $("#stat-published");
    el.toast = $("#toast");
    el.live = $("#live");
    el.confirm = $("#confirm");
    el.confirmTitle = $("#confirm-title");
    el.confirmText = $("#confirm-text");
    el.confirmOk = $("#confirm-ok");
    el.cardTpl = $("#card-tpl");
    el.uploadTpl = $("#upload-tpl");
    el.receiptTpl = $("#receipt-tpl");

    bindEvents();
    loadSite();

    try {
      const session = await api("/api/session", { auth: false });
      if (session && session.authenticated) await enterApp(session.user);
      else showLogin();
    } catch (err) {
      showLogin(err.status ? err.message : "Could not reach the server. Try reloading the page.");
    }
  }

  async function loadSite() {
    try {
      const res = await fetch("site.json", { cache: "no-cache" });
      if (!res.ok) return;
      const site = await res.json();
      if (site && site.title) {
        siteTitle = site.title;
        if (el.brandName) el.brandName.textContent = site.title;
        if (!state.authed) document.title = `Log in — ${site.title}`;
        else document.title = `Admin — ${site.title}`;
      }
      if (site && typeof site.accent === "string" && /^#[0-9a-f]{3,8}$/i.test(site.accent)) {
        document.documentElement.style.setProperty("--accent", site.accent);
        document.documentElement.style.setProperty("--accent-dim", hexToRgba(site.accent, 0.16));
      }
    } catch {
      /* site.json is a cosmetic bonus; admin should work without it */
    }
  }

  function bindEvents() {
    el.loginForm.addEventListener("submit", onLogin);
    el.email.addEventListener("input", () => setLoginError(""));
    el.password.addEventListener("input", () => setLoginError(""));
    el.logout.addEventListener("click", onLogout);

    el.album.addEventListener("change", () => {
      try { localStorage.setItem("bb-admin-album", el.album.value); } catch { /* private mode */ }
    });

    el.file.addEventListener("change", () => {
      const files = [...el.file.files];
      el.file.value = "";
      enqueueFiles(files);
    });

    for (const type of ["dragenter", "dragover"]) {
      el.drop.addEventListener(type, (e) => {
        e.preventDefault();
        e.stopPropagation();
        el.drop.classList.add("is-drag");
      });
    }
    for (const type of ["dragleave", "dragend"]) {
      el.drop.addEventListener(type, (e) => {
        if (type === "dragleave" && e.relatedTarget && el.drop.contains(e.relatedTarget)) return;
        el.drop.classList.remove("is-drag");
      });
    }
    el.drop.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      el.drop.classList.remove("is-drag");
      const files = e.dataTransfer ? [...e.dataTransfer.files] : [];
      enqueueFiles(files);
    });

    // Prevent a miss on the drop zone from opening the file in the browser.
    document.addEventListener("dragover", (e) => {
      if (!e.target.closest || !e.target.closest(".adm-drop")) e.preventDefault();
    });
    document.addEventListener("drop", (e) => {
      if (!e.target.closest || !e.target.closest(".adm-drop")) e.preventDefault();
    });

    el.publishAll.addEventListener("click", () => {
      publishItems(state.items.map((item) => item.id));
    });

    el.clearReceipts.addEventListener("click", () => {
      state.receipts = [];
      saveReceipts();
      renderReceipts();
      updateStats();
      toast("The receipts list has been cleared.");
    });

    window.addEventListener("beforeunload", (e) => {
      if (state.items.some((item) => item._dirty || item._saving)) {
        e.preventDefault();
        e.returnValue = "";
      }
    });
  }

  /* ---------- login ---------- */

  async function onLogin(e) {
    e.preventDefault();
    const email = el.email.value.trim();
    const password = el.password.value;

    if (!email) {
      setLoginError("Enter your email address.");
      el.email.focus();
      return;
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      setLoginError("That email address does not look right.");
      el.email.focus();
      return;
    }
    if (!password) {
      setLoginError("Enter your password.");
      el.password.focus();
      return;
    }

    el.loginBtn.disabled = true;
    el.loginBtn.textContent = "Logging in …";
    setLoginError("");
    try {
      const data = await api("/api/login", {
        method: "POST",
        auth: false,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      el.password.value = "";
      await enterApp(data && data.user);
      toast("Logged in.");
      announce("Logged in. The admin page is ready.");
    } catch (err) {
      const message = err.status === 429
        ? "Too many attempts. Try again in a minute."
        : (err.message || "Login failed.");
      setLoginError(message);
      announce(message);
      if (err.status === 401) el.password.select();
      el.password.focus();
    } finally {
      el.loginBtn.disabled = false;
      el.loginBtn.textContent = "Log in";
    }
  }

  async function onLogout() {
    el.logout.disabled = true;
    try {
      await api("/api/logout", { method: "POST", auth: false });
    } catch {
      /* the cookie may already be gone */
    }
    el.logout.disabled = false;
    clearUploads();
    state.items = [];
    state.cards.clear();
    state.receipts = [];
    saveReceipts();
    renderPending();
    renderReceipts();
    showLogin();
    document.dispatchEvent(new CustomEvent("bb:logout"));
    toast("Logged out.");
  }

  function setLoginError(message) {
    el.loginError.textContent = message || "";
    el.loginError.hidden = !message;
  }

  function showLogin(message) {
    state.authed = false;
    state.user = null;
    for (const item of state.items) clearTimeout(item._timer);
    clearUploads();
    el.boot.hidden = true;
    el.app.hidden = true;
    el.login.hidden = false;
    el.logout.hidden = true;
    el.user.hidden = true;
    el.user.textContent = "";
    setLoginError(message || "");
    document.title = `Log in — ${siteTitle}`;
    setTimeout(() => {
      const target = el.email.value.trim() ? el.password : el.email;
      target.focus();
    }, 30);
  }

  async function enterApp(user) {
    state.authed = true;
    state.user = user || null;
    el.boot.hidden = true;
    el.login.hidden = true;
    el.app.hidden = false;
    el.logout.hidden = false;
    setLoginError("");

    if (state.user) {
      const name = state.user.name || state.user.email || "Signed in";
      const role = state.user.role === "owner" ? "owner" : (state.user.role || "admin");
      el.user.textContent = name;
      el.user.title = [state.user.email, role].filter(Boolean).join(" · ");
      el.user.setAttribute("aria-label", `Signed in as ${name}`);
      el.user.hidden = false;
      el.logout.setAttribute("aria-label", `Log out ${name}`);
    } else {
      el.user.hidden = true;
    }

    document.title = `Admin — ${siteTitle}`;
    document.dispatchEvent(new CustomEvent("bb:auth", { detail: { user: state.user } }));
    loadReceipts();
    // The albums must be in place before the cards are drawn, or the album title is missing.
    await loadAlbums();
    if (!state.authed) return;
    await loadUploads();
    if (!state.authed) return;
    renderReceipts();
    updateStats();
    el.main.focus({ preventScroll: true });
  }

  /* ---------- albums and pending ---------- */

  async function loadAlbums() {
    try {
      const albums = await api("/api/albums");
      state.albums = Array.isArray(albums) ? albums : [];
      state.albumBySlug = new Map(state.albums.map((album) => [album.slug, album]));

      const previous = el.album.value;
      let saved = "";
      try { saved = localStorage.getItem("bb-admin-album") || ""; } catch { /* private mode */ }

      el.album.replaceChildren(...state.albums.map((album) => {
        const option = document.createElement("option");
        option.value = album.slug;
        const count = Number.isFinite(album.count) ? ` (${album.count})` : "";
        option.textContent = `${album.title}${count}`;
        return option;
      }));

      const wanted = [previous, saved].find((slug) => slug && state.albums.some((a) => a.slug === slug));
      el.album.value = wanted || (state.albums[0] ? state.albums[0].slug : "");
      el.album.disabled = state.albums.length === 0;

      if (!state.albums.length) {
        toast("No albums found. Check that library.json has been built.");
      }
    } catch (err) {
      if (err.status !== 401) toast(err.message || "Could not load the album list.");
    }
  }

  async function loadUploads() {
    try {
      const data = await api("/api/uploads");
      const list = Array.isArray(data.items) ? data.items : [];
      state.items = list.map(normalizeItem).sort((a, b) => new Date(b.uploaded) - new Date(a.uploaded));
      renderPending();
      updateStats();
    } catch (err) {
      if (err.status !== 401) toast(err.message || "Could not load the pending queue.");
    }
  }

  function normalizeItem(raw) {
    return {
      id: String(raw.id),
      album: raw.album || "",
      filename: raw.filename || "",
      size: Number(raw.size) || 0,
      width: Number(raw.width) || 0,
      height: Number(raw.height) || 0,
      uploaded: raw.uploaded || new Date().toISOString(),
      title: raw.title || "",
      description: raw.description || "",
      tags: Array.isArray(raw.tags) ? raw.tags.slice() : [],
      place: raw.place || "",
      preview: raw.preview || `/api/uploads/${encodeURIComponent(raw.id)}/preview`,
      _rev: 0,
      _dirty: false,
      _saving: null,
      _timer: 0,
      _queued: false,
    };
  }

  function renderPending() {
    state.cards.clear();
    el.pending.replaceChildren(...state.items.map((item) => buildCard(item)));
    updateStats();
  }

  function buildCard(item) {
    const node = el.cardTpl.content.firstElementChild.cloneNode(true);
    node.dataset.id = item.id;

    const img = $(".adm-card-media img", node);
    img.src = item.preview;
    img.alt = `Preview of ${item.title || item.filename || "the photo"}`;
    img.addEventListener("load", () => img.classList.add("is-loaded"), { once: true });
    if (img.complete && img.naturalWidth) img.classList.add("is-loaded");

    const name = $(".adm-file-name", node);
    const meta = $(".adm-file-meta", node);
    name.textContent = item.filename || "No filename";
    meta.textContent = [albumTitle(item.album), fmtSize(item.size), fmtDims(item.width, item.height)]
      .filter(Boolean)
      .join(" · ");

    $('[data-field="title"]', node).value = item.title;
    $('[data-field="description"]', node).value = item.description;
    $('[data-field="tags"]', node).value = item.tags.join(", ");
    $('[data-field="place"]', node).value = item.place;

    const tagInput = $('[data-field="tags"]', node);
    const tagHint = $(".adm-hint-inline", node);
    if (tagInput && tagHint) {
      tagHint.id = `tag-hint-${item.id}`;
      tagInput.setAttribute("aria-describedby", tagHint.id);
    }

    renderTagPreview(node, item.tags);
    setSaveState(node, "saved");

    for (const input of $$("[data-field]", node)) {
      input.addEventListener("input", () => onFieldInput(item, node, input));
    }

    $('[data-act="publish"]', node).addEventListener("click", () => publishItems([item.id]));
    $('[data-act="delete"]', node).addEventListener("click", () => deleteItem(item));
    $('[data-act="publish"]', node).setAttribute("aria-label", `Publish ${item.filename || "the photo"}`);
    $('[data-act="delete"]', node).setAttribute("aria-label", `Delete ${item.filename || "the photo"} from the pending queue`);

    state.cards.set(item.id, node);
    return node;
  }

  function onFieldInput(item, node, input) {
    const field = input.dataset.field;
    if (field === "tags") {
      item.tags = parseTags(input.value);
      renderTagPreview(node, item.tags);
    } else {
      item[field] = input.value;
    }
    item._rev += 1;
    item._dirty = true;
    setSaveState(node, "saving");
    scheduleSave(item);
  }

  function renderTagPreview(node, tags) {
    const list = $(".adm-tagpreview", node);
    if (!list) return;
    list.replaceChildren(...tags.slice(0, 12).map((tag) => {
      const li = document.createElement("li");
      li.textContent = tag;
      return li;
    }));
  }

  /* ---------- autosave ---------- */

  function scheduleSave(item) {
    clearTimeout(item._timer);
    item._timer = setTimeout(() => {
      item._timer = 0;
      saveItem(item);
    }, PATCH_DELAY);
  }

  function saveItem(item) {
    const node = state.cards.get(item.id);
    if (!node) return Promise.resolve(false);

    if (item._saving) {
      item._queued = true;
      return item._saving;
    }

    const rev = item._rev;
    const payload = {
      title: item.title,
      description: item.description,
      tags: item.tags,
      place: item.place,
      album: item.album,
    };

    setSaveState(node, "saving");

    item._saving = api(`/api/uploads/${encodeURIComponent(item.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .then((data) => {
        if (data && data.item) applyServerItem(item, data.item);
        if (rev === item._rev) {
          item._dirty = false;
          setSaveState(node, "saved");
        }
        return true;
      })
      .catch((err) => {
        if (err.status !== 401) {
          setSaveState(node, "error", err.message || "Could not save.");
          announce(`Could not save ${item.filename || "the photo"}: ${err.message || ""}`);
        }
        return false;
      })
      .finally(() => {
        item._saving = null;
        if (item._queued) {
          item._queued = false;
          clearTimeout(item._timer);
          item._timer = 0;
          saveItem(item);
        } else if (item._dirty && rev !== item._rev && !item._timer) {
          scheduleSave(item);
        }
      });

    return item._saving;
  }

  function applyServerItem(item, fresh) {
    if (fresh.preview) {
      item.preview = fresh.preview;
      const node = state.cards.get(item.id);
      const img = node && $(".adm-card-media img", node);
      if (img && img.getAttribute("src") !== item.preview) img.src = item.preview;
    }
    if (fresh.filename) item.filename = fresh.filename;
    if (Number.isFinite(fresh.size)) item.size = Number(fresh.size);
    if (Number.isFinite(fresh.width)) item.width = Number(fresh.width);
    if (Number.isFinite(fresh.height)) item.height = Number(fresh.height);
    if (Array.isArray(fresh.tags) && item._rev === 0) {
      item.tags = fresh.tags.slice();
    }
  }

  function setSaveState(node, kind, message) {
    const save = $(".adm-save", node);
    const text = $(".adm-save-text", save);
    if (!save || !text) return;
    save.classList.toggle("is-saving", kind === "saving");
    save.classList.toggle("is-saved", kind === "saved");
    save.classList.toggle("is-error", kind === "error");
    if (kind === "saving") text.textContent = "Saving";
    else if (kind === "error") text.textContent = message || "Could not save";
    else text.textContent = "Saved";
  }

  async function flushItem(item) {
    clearTimeout(item._timer);
    item._timer = 0;
    let guard = 0;
    while ((item._saving || item._dirty) && guard < 6) {
      guard += 1;
      if (item._saving) await item._saving.catch(() => {});
      else await saveItem(item);
      clearTimeout(item._timer);
      item._timer = 0;
    }
    return !item._dirty && !item._saving;
  }

  /* ---------- upload ---------- */

  function precheck(file) {
    const name = file.name || "The file";
    if (/\.(heic|heif)$/i.test(name) || /hei[cf]/i.test(file.type || "")) {
      return "HEIC is not supported — save as JPEG first.";
    }
    const okExtension = /\.(jpe?g|png|webp|tiff?)$/i.test(name);
    const okType = ["image/jpeg", "image/png", "image/webp", "image/tiff"].includes(file.type);
    if (!okExtension && !okType) return "This file type is not supported. Use JPEG, PNG, WebP or TIFF.";
    if (file.size > MAX_UPLOAD_BYTES) return "The file is over 80 MB.";
    return "";
  }

  function enqueueFiles(files) {
    const album = el.album.value;
    if (!album) {
      toast("Choose an album before uploading.");
      el.album.focus();
      return;
    }
    let added = 0;
    for (const file of files) {
      const problem = precheck(file);
      if (problem) {
        toast(`${file.name}: ${problem}`);
        continue;
      }
      uploadQueue.push({ file, album });
      added += 1;
    }
    if (added) {
      pump();
      announce(`${added} ${added === 1 ? "file" : "files"} added to the upload queue.`);
    }
  }

  function pump() {
    while (activeUploads < UPLOAD_CONCURRENCY && uploadQueue.length) {
      const job = uploadQueue.shift();
      activeUploads += 1;
      uploadFile(job).finally(() => {
        activeUploads -= 1;
        pump();
      });
    }
    updateUploadSummary();
  }

  function updateUploadSummary() {
    const total = activeUploads + uploadQueue.length;
    el.uploadSummary.hidden = total === 0;
    if (total) {
      el.uploadSummary.textContent = total === 1
        ? "Uploading 1 file — progress per file below."
        : `Uploading ${total} files — progress per file below.`;
    }
  }

  function uploadFile({ file, album }) {
    return new Promise((resolve) => {
      const row = el.uploadTpl.content.firstElementChild.cloneNode(true);
      const nameEl = $(".adm-upload-name", row);
      const stateEl = $(".adm-upload-state", row);
      const progress = $(".adm-progress", row);
      const fill = $(".adm-progress-fill", row);

      nameEl.textContent = file.name;
      stateEl.textContent = "Ready";
      el.uploads.append(row);

      const setProgress = (pct) => {
        const clamped = Math.max(0, Math.min(100, Math.round(pct)));
        fill.style.width = `${clamped}%`;
        progress.setAttribute("aria-valuenow", String(clamped));
      };

      const fail = (message) => {
        row.classList.remove("is-indeterminate");
        row.classList.add("is-error");
        stateEl.textContent = "Error";
        progress.setAttribute("aria-valuenow", "100");
        const note = document.createElement("p");
        note.className = "adm-upload-error";
        const text = document.createElement("span");
        text.textContent = message;
        const dismiss = document.createElement("button");
        dismiss.type = "button";
        dismiss.className = "adm-linklike";
        dismiss.textContent = "Hide";
        dismiss.setAttribute("aria-label", `Hide error message for ${file.name}`);
        dismiss.addEventListener("click", () => row.remove());
        note.append(text, dismiss);
        row.append(note);
        announce(`${file.name}: ${message}`);
        resolve(false);
      };

      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/uploads");
      xhr.withCredentials = true;
      xhr.responseType = "json";

      xhr.upload.addEventListener("progress", (event) => {
        if (!event.lengthComputable) return;
        const pct = (event.loaded / event.total) * 100;
        setProgress(pct);
        stateEl.textContent = `Uploading ${Math.round(pct)} %`;
      });

      xhr.upload.addEventListener("load", () => {
        // The body has been sent; the server is now creating the preview.
        row.classList.add("is-indeterminate");
        stateEl.textContent = "Creating preview …";
      });

      xhr.addEventListener("load", () => {
        let data = xhr.response;
        if (typeof data === "string") {
          try { data = JSON.parse(data); } catch { data = null; }
        }
        if (xhr.status === 201 && data && data.item) {
          row.classList.remove("is-indeterminate");
          row.classList.add("is-done");
          setProgress(100);
          stateEl.textContent = "Done";
          const item = normalizeItem(data.item);
          state.items.unshift(item);
          el.pending.prepend(buildCard(item));
          updateStats();
          setTimeout(() => row.remove(), 1200);
          announce(`${file.name} has been uploaded and is ready for tagging.`);
          resolve(true);
          return;
        }
        if (xhr.status === 401) {
          fail("Your session has expired. Log in again.");
          showLogin("Your session has expired. Log in again.");
          return;
        }
        const message = data && data.error
          ? data.error
          : defaultMessage(xhr.status);
        fail(message);
      });

      xhr.addEventListener("error", () => fail("Network error during the upload."));
      xhr.addEventListener("abort", () => fail("The upload was cancelled."));

      const body = new FormData();
      body.append("file", file, file.name);
      body.append("album", album);
      xhr.send(body);
    });
  }

  function clearUploads() {
    uploadQueue.length = 0;
    el.uploads.replaceChildren();
    el.uploadSummary.hidden = true;
  }

  /* ---------- deletion ---------- */

  function askConfirm({ title, text, okLabel }) {
    if (el.confirm.open) return Promise.resolve(false);
    el.confirmTitle.textContent = title;
    el.confirmText.textContent = text;
    el.confirmOk.textContent = okLabel || "Delete";
    const cancelBtn = $("#confirm-cancel");

    return new Promise((resolve) => {
      let done = false;
      const finish = (value) => {
        if (done) return;
        done = true;
        el.confirmOk.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        el.confirm.removeEventListener("cancel", onEscape);
        if (el.confirm.open) el.confirm.close();
        resolve(value);
      };
      const onOk = (event) => {
        event.preventDefault();
        finish(true);
      };
      const onCancel = (event) => {
        event.preventDefault();
        finish(false);
      };
      const onEscape = (event) => {
        event.preventDefault();
        finish(false);
      };

      el.confirmOk.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      el.confirm.addEventListener("cancel", onEscape);
      el.confirm.showModal();
      cancelBtn.focus();
    });
  }

  async function deleteItem(item) {
    const label = item.title || item.filename || "the photo";
    const ok = await askConfirm({
      title: "Delete this photo?",
      text: `“${label}” will be removed from the pending queue, and the original will be deleted from the server. This cannot be undone.`,
      okLabel: "Delete",
    });
    if (!ok) return;

    const node = state.cards.get(item.id);
    const button = node && $('[data-act="delete"]', node);
    if (button) button.disabled = true;
    try {
      await api(`/api/uploads/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      removeItem(item.id, true);
      toast("The photo has been deleted from the pending queue.");
      announce(`${label} has been deleted.`);
    } catch (err) {
      if (button) button.disabled = false;
      if (err.status !== 401) toast(err.message || "Could not delete the photo.");
    }
  }

  function removeItem(id, animate) {
    state.items = state.items.filter((item) => item.id !== id);
    const node = state.cards.get(id);
    if (node) {
      state.cards.delete(id);
      if (animate) {
        node.classList.add("is-leaving");
        setTimeout(() => node.remove(), 200);
      } else {
        node.remove();
      }
    }
    updateStats();
  }

  /* ---------- publishing ---------- */

  async function publishItems(ids) {
    const unique = [...new Set(ids)].filter((id) => state.items.some((item) => item.id === id));
    if (!unique.length || state.publishing) return;

    state.publishing = true;
    updateControls();
    for (const id of unique) markPublishing(id, true);

    const pending = unique.map((id) => state.items.find((item) => item.id === id)).filter(Boolean);

    try {
      for (const item of pending) {
        const saved = await flushItem(item);
        if (!saved) {
          throw new ApiError("Could not save the changes before publishing. Try again.", 0);
        }
      }

      const res = await api("/api/publish", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: unique }),
      });
      handlePublished(res, unique, pending);
      document.dispatchEvent(new CustomEvent("bb:published"));
    } catch (err) {
      if (err.status !== 401) {
        toast(err.message || "Publishing failed.");
        announce(err.message || "Publishing failed.");
      }
    } finally {
      state.publishing = false;
      for (const id of unique) markPublishing(id, false);
      updateControls();
    }
  }

  function markPublishing(id, on) {
    const node = state.cards.get(id);
    if (!node) return;
    node.classList.toggle("is-publishing", on);
    const pill = $(".adm-pill", node);
    if (pill) pill.textContent = on ? "Publishing" : "Pending";
    const button = $('[data-act="publish"]', node);
    if (button) {
      button.disabled = on;
      button.textContent = on ? "Publishing …" : "Publish";
    }
  }

  function handlePublished(res, ids, pending) {
    const returned = Array.isArray(res.photos) ? res.photos : [];
    const removed = [];
    for (const id of ids) {
      const item = state.items.find((entry) => entry.id === id);
      if (item) removed.push(item);
      removeItem(id, true);
    }

    // The server responds with the published photos. The order follows the ids;
    // if something is missing, we use the upload as a fallback.
    const receipts = ids.map((id, index) => {
      const source = pending.find((item) => item.id === id) || removed.find((item) => item.id === id) || null;
      const photo = returned.length === ids.length ? returned[index] : (returned[index] || null);
      if (!photo && !source) return null;
      const album = (photo && photo.album) || (source && source.album) || "";
      const name = (photo && photo.name) || (source && source.filename) || "";
      return {
        key: `${album}/${name || id}`,
        album,
        name,
        title: (photo && photo.title) || (source && source.title) || stemOf(name) || "Untitled",
        tags: photo && Array.isArray(photo.tags) ? photo.tags.slice(0, 8) : (source ? source.tags.slice(0, 8) : []),
        src: pickPhotoSrc(photo) || (source ? source.preview : ""),
        at: new Date().toISOString(),
      };
    }).filter(Boolean);

    state.receipts = [...receipts, ...state.receipts].slice(0, 60);
    saveReceipts();
    renderReceipts();
    updateStats();

    const count = Number(res.published);
    const n = Number.isFinite(count) ? count : receipts.length;
    const message = n === 1 ? "1 photo published." : `${n} photos published.`;
    toast(message);
    announce(`${message} The receipts are at the bottom of the page.`);
  }

  function pickPhotoSrc(photo) {
    if (!photo) return "";
    if (Array.isArray(photo.srcs) && photo.srcs.length) {
      const small = photo.srcs.find((src) => Number(src && src.w) === 480);
      const picked = small || photo.srcs[0];
      if (picked && picked.url) return picked.url;
    }
    return photo.src || photo.preview || "";
  }

  /* ---------- receipts ---------- */

  function loadReceipts() {
    try {
      const raw = sessionStorage.getItem(RECEIPTS_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      state.receipts = Array.isArray(parsed)
        ? parsed.filter((entry) => entry && entry.album && entry.name).slice(0, 60)
        : [];
    } catch {
      state.receipts = [];
    }
  }

  function saveReceipts() {
    try {
      sessionStorage.setItem(RECEIPTS_KEY, JSON.stringify(state.receipts));
    } catch {
      /* private mode or full storage — receipts are only cosmetic */
    }
  }

  function renderReceipts() {
    el.receiptsSection.hidden = state.receipts.length === 0;
    el.receipts.replaceChildren(...state.receipts.map((entry) => {
      const node = el.receiptTpl.content.firstElementChild.cloneNode(true);
      const link = $(".adm-receipt-link", node);
      const title = $(".adm-receipt-title", node);
      const meta = $(".adm-receipt-meta", node);
      const tags = $(".adm-receipt-tags", node);
      const thumb = $(".adm-receipt-thumb", node);

      const stem = stemOf(entry.name);
      link.href = `/#/${encodeURIComponent(entry.album)}/${encodeURIComponent(stem)}`;
      link.setAttribute("aria-label", `Open ${entry.title || stem} in ${albumTitle(entry.album)}`);
      title.textContent = entry.title || stem || "Untitled";

      meta.textContent = [albumTitle(entry.album), entry.name, fmtTime(entry.at)].filter(Boolean).join(" · ");

      if (entry.src) {
        thumb.src = entry.src;
        thumb.alt = "";
      } else {
        thumb.remove();
      }

      tags.replaceChildren(...(entry.tags || []).slice(0, 6).map((tag) => {
        const li = document.createElement("li");
        li.textContent = tag;
        return li;
      }));

      return node;
    }));
  }

  /* ---------- counts and controls ---------- */

  function updateStats() {
    el.statPending.textContent = String(state.items.length);
    el.statPublished.textContent = String(state.receipts.length);
    el.pendingCount.textContent = String(state.items.length);
    el.receiptsCount.textContent = String(state.receipts.length);
    el.pendingEmpty.hidden = state.items.length > 0;
    el.publishAll.hidden = state.items.length === 0;
    updateControls();
  }

  function updateControls() {
    el.publishAll.disabled = state.publishing || state.items.length === 0;
    el.publishAll.textContent = state.publishing ? "Publishing …" : "Publish all";
    for (const node of state.cards.values()) {
      const button = $('[data-act="publish"]', node);
      if (button) button.disabled = state.publishing;
    }
  }

  /* ---------- start ---------- */

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();
