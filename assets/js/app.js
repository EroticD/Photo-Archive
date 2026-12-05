/* SPDX-License-Identifier: GPL-3.0-or-later
 * Copyright (C) 2026 Photo Archive contributors
 */

/* Photo archive — flat photo archive.
   No framework, no build step in the browser: reads library.json and draws the archive. */

(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  const state = {
    lib: null,
    albums: [],
    photos: [],
    route: { album: null, photo: null, photoId: null, page: null },
    routeSeen: false,
    lastPhotoId: null,
    q: "",
    tokens: [],
    density: localStorage.getItem("bb-density") === "sheet" ? "sheet" : "plate",
    index: -1,
  };

  const el = {
    grid: $("#grid"),
    state: $("#state"),
    rail: $("#rail"),
    title: $("#title"),
    lede: $("#lede"),
    note: $("#query-note"),
    facts: $("#facts"),
    q: $("#q"),
    qClear: $("#q-clear"),
    brandName: $("#brand-name"),
    brandLogo: $("#brand-logo"),
    brandMark: $("#brand-mark"),
    brand: $("#brand"),
    pageNav: $("#page-nav"),
    page: $("#page"),
    brandCount: $("#brand-count"),
    footCount: $("#foot-count"),
    footBuild: $("#foot-build"),
    lb: $("#lb"),
    lbAlbum: $("#lb-album"),
    lbFile: $("#lb-file"),
    lbCounter: $("#lb-counter"),
    lbImg: $("#lb-img"),
    lbTitle: $("#lb-title"),
    lbDesc: $("#lb-desc"),
    lbTags: $("#lb-tags"),
    lbMeta: $("#lb-meta"),
    lbStrip: $("#lb-strip"),
    lbStage: $("#lb-stage"),
    lbDownload: $("#lb-download"),
    lbClose: $("#lb-close"),
    lbPrev: $("#lb-prev"),
    lbNext: $("#lb-next"),
    lbCopy: $("#lb-copy"),
    lbInfoToggle: $("#lb-info-toggle"),
    lbFoot: $("#lb-foot"),
    toast: $("#toast"),
    live: $("#live"),
  };

  let tileCache = new Map();
  let paintedId = null;
  let lastGridSig = "";
  let lastRailSig = "";

  /* ---------- helpers ---------- */

  const norm = (s) =>
    String(s || "")
      .toLowerCase()
      .replace(/\u00e6/g, "ae")
      .replace(/\u00f8/g, "o")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "");

  const pad2 = (n) => String(n).padStart(2, "0");

  // localStorage can throw in private mode; the page should then simply work without it.
  const storageGet = (key) => {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  };
  const storageSet = (key, value) => {
    try {
      localStorage.setItem(key, value);
    } catch {
      /* ignore */
    }
  };

  const dayLabel = (iso) => {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
  };

  const shortDate = (iso) => {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const sameYear = d.getFullYear() === new Date().getFullYear();
    return sameYear ? `${d.getDate()} ${MONTHS[d.getMonth()]}` : `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
  };

  const periodLabel = (list) => {
    if (!list.length) return "–";
    const times = list.map((p) => new Date(p.date).getTime()).filter((n) => !Number.isNaN(n));
    if (!times.length) return "–";
    const a = new Date(Math.min(...times));
    const b = new Date(Math.max(...times));
    if (a.getFullYear() === b.getFullYear()) {
      return a.getMonth() === b.getMonth()
        ? `${MONTHS[a.getMonth()]} ${a.getFullYear()}`
        : `${MONTHS[a.getMonth()]}–${MONTHS[b.getMonth()]} ${b.getFullYear()}`;
    }
    return `${a.getFullYear()}–${b.getFullYear()}`;
  };

  const hrefFor = (p) => `#/${encodeURIComponent(p.album)}/${encodeURIComponent(p.stem)}`;

  const albumHref = (slug) => (slug === "all" ? "#/" : `#/${encodeURIComponent(slug)}`);

  const altFor = (p) => {
    if (p.title) return `${p.title} — ${p.albumTitle}`;
    // Without a title the filename makes poor alt text; describe the photo instead.
    const year = p.date ? new Date(p.date).getFullYear() : "";
    return [p.albumTitle, p.place, year].filter(Boolean).join(", ");
  };

  const cssVar = (name) => parseFloat(getComputedStyle(document.documentElement).getPropertyValue(name)) || 0;

  function toast(message) {
    el.toast.textContent = message;
    el.toast.classList.add("is-on");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.toast.classList.remove("is-on"), 1900);
  }

  /* ---------- loading ---------- */

  async function boot() {
    document.body.dataset.density = state.density;
    $$(".density button").forEach((b) => {
      const on = b.dataset.density === state.density;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", String(on));
    });

    bindEvents();

    if (new URLSearchParams(location.search).get("q")) {
      state.q = new URLSearchParams(location.search).get("q");
      el.q.value = state.q;
    }
    updateTokens();

    try {
      prepare(await loadLibrary());
    } catch (err) {
      showSetup(err);
      return;
    }

    applyRoute();
  }

  // The archive exists both as JSON (for the browser) and as a script (for file://,
  // where fetch() is blocked). The script is only loaded when the page is opened from
  // disk — over HTTP it is 3.4 MB of JSON that we fetch as plain JSON instead.
  async function loadLibrary() {
    if (window.PHOTO_ARCHIVE_LIBRARY) return window.PHOTO_ARCHIVE_LIBRARY;
    if (location.protocol === "file:") {
      await new Promise((resolve) => {
        const script = document.createElement("script");
        script.src = "assets/data/library.js";
        script.onload = resolve;
        script.onerror = resolve;
        document.head.append(script);
      });
      if (window.PHOTO_ARCHIVE_LIBRARY) return window.PHOTO_ARCHIVE_LIBRARY;
    }
    const res = await fetch("library.json", { cache: "no-cache" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  // The search string is built here instead of in library.json: it is large, and
  // costs a few milliseconds to create for 2000 photos.
  function searchHaystack(p) {
    const date = p.date || "";
    return [
      p.title, p.description, p.place, (p.tags || []).join(" "), p.albumTitle,
      p.name, p.stem, p.camera, p.lens, date.slice(0, 10), date.slice(0, 7), p.license,
    ].filter(Boolean).join(" ");
  }

  function prepare(data) {
    state.lib = data;
    state.albums = data.albums || [];
    state.photos = [];
    for (const album of state.albums) {
      for (const photo of album.photos) {
        photo.stem = photo.id.slice(photo.album.length + 1);
        // Defaults that build.py moves up to the album to save space.
        photo.albumTitle = photo.albumTitle || album.title;
        photo.file = photo.file || `photos/${photo.album}/${photo.name}`;
        photo.full = photo.full || (photo.srcs && photo.srcs.length ? photo.srcs[photo.srcs.length - 1].url : "");
        photo.sourceUrl = photo.sourceUrl || album.sourceUrl || "";
        photo.credit = photo.credit || album.credit || "";
        photo.license = photo.license || album.license || "";
        photo.licenseUrl = photo.licenseUrl || album.licenseUrl || "";
        photo._search = norm(photo.search || searchHaystack(photo));
        state.photos.push(photo);
      }
    }
    // Newest photos first: sort by when the file entered the folder, then by photo date.
    const stamp = (p) => p.added || p.date;
    state.photos.sort((a, b) => (stamp(a) < stamp(b) ? 1 : stamp(a) > stamp(b) ? -1 : a.date < b.date ? 1 : -1));

    const site = data.site || {};
    document.title = site.title ? `${site.title} — ${site.tagline || "photos and photographs"}` : "Photo archive";
    if (site.tagline) {
      let meta = document.querySelector('meta[name="description"]');
      if (!meta) {
        meta = document.createElement("meta");
        meta.name = "description";
        document.head.append(meta);
      }
      meta.content = site.tagline;
    }
    if (site.accent && /^#[0-9a-f]{3,8}$/i.test(site.accent)) {
      document.documentElement.style.setProperty("--accent", site.accent);
      document.documentElement.style.setProperty("--accent-dim", hexToRgba(site.accent, 0.16));
    }
    if (site.logo) {
      el.brandLogo.src = site.logo;
      el.brandLogo.alt = site.title || "";
      el.brandLogo.hidden = false;
      el.brandMark.hidden = true;
      // The logo replaces the wordmark unless it is a pure symbol logo.
      el.brandName.hidden = site.logoWithName !== true;
      el.brandCount.hidden = true;
      el.brandLogo.addEventListener("error", () => {
        el.brandLogo.hidden = true;
        el.brandMark.hidden = false;
      }, { once: true });
    }
    el.brand.setAttribute("aria-label", `${site.title || "Photo archive"}, to all photos`);
    el.brandName.textContent = site.title;
    el.brandCount.textContent = String(data.total);
    el.footCount.textContent = `${data.total} photos in ${state.albums.length} albums`;
    el.footBuild.textContent = [site.credit, `Built ${dayLabel(data.generated)}`].filter(Boolean).join(" · ");
  }

  function showSetup(err) {
    el.grid.hidden = true;
    el.state.hidden = false;
    el.state.innerHTML = `
      <h2>Could not find the photo archive</h2>
      <p>The files <code>assets/data/library.js</code> and <code>library.json</code> are missing. They are built from the folders on disk.
      ${err && err.message ? `<span class="muted">(${err.message})</span>` : ""}</p>
      <p>Put the photos in <code>photos/&lt;album&gt;/</code>, and run:</p>
      <pre>python3 scripts/build.py

# a new photo in an album:
photos/kyst/IMG_2041.jpg
python3 scripts/build.py</pre>
      <p>The script creates web-ready copies in <code>media/</code> and writes <code>library.json</code>.
      The metadata lives in <code>album.json</code> in each album folder.</p>`;
    el.footCount.textContent = "";
    el.footBuild.textContent = "";
  }

  /* ---------- route ---------- */

  function readRoute() {
    // Anchors such as #main (skip link) and #section are not routes.
    if (location.hash && !location.hash.startsWith("#/")) {
      return { album: null, photo: null, page: null };
    }
    const raw = location.hash.replace(/^#\/?/, "");
    let parts;
    try {
      parts = raw.split("/").filter(Boolean).map(decodeURIComponent);
    } catch {
      parts = [];
    }
    if (parts[0] === "side") return { album: null, photo: null, page: parts[1] || null, id: null };
    // Pages can also be reached directly by slug: #/contact (as long as there is no album with the same name)
    const slug = parts[0] || null;
    const isAlbum = slug && state.albums.some((a) => a.slug === slug);
    const isPage = slug && (state.lib?.pages || []).some((p) => p.slug === slug);
    if (slug && !isAlbum && isPage) return { album: null, photo: null, page: slug, id: null };
    const photo = parts[1] || null;
    return { album: slug, photo, page: null, id: photo && slug ? `${slug}/${photo}` : null };
  }

  function applyRoute() {
    // Anchors (#main, #section) must not change the view.
    if (location.hash && !location.hash.startsWith("#/")) return;

    const route = readRoute();
    if (route.page !== null) {
      state.route = { album: null, photo: null, photoId: null, page: route.page };
      state.routeSeen = true;
      render(true);
      return;
    }
    const known = route.album && state.albums.some((a) => a.slug === route.album);
    let album = known ? route.album : null;

    // When a photo is opened we keep the viewing context (search or “all photos”),
    // so the filmstrip and the counter keep counting within the selection you came from.
    const photoId = known ? route.id : null;
    if (photoId && state.routeSeen) {
      // Keep the viewing context (search or “all”) if the photo exists there.
      const inScope = visiblePhotos(state.route.album).some((p) => p.id === photoId);
      if (inScope) album = state.route.album;
    }
    state.routeSeen = true;
    state.route = { album, photo: route.photo, photoId, page: null };
    render(true);
  }

  /* ---------- selection ---------- */

  function visiblePhotos(albumSlug) {
    const slug = albumSlug === undefined ? state.route.album : albumSlug;
    let list = state.photos;
    if (slug) list = list.filter((p) => p.album === slug);
    if (state.tokens.length) {
      list = list.filter((p) => state.tokens.every((t) => p._search.includes(t)));
    }
    return list;
  }

  function updateTokens() {
    state.tokens = norm(state.q).split(/\s+/).filter(Boolean);
    el.qClear.hidden = !state.q;
    const params = new URLSearchParams(location.search);
    if (state.q) params.set("q", state.q);
    else params.delete("q");
    const qs = params.toString();
    if (location.protocol === "file:") return; // replaceState is not allowed on file://
    history.replaceState(null, "", `${location.pathname}${qs ? `?${qs}` : ""}${location.hash}`);
  }

  /* ---------- pages ---------- */

  function renderPageNav() {
    const pages = (state.lib.pages || []).filter((p) => p.nav);
    el.pageNav.hidden = pages.length === 0;
    el.pageNav.replaceChildren(
      ...pages.map((page) => {
        const a = document.createElement("a");
        a.className = "page-link";
        a.href = `#/side/${encodeURIComponent(page.slug)}`;
        a.textContent = page.title;
        if (state.route.page === page.slug) a.setAttribute("aria-current", "page");
        return a;
      })
    );
  }

  function renderPage() {
    const page = (state.lib.pages || []).find((p) => p.slug === state.route.page);
    if (!page) {
      location.hash = "#/";
      return;
    }

    lastGridSig = "";
    state.index = -1;
    paintedId = null;
    if (el.lb.open) el.lb.close();

    el.rail.hidden = true;
    el.grid.hidden = true;
    el.state.hidden = true;
    el.page.hidden = false;
    el.page.innerHTML = page.html;
    el.title.textContent = page.title;
    el.lede.hidden = true;
    el.note.hidden = true;
    el.facts.replaceChildren();
    document.title = `${page.title} — ${state.lib.site.title || "Photo archive"}`;
    renderPageNav();
    el.page.querySelectorAll('a[href^="#"]').forEach((a) => {
      // internal anchors should go through the router, not jump in the document
      a.addEventListener("click", (e) => {
        e.preventDefault();
        location.hash = a.getAttribute("href");
      });
    });
  }

  /* ---------- masthead ---------- */

  function renderMasthead(list) {
    const album = state.albums.find((a) => a.slug === state.route.album);
    const title = album ? album.title : "All photos";
    el.title.textContent = title;
    document.title = state.lib.site.title ? `${title} — ${state.lib.site.title}` : title;

    el.lede.hidden = false;
    if (album) {
      el.lede.textContent = album.description || "";
      el.lede.hidden = !album.description;
    } else {
      el.lede.textContent = state.lib.site.tagline || "";
      el.lede.hidden = !state.lib.site.tagline;
    }

    if (state.q) {
      el.note.hidden = false;
      el.note.innerHTML = "";
      const label = document.createElement("span");
      label.textContent = "Search: ";
      const q = document.createElement("q");
      q.textContent = state.q;
      const clear = document.createElement("button");
      clear.type = "button";
      clear.textContent = "Clear search";
      clear.addEventListener("click", () => setQuery(""));
      el.note.append(label, q, clear);
    } else {
      el.note.hidden = true;
      el.note.innerHTML = "";
    }

    const facts = [];
    facts.push([state.q ? "Matches" : "Photos", String(list.length)]);
    if (!state.q) facts.push(["Album", String(album ? 1 : state.albums.length)]);
    facts.push(["Period", periodLabel(list)]);
    if (album && album.credit) facts.push(["Credit", album.credit]);

    el.facts.replaceChildren(
      ...facts.map(([label, value]) => {
        const div = document.createElement("div");
        const dt = document.createElement("dt");
        dt.textContent = label;
        const dd = document.createElement("dd");
        dd.textContent = value;
        div.append(dt, dd);
        return div;
      })
    );
  }

  /* ---------- rail with albums and tags ---------- */

  function tagCounts(list) {
    const counts = new Map();
    for (const p of list) for (const t of p.tags || []) counts.set(t, (counts.get(t) || 0) + 1);
    return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "nb"));
  }

  function renderRail(list) {
    if (!state.albums.length) {
      el.rail.hidden = true;
      el.rail.replaceChildren();
      lastRailSig = "";
      return;
    }
    el.rail.hidden = false;

    const albumScope = state.route.album ? state.photos.filter((p) => p.album === state.route.album) : state.photos;
    const tags = tagCounts(state.q ? list : albumScope).slice(0, 9);
    const activeTag = state.tokens.length === 1 ? norm(state.q).trim() : null;
    const sig = [state.route.album, tags.map((t) => t[0]).join(","), activeTag].join("|");
    if (sig === lastRailSig) return;
    lastRailSig = sig;

    const albumGroup = document.createElement("div");
    albumGroup.className = "rail-group";

    const all = document.createElement("button");
    all.type = "button";
    all.className = "chip";
    all.append("All", counter(state.photos.length));
    all.setAttribute("aria-pressed", String(!state.route.album));
    all.addEventListener("click", () => {
      location.hash = "#/";
    });
    albumGroup.append(all);

    for (const album of state.albums) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "chip";
      b.append(album.title, counter(album.count));
      b.setAttribute("aria-pressed", String(state.route.album === album.slug));
      b.addEventListener("click", () => {
        location.hash = albumHref(album.slug);
      });
      albumGroup.append(b);
    }

    const frag = document.createDocumentFragment();
    frag.append(albumGroup);

    if (tags.length) {
      const sep = document.createElement("span");
      sep.className = "rail-sep";
      sep.setAttribute("aria-hidden", "true");
      const tagGroup = document.createElement("div");
      tagGroup.className = "rail-group";
      for (const [tag, count] of tags) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "tag-chip";
        b.textContent = tag;
        b.setAttribute("aria-pressed", String(activeTag === norm(tag).trim()));
        b.title = `${count} ${count === 1 ? "photo" : "photos"} tagged “${tag}”`;
        b.addEventListener("click", () => {
          setQuery(activeTag === norm(tag).trim() ? "" : tag);
        });
        tagGroup.append(b);
      }
      frag.append(sep, tagGroup);
    }

    el.rail.replaceChildren(frag);
  }

  /* ---------- grid (justified layout) ---------- */

  function targetHeight(width) {
    const base = state.density === "sheet" ? 210 : 340;
    if (width > 1500) return base;
    if (width > 1100) return base * 0.9;
    if (width > 820) return base * 0.78;
    if (width > 620) return base * 0.66;
    if (width > 440) return base * 0.5;
    return base * 0.4;
  }

  function computeRows(items, width, gap, target) {
    const rows = [];
    let cur = [];
    let sum = 0;

    for (const item of items) {
      // Fill the row until it would become wider than the container at the target
      // height. Then choose whether the photo belongs in this row or the next: the
      // option that gives a row height closest to the target keeps the rhythm steadier.
      // A row with only one photo leaves a large empty space on the right,
      // so we always take at least two photos per row (except the last one).
      if (cur.length > 1 && (sum + item.aspect) * target + gap * cur.length >= width) {
        const hWith = (width - gap * cur.length) / (sum + item.aspect);
        const hWithout = (width - gap * (cur.length - 1)) / sum;
        if (Math.abs(Math.log(hWith / target)) > Math.abs(Math.log(hWithout / target))) {
          rows.push({ items: cur, sum, last: false });
          cur = [];
          sum = 0;
        }
      }
      cur.push(item);
      sum += item.aspect;
    }
    if (cur.length) rows.push({ items: cur, sum, last: true });

    return rows.map((row) => {
      const n = row.items.length;
      let height;

      if (row.last) {
        const needed = row.sum * target + gap * (n - 1);
        height = needed > width * 0.98 ? (width - gap * (n - 1)) / row.sum : target;
      } else {
        height = (width - gap * (n - 1)) / row.sum;
        // A row can never become taller than the space allows without overflowing,
        // so here it is only clamped downwards.
        height = Math.min(height, target * 1.3);
      }

      const widths = row.items.map((i) => i.aspect * height);
      let gaps = new Array(Math.max(0, n - 1)).fill(gap);

      // When the row has been clamped upwards, space is left over: give it to the gaps
      // instead of one large hole on the right.
      const leftover = width - (widths.reduce((a, b) => a + b, 0) + gap * (n - 1));
      if (leftover > 0 && n > 1) {
        const extra = Math.min(leftover / (n - 1), gap * 2);
        gaps = gaps.map(() => gap + extra);
      }

      return {
        items: row.items,
        height: Math.round(height),
        widths: widths.map((w) => Math.round(w * 100) / 100),
        gaps,
      };
    });
  }

  function buildTile(p) {
    const a = document.createElement("a");
    a.className = "tile";
    a.href = hrefFor(p);
    a.dataset.id = p.id;
    a.setAttribute("aria-label", altFor(p));
    a.style.setProperty("--tile", p.color || "#1a1816");

    const img = document.createElement("img");
    img.alt = altFor(p);
    img.loading = "lazy";
    img.decoding = "async";
    img.width = p.w;
    img.height = p.h;
    img.src = p.srcs[0].url;
    img.srcset = p.srcs.map((s) => `${s.url} ${s.w}w`).join(", ");
    const markLoaded = () => img.classList.add("is-loaded");
    img.addEventListener("load", markLoaded, { once: true });
    if (img.complete && img.naturalWidth) markLoaded();

    const cap = document.createElement("span");
    cap.className = "cap";
    const t = document.createElement("span");
    t.className = "cap-t";
    const n = document.createElement("b");
    n.className = "cap-n";
    const label = document.createElement("span");
    label.className = "cap-label";
    t.append(n, label);
    const s = document.createElement("span");
    s.className = "cap-s";
    cap.append(t, s);
    a.append(img, cap);
    return a;
  }

  function captionFor(p) {
    if (!state.tokens.length) {
      return {
        title: p.title || p.albumTitle,
        sub: [p.place, shortDate(p.date)].filter(Boolean).join(" · "),
      };
    }
    const fields = [
      ["Place", [p.place]],
      ["Description", [p.description]],
      ["Tags", p.tags || []],
      ["Title", [p.title]],
      ["Camera", [[p.camera, p.lens].filter(Boolean).join(" · ")]],
      ["Archive", [p.albumTitle]],
      ["File", [p.name]],
      ["Licence", [p.license]],
    ];
    const hits = fields
      .filter(([, values]) => values.some((v) => v && state.tokens.every((t) => norm(v).includes(t))))
      .map(([label]) => label);
    const labels = hits.length ? hits.slice(0, 2).join(" · ") : "Matches";
    const snippetSource = p.place || p.description || p.title || p.name;
    return { title: p.title || p.albumTitle, sub: `${labels}: ${truncate(snippetSource, 68)}` };
  }

  function hexToRgba(hex, alpha) {
    let h = hex.replace("#", "");
    if (h.length === 3) h = h.split("").map((c) => c + c).join("");
    const n = parseInt(h.slice(0, 6), 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
  }

  function counter(n) {
    const span = document.createElement("span");
    span.className = "n";
    span.textContent = String(n);
    return span;
  }

  // Mutes the image surface's dominant colour so the stage becomes a faint tone, not a wall of colour.
  function tint(hex) {
    if (!hex || hex[0] !== "#" || hex.length !== 7) return "#0b0a09";
    const mix = (v) => Math.round(Number(v) * 0.22);
    const r = mix(hex.slice(1, 3));
    const g = mix(hex.slice(3, 5));
    const b = mix(hex.slice(5, 7));
    return `rgb(${r + 8}, ${g + 7}, ${b + 6})`;
  }

  function shortSource(url) {
    try {
      const u = new URL(url);
      const host = u.hostname.replace(/^www\./, "");
      if (host === "commons.wikimedia.org") return "Wikimedia Commons";
      if (host.endsWith("flickr.com")) return "Flickr";
      return host;
    } catch {
      return url;
    }
  }

  function truncate(text, max) {
    if (!text) return "";
    return text.length > max ? `${text.slice(0, max - 1).trimEnd()}…` : text;
  }

  function buildGrid(list) {
    // The grid may have been hidden by an empty state: show it before we measure.
    el.grid.hidden = false;
    const width = el.grid.clientWidth;
    if (!width) return;

    state.index = -1;

    if (!list.length) {
      lastGridSig = "";
      el.grid.replaceChildren();
      el.grid.hidden = true;
      el.state.hidden = false;
      const searching = state.tokens.length > 0;
      if (searching) {
        el.state.innerHTML = `<h2>No photos match</h2><p>Try another word, or <button class="linklike" type="button" data-clear>clear the search</button> to see the whole archive.</p>`;
      } else if (!state.albums.length) {
        // The public should not see build instructions; they are only shown when the page is opened locally.
        const local = location.protocol === "file:";
        el.state.innerHTML =
          `<h2>No photos yet</h2><p>The archive is empty for now. Check back soon.</p>` +
          (local
            ? `<p class="hint">Owner: put the photos in <code>photos/&lt;album&gt;/</code>, write metadata in
               <code>album.json</code> alongside, and run <code>.venv/bin/python scripts/build.py</code>.</p>`
            : "");
      } else {
        const local = location.protocol === "file:";
        el.state.innerHTML =
          `<h2>Empty album</h2><p>There are no photos in this album yet.</p>` +
          (local
            ? `<p class="hint">Owner: put files in <code>photos/${state.route.album}/</code> and run <code>.venv/bin/python scripts/build.py</code>.</p>`
            : "");
      }
      const clear = $("[data-clear]", el.state);
      if (clear) clear.addEventListener("click", () => setQuery(""));
      return;
    }

    el.state.hidden = true;
    el.grid.classList.toggle("is-search", state.tokens.length > 0);

    const gap = state.density === "sheet" ? 3 : 14;
    const rows = computeRows(list, width, gap, targetHeight(width));

    const rowsEl = document.createElement("div");
    rowsEl.className = "rows";
    rowsEl.style.gap = `${gap}px`;
    el.grid.replaceChildren(rowsEl);

    // The grid is virtualised: the rows get the right height immediately, but
    // the tiles are only built once the row approaches the viewport. Creating 2000 tiles
    // in one go costs several seconds of main-thread work and delays LCP.
    const keep = new Set(list.map((p) => p.id));
    for (const key of tileCache.keys()) if (!keep.has(key)) tileCache.delete(key);
    if (state.gridObserver) state.gridObserver.disconnect();

    // Starting index per row, so the numbering on the tiles is correct regardless
    // of the order in which the rows are filled.
    const starts = [];
    let running = 0;
    for (const row of rows) {
      starts.push(running);
      running += row.items.length;
    }

    const rowEls = rows.map((row, index) => {
      const rowEl = document.createElement("div");
      rowEl.className = "row";
      rowEl.style.gap = "0px";
      rowEl.style.height = `${row.height}px`;
      rowEl.dataset.row = String(index);
      rowsEl.append(rowEl);
      return rowEl;
    });

    const fillRow = (index) => {
      const rowEl = rowEls[index];
      if (!rowEl || rowEl.dataset.filled === "1") return;
      const row = rows[index];
      rowEl.dataset.filled = "1";
      row.items.forEach((p, i) => {
        let tile = tileCache.get(p.id);
        if (!tile) {
          tile = buildTile(p);
          tileCache.set(p.id, tile);
        }
        const w = row.widths[i];
        tile.style.width = `${w}px`;
        tile.style.height = `${row.height}px`;
        tile.style.marginRight = i < row.gaps.length ? `${row.gaps[i]}px` : "0px";
        const img = tile.firstChild;
        img.sizes = `${Math.round(w)}px`;
        const n = starts[index] + i + 1;
        // The first photos are above the fold: they must not be lazy-loaded, and they
        // must not fade in — an opacity transition delays LCP by several seconds.
        img.loading = n <= 6 ? "eager" : "lazy";
        if (n <= 3) img.fetchPriority = "high";
        if (n <= 6) img.style.transition = "none";
        const cap = captionFor(p);
        tile.querySelector(".cap-n").textContent = pad2(n);
        tile.querySelector(".cap-label").textContent = cap.title;
        tile.querySelector(".cap-s").textContent = cap.sub;
        rowEl.append(tile);
      });
    };

    state.gridObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) fillRow(Number(entry.target.dataset.row));
        }
      },
      { rootMargin: "1200px 0px" },
    );
    for (const rowEl of rowEls) state.gridObserver.observe(rowEl);
    // The first screen should have photos without waiting for the observer.
    for (let i = 0; i < Math.min(3, rows.length); i += 1) fillRow(i);
  }

  /* ---------- rendering ---------- */

  function render(force = false) {
    if (!state.lib) return;
    // The footer is kept hidden until the first render is ready (see .foot in CSS).
    document.body.classList.add("is-ready");

    const viewKey = `${state.route.album || ""}|${state.route.page || ""}`;
    if (viewKey !== render._viewKey) {
      render._viewKey = viewKey;
      window.scrollTo(0, 0);
    }

    // Pages (markdown) are shown instead of the grid.
    if (state.route.page) {
      renderPage(force);
      return;
    }
    el.page.hidden = true;
    el.rail.hidden = false;

    const list = visiblePhotos();
    const sig = [state.q, state.route.album, state.density, Math.round(el.grid.clientWidth)].join("|");
    // Masthead and rail are drawn before the grid: otherwise they push the grid down
    // after it has been measured, and the page gets a large layout shift.
    renderMasthead(list);
    renderRail(list);
    if (force || sig !== lastGridSig) {
      lastGridSig = sig;
      buildGrid(list);
    }
    renderPageNav();
    syncLightbox(list);
    if (el.live && !state.route.photoId) {
      el.live.textContent = state.q
        ? `${list.length} matches for ${state.q}`
        : `${list.length} photos`;
    }
  }

  /* ---------- viewer ---------- */

  function syncLightbox(list) {
    const wanted = state.route.photoId;
    if (!wanted) {
      if (el.lb.open) el.lb.close();
      state.index = -1;
      paintedId = null;
      return;
    }
    const i = list.findIndex((p) => p.id === wanted);
    if (i < 0) {
      if (el.lb.open) el.lb.close();
      return;
    }
    if (state.index === i && el.lb.open && paintedId === list[i].id) return;
    state.index = i;
    paintedId = list[i].id;
    state.lastPhotoId = list[i].id;
    paintLightbox(list);
    if (!el.lb.open) {
      el.lb.showModal();
      el.lb.scrollTop = 0;
      el.lb.scrollLeft = 0;
      document.body.classList.add("lb-open");
      requestAnimationFrame(() => el.lbClose.focus({ preventScroll: true }));
    }
  }

  function paintLightbox(list) {
    const p = list[state.index];
    if (!p) return;
    const prev = list[(state.index - 1 + list.length) % list.length];
    const next = list[(state.index + 1) % list.length];

    el.lbAlbum.textContent = p.albumTitle;
    el.lbFile.textContent = p.name;
    el.lbCounter.textContent = `${pad2(state.index + 1)} / ${pad2(list.length)}`;
    if (el.live) {
      el.live.textContent = `Photo ${state.index + 1} of ${list.length}: ${p.title || p.albumTitle}`;
    }
    el.lbStage.style.setProperty("--stage", tint(p.color));

    el.lbImg.src = p.alpha || p.full;
    el.lbImg.alt = altFor(p);
    el.lbImg.width = p.w;
    el.lbImg.height = p.h;

    el.lbTitle.textContent = p.title || p.name;
    el.lbDesc.textContent = p.description || "";
    el.lbDesc.hidden = !p.description;

    el.lbTags.replaceChildren(
      ...(p.tags || []).map((tag) => {
        const li = document.createElement("li");
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = tag;
        b.addEventListener("click", () => {
          location.hash = albumHref(state.route.album || "all");
          setQuery(tag);
        });
        li.append(b);
        return li;
      })
    );

    const rows = [
      ["Place", p.place],
      ["Date", dayLabel(p.date)],
      ["Camera", p.camera],
      ["Lens", p.lens],
      ["Aperture", p.aperture],
      ["Shutter", p.exposure],
      ["ISO", p.iso],
      ["Focal length", p.focal],
      ["Size", p.w && p.h ? `${p.w} × ${p.h}` : ""],
      ["File", p.file],
      ["Photographer", p.credit],
      ["Licence", p.license, p.licenseUrl],
      ["Source", p.sourceUrl ? shortSource(p.sourceUrl) : "", p.sourceUrl],
    ].filter(([, v]) => v);

    el.lbMeta.replaceChildren(
      ...rows.map(([label, value, href]) => {
        const div = document.createElement("div");
        const dt = document.createElement("dt");
        dt.textContent = label;
        const dd = document.createElement("dd");
        if (href) {
          const a = document.createElement("a");
          a.href = href;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = value;
          dd.append(a);
        } else {
          dd.textContent = value;
        }
        div.append(dt, dd);
        return div;
      })
    );

    el.lbDownload.href = p.full;
    el.lbDownload.setAttribute("download", p.full.split("/").pop());

    buildStrip(list, prev, next);
  }

  function buildStrip(list, prev, next) {
    const hadFocus = el.lbStrip.contains(document.activeElement);
    el.lbStrip.setAttribute("role", "group");
    el.lbStrip.setAttribute("aria-label", "Other photos in the selection");
    const max = 240;
    const slice = list.length > max ? list.slice(Math.max(0, state.index - max / 2), Math.max(0, state.index - max / 2) + max) : list;

    el.lbStrip.replaceChildren(
      ...slice.map((p) => {
        const b = document.createElement("button");
        b.type = "button";
        b.setAttribute("aria-label", p.title || p.name);
        const active = p.id === list[state.index].id;
        b.setAttribute("aria-current", String(active));
        b.tabIndex = active ? 0 : -1;
        const img = document.createElement("img");
        img.src = p.srcs[0].url;
        img.alt = "";
        img.loading = "lazy";
        img.decoding = "async";
        b.append(img);
        b.addEventListener("click", () => {
          location.hash = hrefFor(p);
        });
        return b;
      })
    );

    const active = $('[aria-current="true"]', el.lbStrip);
    if (active) {
      // Only the filmstrip should scroll: scrollIntoView would also scroll the dialog
      // and the info sheet, so the photo could disappear from view.
      const strip = el.lbStrip.getBoundingClientRect();
      const thumb = active.getBoundingClientRect();
      if (thumb.left < strip.left || thumb.right > strip.right) {
        const target = thumb.left - strip.left - (strip.width - thumb.width) / 2;
        el.lbStrip.scrollLeft += target;
      }
      if (hadFocus) active.focus({ preventScroll: true });
    }

    // preload the neighbours
    for (const p of [prev, next]) {
      const im = new Image();
      im.src = p.full;
    }
  }

  /* Service worker: caches the shell, photos and library.json. Registered after
     the page has loaded, so it does not compete with the first render. */
  function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    const secure = location.protocol === "https:" || location.hostname === "localhost";
    if (!secure) return;
    const whenIdle = window.requestIdleCallback || ((cb) => setTimeout(cb, 1500));
    window.addEventListener("load", () => {
      // Register when idle: the installation must not compete with LCP.
      whenIdle(() => {
        // Relative path: the site also runs from a subdirectory (GitHub Pages).
        navigator.serviceWorker.register("sw.js").catch(() => {
          /* without a service worker the page works as before */
        });
      });
    });
  }

  /* ---------- events ---------- */

  let qTimer;
  function setQuery(value) {
    clearTimeout(qTimer);
    state.q = value;
    el.q.value = value;
    updateTokens();
    render(true);
    if (value) el.q.focus({ preventScroll: true });
  }

  function bindEvents() {
    el.q.addEventListener("input", () => {
      state.q = el.q.value;
      updateTokens();
      if (state.route.page) {
        // Search belongs to the archive: go there with the search preserved.
        location.hash = "#/";
        return;
      }
      clearTimeout(qTimer);
      qTimer = setTimeout(() => render(true), 110);
    });

    el.q.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setQuery("");
      }
    });

    el.qClear.addEventListener("click", () => setQuery(""));

    $$(".density button").forEach((b) =>
      b.addEventListener("click", () => {
        state.density = b.dataset.density;
        localStorage.setItem("bb-density", state.density);
        document.body.dataset.density = state.density;
        $$(".density button").forEach((x) => {
          x.classList.toggle("is-on", x === b);
          x.setAttribute("aria-pressed", String(x === b));
        });
        render(true);
      })
    );

    window.addEventListener("hashchange", () => {
      applyRoute();
    });

    window.addEventListener("keydown", (e) => {
      if (e.key === "/" && document.activeElement !== el.q && !el.lb.open) {
        e.preventDefault();
        el.q.focus();
        el.q.select();
      }
    });

    el.lbClose.addEventListener("click", () => {
      location.hash = albumHref(state.route.album || "all");
    });

    el.lb.addEventListener("cancel", (e) => {
      e.preventDefault();
      location.hash = albumHref(state.route.album || "all");
    });

    el.lb.addEventListener("close", () => {
      document.body.classList.remove("lb-open");
      el.lb.scrollTop = 0;
      el.lb.scrollLeft = 0;
      const id = state.lastPhotoId;
      if (state.route.photoId) location.hash = albumHref(state.route.album || "all");
      if (id) {
        // The browser sets focus back to the trigger when the dialog closes;
        // wait until it has done so before we put focus on the tile.
        setTimeout(() => {
          const tile = document.querySelector(`.tile[data-id="${CSS.escape(id)}"]`);
          if (tile) tile.focus({ preventScroll: true });
        }, 80);
      }
    });

    el.lb.addEventListener("click", (e) => {
      if (e.target === el.lb || e.target === el.lbStage) {
        location.hash = albumHref(state.route.album || "all");
      }
    });

    el.lb.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight") {
        e.preventDefault();
        step(1);
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        step(-1);
      } else if (e.key === "Home") {
        e.preventDefault();
        jumpTo(0);
      } else if (e.key === "End") {
        e.preventDefault();
        jumpTo(visiblePhotos().length - 1);
      }
    });

    el.lbPrev.addEventListener("click", () => step(-1));
    el.lbNext.addEventListener("click", () => step(1));

    /* ---------- swipe on mobile ----------
       A horizontal drag changes photo, with a little resistance and a glide effect.
       A vertical drag goes to the page or the info sheet (touch-action: pan-y). */
    let swipe = null;

    const isControl = (node) =>
      !!(node && node.closest && node.closest("button, a, input, .lb-foot, .lb-bar"));

    el.lb.addEventListener(
      "touchstart",
      (e) => {
        if (e.touches.length !== 1 || isControl(e.target)) {
          swipe = null;
          return;
        }
        const t = e.touches[0];
        swipe = { x: t.clientX, y: t.clientY, dx: 0, dy: 0, started: Date.now(), locked: false };
      },
      { passive: true },
    );

    el.lb.addEventListener(
      "touchmove",
      (e) => {
        if (!swipe) return;
        const t = e.touches[0];
        swipe.dx = t.clientX - swipe.x;
        swipe.dy = t.clientY - swipe.y;
        if (!swipe.locked && Math.abs(swipe.dx) > Math.abs(swipe.dy) + 6 && Math.abs(swipe.dx) > 8) {
          swipe.locked = true;
        }
        if (swipe.locked) {
          if (e.cancelable) e.preventDefault();
          el.lbImg.style.translate = `calc(-50% + ${Math.round(swipe.dx * 0.55)}px) -50%`;
        }
      },
      { passive: false },
    );

    const endSwipe = () => {
      if (!swipe) return;
      const { dx, dy, started, locked } = swipe;
      swipe = null;
      el.lbImg.style.translate = "";
      if (!locked) return;
      const elapsed = Date.now() - started;
      const far = Math.abs(dx) > 64;
      const flick = Math.abs(dx) > 34 && elapsed < 300;
      if (far || flick) {
        step(dx < 0 ? 1 : -1);
      } else if (Math.abs(dy) < 40) {
        // A light tap on the photo in landscape closes the info sheet.
        if (el.lb.classList.contains("show-info") && window.matchMedia("(orientation: landscape) and (max-height: 560px)").matches) {
          setInfoVisible(false);
        }
      }
    };
    el.lb.addEventListener("touchend", endSwipe, { passive: true });
    el.lb.addEventListener("touchcancel", () => {
      swipe = null;
      el.lbImg.style.translate = "";
    }, { passive: true });

    /* ---------- info below the photo ----------
       In portrait we remember the choice the user made. In landscape the photo must
       always start full screen, so there the sheet is closed until asked for. */
    const INFO_KEY = "bb:lbInfo";
    const landscapeQ = window.matchMedia("(orientation: landscape) and (max-height: 560px)");
    let userWantsInfo = storageGet(INFO_KEY) !== "0";
    let landscapeInfo = false;

    function applyInfo() {
      const visible = landscapeQ.matches ? landscapeInfo : userWantsInfo;
      el.lb.classList.toggle("is-info-hidden", !visible);
      el.lb.classList.toggle("show-info", visible);
      el.lbInfoToggle.setAttribute("aria-expanded", String(visible));
      el.lbInfoToggle.setAttribute("aria-label", visible ? "Hide information" : "Show information");
      // In landscape the photo must shrink into the space above the sheet, not lie behind it.
      const sheet = landscapeQ.matches && visible ? el.lbFoot.offsetHeight : 0;
      el.lb.style.setProperty("--lb-sheet-h", `${sheet}px`);
    }
    function setInfoVisible(visible) {
      if (landscapeQ.matches) landscapeInfo = visible;
      else {
        userWantsInfo = visible;
        storageSet(INFO_KEY, visible ? "1" : "0");
      }
      applyInfo();
    }
    el.lbInfoToggle.addEventListener("click", () => {
      const visible = landscapeQ.matches ? landscapeInfo : userWantsInfo;
      setInfoVisible(!visible);
    });
    landscapeQ.addEventListener("change", () => {
      applyInfo();
      // Rotation can leave a scroll position in the dialog or the sheet,
      // and an interrupted swipe may have offset the photo.
      el.lb.scrollTop = 0;
      el.lb.scrollLeft = 0;
      el.lbFoot.scrollTop = 0;
      el.lbImg.style.translate = "";
    });
    applyInfo();

    el.lbCopy.addEventListener("click", async () => {
      const p = visiblePhotos()[state.index];
      if (!p) return;
      const url = new URL(location.href);
      url.hash = hrefFor(p);
      url.search = state.q ? `?q=${encodeURIComponent(state.q)}` : "";
      const ok = await copyText(url.toString());
      toast(ok ? "Link copied" : "Could not copy");
      el.lbCopy.textContent = ok ? "Copied" : "Failed";
      setTimeout(() => (el.lbCopy.textContent = "Copy link"), 1600);
    });

    let raf = null;
    const ro = new ResizeObserver(() => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => render());
    });
    ro.observe(el.grid);
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback for browsers without clipboard permission (or without focus).
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.cssText = "position:fixed;top:-1000px;opacity:0";
        document.body.append(ta);
        ta.select();
        const ok = document.execCommand("copy");
        ta.remove();
        return ok;
      } catch {
        return false;
      }
    }
  }

  function step(delta) {
    const list = visiblePhotos();
    if (list.length < 2) return;
    jumpTo((state.index + delta + list.length) % list.length);
  }

  function jumpTo(index) {
    const list = visiblePhotos();
    const p = list[index];
    if (!p) return;
    if (el.lb.open && location.protocol !== "file:") {
      // Navigation inside the viewer must not add new history entries.
      history.replaceState(null, "", hrefFor(p));
      applyRoute();
    } else {
      location.hash = hrefFor(p);
    }
  }

  boot();
  registerServiceWorker();
})();
