/* SPDX-License-Identifier: GPL-3.0-or-later
 * Copyright (C) 2026 Photo Archive contributors
 */

/* Photo archive — library in admin.
   Lists all published photos, lets you edit text, hide and delete.
   A separate file because admin.js already covers upload and pending; this
   module hooks into the “Library” tab and talks to /api/library. */

(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);

  const PAGE_SIZE = 60;
  const SESSION_RETRIES = 3;

  const state = {
    authed: false,
    items: [],
    shown: 0,
    current: null,
    loading: false,
    dirty: true,
    deleting: false,
  };

  const el = {};

  class ApiError extends Error {
    constructor(message, status) {
      super(message);
      this.name = "ApiError";
      this.status = status || 0;
    }
  }

  const defaultMessage = (status) => {
    switch (status) {
      case 400: return "The request was missing something the server needed.";
      case 401: return "Your session has expired. Log in again.";
      case 404: return "Could not find the photo — it may have been deleted.";
      case 409: return "The photo was changed by someone else. Reload the list.";
      default: return status >= 500 ? "Something went wrong on the server. Try again." : `Something went wrong (HTTP ${status}).`;
    }
  };

  function toast(message) {
    const node = $("#toast");
    if (!node) return;
    node.textContent = message;
    node.classList.add("is-on");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => node.classList.remove("is-on"), 2600);
  }

  function announce(message) {
    const live = $("#live");
    if (!live) return;
    live.textContent = "";
    setTimeout(() => { live.textContent = message; }, 40);
  }

  async function api(path, options = {}) {
    const { method = "GET", body, ...rest } = options;
    let res;
    try {
      res = await fetch(path, {
        method,
        credentials: "same-origin",
        cache: "no-store",
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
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
    if (!res.ok) {
      const message = data && typeof data.error === "string" && data.error ? data.error : defaultMessage(res.status);
      throw new ApiError(message, res.status);
    }
    return data || {};
  }

  /* ---------- formatting ---------- */

  const dateFmt = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric" });

  function shortDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? "" : dateFmt.format(d);
  }

  function dateValue(iso) {
    const d = iso ? new Date(iso) : null;
    if (!d || Number.isNaN(d.getTime())) return "";
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function fmtSize(bytes) {
    const n = Number(bytes);
    if (!n) return "";
    return n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} kB` : `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }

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

  /* ---------- list ---------- */

  function buildCard(item) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "lib-card";
    card.dataset.key = `${item.album}/${item.name}`;
    if (item.hidden) card.classList.add("is-hidden");

    const media = document.createElement("span");
    media.className = "lib-card-media";
    media.style.setProperty("--tile", item.color || "#1a1816");

    const img = document.createElement("img");
    img.src = item.thumb;
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    if (item.w && item.h) {
      img.width = item.w;
      img.height = item.h;
    }
    media.append(img);

    if (item.hidden) {
      const badge = document.createElement("span");
      badge.className = "lib-badge";
      badge.textContent = "Hidden";
      media.append(badge);
    }
    card.append(media);

    const body = document.createElement("span");
    body.className = "lib-card-body";

    const title = document.createElement("span");
    title.className = "lib-card-title";
    title.textContent = item.title || item.name;
    body.append(title);

    const meta = document.createElement("span");
    meta.className = "lib-card-meta";
    meta.textContent = [item.albumTitle, shortDate(item.date)].filter(Boolean).join(" · ");
    body.append(meta);

    if (item.tags && item.tags.length) {
      const tags = document.createElement("span");
      tags.className = "lib-card-tags";
      tags.textContent = item.tags.slice(0, 3).join(", ") + (item.tags.length > 3 ? ` +${item.tags.length - 3}` : "");
      body.append(tags);
    }

    card.append(body);
    card.addEventListener("click", () => openEditor(item));
    return card;
  }

  function renderMore() {
    if (!state.authed) return;
    const slice = state.items.slice(state.shown, state.shown + PAGE_SIZE);
    if (!slice.length) return;
    const frag = document.createDocumentFragment();
    for (const item of slice) frag.append(buildCard(item));
    el.grid.append(frag);
    state.shown += slice.length;
    el.empty.hidden = state.items.length > 0;
  }

  function renderList() {
    el.grid.replaceChildren();
    state.shown = 0;
    el.empty.hidden = true;
    if (!state.items.length) {
      el.empty.hidden = false;
      return;
    }
    renderMore();
  }

  function setStatus(text) {
    el.status.textContent = text;
  }

  async function loadLibrary({ keepScroll = false } = {}) {
    if (!state.authed || state.loading) return;
    state.loading = true;
    setStatus("Loading …");
    const params = new URLSearchParams();
    if (el.album.value) params.set("album", el.album.value);
    if (el.query.value.trim()) params.set("q", el.query.value.trim());
    if (el.filter.value !== "all") params.set("hidden", el.filter.value);

    try {
      const data = await api(`/api/library?${params.toString()}`);
      state.items = Array.isArray(data.items) ? data.items : [];
      state.dirty = false;
      fillAlbums(data.albums || []);
      const hiddenCount = state.items.filter((item) => item.hidden).length;
      setStatus(
        state.items.length
          ? `${state.items.length} photo${state.items.length === 1 ? "" : "s"}${hiddenCount ? ` · ${hiddenCount} hidden` : ""}`
          : "No matches."
      );
      el.count.textContent = String(data.total || state.items.length);
      const scroll = keepScroll ? window.scrollY : 0;
      renderList();
      if (keepScroll) window.scrollTo(0, scroll);
    } catch (err) {
      if (err.status === 401) {
        state.authed = false;
        setStatus("Log in to view the library.");
        return;
      }
      setStatus("");
      toast(err.message);
    } finally {
      state.loading = false;
    }
  }

  function fillAlbums(albums) {
    if (!albums.length || el.album.dataset.filled === "1") return;
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "All albums";
    el.album.append(all);
    for (const album of albums) {
      const option = document.createElement("option");
      option.value = album.slug;
      option.textContent = album.title;
      el.album.append(option);
    }
    el.album.dataset.filled = "1";
  }

  function replaceItem(updated) {
    const index = state.items.findIndex((item) => item.album === updated.album && item.name === updated.name);
    if (index >= 0) state.items[index] = updated;
    const card = el.grid.querySelector(`[data-key="${CSS.escape(`${updated.album}/${updated.name}`)}"]`);
    if (card) card.replaceWith(buildCard(updated));
  }

  function removeItem(item) {
    state.items = state.items.filter((entry) => !(entry.album === item.album && entry.name === item.name));
    const card = el.grid.querySelector(`[data-key="${CSS.escape(`${item.album}/${item.name}`)}"]`);
    if (card) card.remove();
    if (!state.items.length) el.empty.hidden = false;
    el.count.textContent = String(Math.max(0, Number(el.count.textContent) - 1));
    setStatus(state.items.length ? `${state.items.length} photo${state.items.length === 1 ? "" : "s"}` : "No matches.");
  }

  /* ---------- editor ---------- */

  function openEditor(item) {
    state.current = item;
    state.deleting = false;
    el.editorThumb.src = item.thumb;
    el.editorThumb.alt = item.title || item.name;
    el.editorAlbum.textContent = item.albumTitle;
    el.editorTitle.textContent = item.title || "Untitled";
    el.editorFile.textContent = [item.name, fmtSize(item.size), item.w && item.h ? `${item.w} × ${item.h}` : ""]
      .filter(Boolean).join(" · ");
    el.title.value = item.title || "";
    el.place.value = item.place || "";
    el.tags.value = (item.tags || []).join(", ");
    el.date.value = dateValue(item.date);
    el.desc.value = item.description || "";
    el.hide.textContent = item.hidden ? "Unhide" : "Hide";
    el.warn.hidden = true;
    el.editorStatus.textContent = "";
    resetDeleteButton();
    el.editor.showModal();
    setTimeout(() => el.title.focus({ preventScroll: true }), 30);
  }

  function closeEditor() {
    if (el.editor.open) el.editor.close();
    state.current = null;
    state.deleting = false;
  }

  function payloadFromFields() {
    return {
      title: el.title.value.trim(),
      place: el.place.value.trim(),
      tags: parseTags(el.tags.value),
      description: el.desc.value.trim(),
      date: el.date.value ? `${el.date.value}T12:00:00` : "",
    };
  }

  async function saveCurrent() {
    const item = state.current;
    if (!item) return;
    el.save.disabled = true;
    el.editorStatus.textContent = "Saving …";
    try {
      const data = await api(`/api/library/${encodeURIComponent(item.album)}/${encodeURIComponent(item.name)}`, {
        method: "PATCH",
        body: payloadFromFields(),
      });
      const updated = data.item || { ...item, ...payloadFromFields() };
      replaceItem(updated);
      state.current = updated;
      el.editorTitle.textContent = updated.title || "Untitled";
      el.editorStatus.textContent = "Saved";
      toast("Your changes have been saved.");
      announce("Your changes have been saved.");
    } catch (err) {
      el.editorStatus.textContent = "";
      el.warn.textContent = err.message;
      el.warn.hidden = false;
    } finally {
      el.save.disabled = false;
    }
  }

  async function toggleHidden() {
    const item = state.current;
    if (!item) return;
    const wanted = !item.hidden;
    el.hide.disabled = true;
    el.editorStatus.textContent = wanted ? "Hiding …" : "Unhiding …";
    try {
      const data = await api(`/api/library/${encodeURIComponent(item.album)}/${encodeURIComponent(item.name)}/hidden`, {
        method: "POST",
        body: { hidden: wanted },
      });
      const updated = data.item || { ...item, hidden: wanted };
      replaceItem(updated);
      state.current = updated;
      el.hide.textContent = updated.hidden ? "Unhide" : "Hide";
      el.editorStatus.textContent = updated.hidden ? "Hidden from the archive" : "Visible in the archive";
      toast(updated.hidden ? "The photo is hidden from the archive." : "The photo is visible again.");
    } catch (err) {
      el.editorStatus.textContent = "";
      el.warn.textContent = err.message;
      el.warn.hidden = false;
    } finally {
      el.hide.disabled = false;
    }
  }

  function resetDeleteButton() {
    el.delete.classList.remove("is-armed");
    el.deleteText.textContent = "Delete";
    state.deleting = false;
    clearTimeout(resetDeleteButton._t);
  }

  async function onDelete() {
    const item = state.current;
    if (!item) return;
    if (!state.deleting) {
      state.deleting = true;
      el.delete.classList.add("is-armed");
      el.deleteText.textContent = "Confirm delete";
      el.warn.textContent = "The photo will be moved to photos/.trash and removed from the archive. Press once more to delete.";
      el.warn.hidden = false;
      resetDeleteButton._t = setTimeout(resetDeleteButton, 6000);
      return;
    }

    clearTimeout(resetDeleteButton._t);
    el.delete.disabled = true;
    el.editorStatus.textContent = "Deleting …";
    try {
      await api(`/api/library/${encodeURIComponent(item.album)}/${encodeURIComponent(item.name)}`, { method: "DELETE" });
      removeItem(item);
      closeEditor();
      toast("The photo has been deleted.");
      announce("The photo has been deleted.");
    } catch (err) {
      el.warn.textContent = err.message;
      el.warn.hidden = false;
      el.editorStatus.textContent = "";
      resetDeleteButton();
    } finally {
      el.delete.disabled = false;
    }
  }

  /* ---------- tabs and startup ---------- */

  function showPane(name) {
    const library = name === "library";
    el.paneUpload.hidden = library;
    el.paneLibrary.hidden = !library;
    for (const tab of el.tabs) {
      const active = tab.dataset.pane === name;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    }
    try { localStorage.setItem("bb-admin-pane", name); } catch { /* private mode */ }
    if (library && state.authed && state.dirty) loadLibrary();
  }

  function markDirty() {
    state.dirty = true;
  }

  function init() {
    el.paneUpload = $("#pane-upload");
    el.paneLibrary = $("#pane-library");
    el.tabs = [...document.querySelectorAll("[data-pane]")];
    if (!el.paneLibrary || !el.tabs.length) return;

    el.query = $("#lib-q");
    el.album = $("#lib-album");
    el.filter = $("#lib-filter");
    el.status = $("#lib-status");
    el.grid = $("#lib-grid");
    el.empty = $("#lib-empty");
    el.sentinel = $("#lib-sentinel");
    el.count = $("#lib-count");

    el.editor = $("#lib-editor");
    el.editorThumb = $("#lib-editor-thumb");
    el.editorAlbum = $("#lib-editor-album");
    el.editorTitle = $("#lib-editor-title");
    el.editorFile = $("#lib-editor-file");
    el.editorStatus = $("#lib-editor-status");
    el.title = $("#lib-title");
    el.place = $("#lib-place");
    el.tags = $("#lib-tags");
    el.date = $("#lib-date");
    el.desc = $("#lib-desc");
    el.warn = $("#lib-warn");
    el.save = $("#lib-save");
    el.hide = $("#lib-hide");
    el.delete = $("#lib-delete");
    el.deleteText = $("#lib-delete-text");

    for (const tab of el.tabs) {
      tab.addEventListener("click", () => showPane(tab.dataset.pane));
    }

    let searchTimer = 0;
    el.query.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadLibrary(), 220);
    });
    el.album.addEventListener("change", () => loadLibrary());
    el.filter.addEventListener("change", () => loadLibrary());

    el.save.addEventListener("click", saveCurrent);
    el.hide.addEventListener("click", toggleHidden);
    el.delete.addEventListener("click", onDelete);
    $("#lib-editor-close").addEventListener("click", closeEditor);
    el.editor.addEventListener("click", (event) => {
      if (event.target === el.editor) closeEditor();
    });
    el.editor.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        event.preventDefault();
        saveCurrent();
      }
    });

    // Infinite list: load more as the bottom approaches.
    if ("IntersectionObserver" in window) {
      const observer = new IntersectionObserver((entries) => {
        if (entries.some((entry) => entry.isIntersecting)) renderMore();
      }, { rootMargin: "600px" });
      observer.observe(el.sentinel);
    }

    document.addEventListener("bb:auth", () => {
      state.authed = true;
      if (!el.paneLibrary.hidden) loadLibrary();
    });
    document.addEventListener("bb:logout", () => {
      state.authed = false;
      state.items = [];
      state.dirty = true;
      el.grid.replaceChildren();
      setStatus("Log in to view the library.");
    });
    document.addEventListener("bb:published", markDirty);

    // Restore the last tab.
    let pane = "upload";
    try { pane = localStorage.getItem("bb-admin-pane") || "upload"; } catch { /* private mode */ }
    if (pane === "library") showPane("library");

    // admin.js may have logged in before this module loaded.
    (async () => {
      for (let attempt = 0; attempt < SESSION_RETRIES; attempt += 1) {
        try {
          const session = await api("/api/session");
          if (session && session.authenticated) {
            state.authed = true;
            if (!el.paneLibrary.hidden) loadLibrary();
            return;
          }
          return;
        } catch {
          await new Promise((resolve) => setTimeout(resolve, 300));
        }
      }
    })();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
