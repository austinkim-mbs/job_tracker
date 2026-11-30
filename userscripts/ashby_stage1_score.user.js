// ==UserScript==
// @name         Ashby Stage 1 Score
// @namespace    job_tracker
// @version      1.0.0
// @description  Runs the Stage-1 rule-based scorer from score_bay_area_postings.py on Ashby job pages: a score panel on postings (overview and application tabs) and a badge on each board listing.
// @match        https://jobs.ashbyhq.com/*
// @grant        GM_xmlhttpRequest
// @grant        GM_setClipboard
// @grant        GM_getValue
// @grant        GM_setValue
// @connect      api.ashbyhq.com
// @run-at       document-idle
// ==/UserScript==

(function () {
  "use strict";

  // ==STAGE1-BEGIN==
  // Port of score_bay_area_postings.py (Stage-1 gatekeeper). Keep in sync with
  // that file: same patterns, same points, same gate. No DOM access in this
  // block, so userscripts/test_ashby_stage1_parity.ts can load it under Deno.
  // After changing score_bay_area_postings.py, rerun:
  //   python userscripts/stage1_parity_export.py <out.json>
  //   deno run --no-config --allow-read userscripts/test_ashby_stage1_parity.ts userscripts/ashby_stage1_score.user.js <out.json>
  const Stage1 = (() => {
    // Python's re is Unicode-aware: \b treats accented letters as word
    // characters ("Sênior", "décadas"); JS's \b is ASCII-only. R() rewrites \b
    // into a Unicode word boundary and adds the "u" flag, so non-English JDs on
    // EU boards score the same as in score_bay_area_postings.py.
    const W = "[\\p{L}\\p{N}_]";
    const UB = `(?:(?<=${W})(?!${W})|(?<!${W})(?=${W}))`;
    const R = (src, flags = "i") => new RegExp(src.replace(/\\b/g, UB), flags + "u");

    const BAY_AREA_CITIES = [
      "san francisco", "\\bsf\\b", "oakland", "berkeley", "san jose",
      "palo alto", "mountain view", "redwood city", "san mateo",
      "sunnyvale", "menlo park", "santa clara", "fremont", "cupertino",
      "south san francisco", "burlingame", "foster city", "emeryville",
      "daly city", "walnut creek", "san rafael", "novato", "pleasanton",
      "bay area",
    ];
    const BAY_AREA_RE = R(BAY_AREA_CITIES.join("|"));

    const SWE_TITLE_PATTERNS = [
      "software engineer", "\\bswe\\b", "full[- ]?stack",
      "member of technical staff", "design engineer", "founding engineer",
      "back[- ]?end engineer", "front[- ]?end engineer",
      "application engineer", "platform engineer", "product engineer",
    ];
    const SWE_TITLE_RE = R(SWE_TITLE_PATTERNS.join("|"));
    const STRONG_SWE_TITLE_RE = R("software engineer|\\bswe\\b|full[- ]?stack|back[- ]?end engineer|front[- ]?end engineer");
    const STAFF_EXCLUDE_RE = R("(?<!technical )staff");

    const HARDWARE_ROLE_RE = R(
      "manufactur|prefabricat|sheet metal|\\bCAD\\b|SolidWorks|AutoCAD|\\bGD&T\\b|" +
      "mechanical|electrical|structural|civil engineer|thermal|\\bHVAC\\b|plumbing|" +
      "\\bRF filter|avionics|\\bPCB\\b|assembly line|tooling design|fixture tooling|fabrication|machining|" +
      "schematic capture|circuit board|automotive|bumper|fascia|aerospace structures|" +
      "power group|piping|welding|hydraulic|pneumatic|" +
      "\\bASIC\\b|\\bFPGA\\b|physical design|analog design|digital design|\\bPnR\\b|" +
      "place.and.route|propulsion|roadway|highway design|water/wastewater|" +
      "wastewater|building design|distribution design|silicon(?!\\s+valley)|semiconductor|chip design|" +
      "instructional systems",
      "i",
    );

    const DISQUALIFY_RE = R(
      "\\bqa\\b|quality assurance|\\bsdet\\b|in test\\b|devops|site reliability|\\bsre\\b|" +
      "machine learning|\\bml\\b|data engineer|security engineer|network engineer|" +
      "hardware engineer|firmware engineer|sales engineer|solutions engineer|" +
      "support engineer|field engineer|release engineer|systems engineer|test engineer|" +
      "\\bintern(ship)?\\b",
      "i",
    );

    const CATEGORY_KEYWORDS = {
      languages: ["\\bpython\\b", "\\btypescript\\b", "\\bjavascript\\b", "\\bjava\\b(?!script)",
        "\\bmysql\\b", "\\bsql\\b", "\\bpostgres(ql)?\\b"],
      frontend: ["\\breact\\b", "\\bredux\\b", "\\bd3(\\.js)?\\b", "\\bhtml5?\\b", "\\bcss3?\\b",
        "\\bmaterial.?ui\\b", "\\bnext\\.?js\\b", "\\bvue(\\.js)?\\b", "\\bangular\\b",
        "\\bsvelte\\b", "\\bfront[- ]?end\\b"],
      backend: ["\\bdjango\\b", "\\bnode\\.?js\\b", "\\brest(ful)?\\b", "\\bgraphql\\b",
        "\\bapis?\\b", "api design", "data model", "\\bfastapi\\b", "\\bflask\\b",
        "\\brails\\b", "\\bexpress(\\.js)?\\b", "\\bnest\\.?js\\b", "\\bspring\\b",
        "\\bmicroservices?\\b", "\\bback[- ]?end\\b"],
      infra: ["\\bdocker\\b", "\\bci\\s?/\\s?cd\\b", "\\bterraform\\b", "\\baws\\b",
        "\\bgithub actions\\b", "\\bcloud\\b", "\\bgcp\\b"],
      data: ["\\bpandas\\b", "\\bnumpy\\b", "\\bjupyter\\b", "\\betl\\b", "data pipeline"],
    };
    const CATEGORY_RES = Object.fromEntries(
      Object.entries(CATEGORY_KEYWORDS).map(([c, ps]) => [c, ps.map((p) => R(p))]),
    );
    const CATEGORY_POINTS = { languages: 15, frontend: 10, backend: 10, infra: 5, data: 5 };
    const BASE_SCORE = 40;

    // Python: ("Go/Golang", r"(?-i:\bGo\b)|\bgolang\b") under IGNORECASE -- "Go" is
    // case-sensitive, "golang" is any case. JS has no portable inline flag, so
    // the any-case part is spelled out.
    const STACK_MISMATCH_SIGNALS = [
      ["Go/Golang", R("\\bGo\\b|\\b[Gg][Oo][Ll][Aa][Nn][Gg]\\b", "g")],
      ["PHP", R("\\bphp\\b", "gi")],
      ["C++", R("c\\+\\+", "gi")],
      ["C#/.NET", R("c#|\\.net\\b", "gi")],
      ["Rust", R("\\brust\\b", "gi")],
    ];
    const RESUME_LANGUAGE_RE = R("\\bpython\\b|\\btypescript\\b|\\bjavascript\\b|\\bjava\\b(?!script)");
    const ALTERNATIVES_WINDOW = 60;

    const SENIORITY_PATTERNS = [
      ["over", R("principal|founding|tech(nical)?\\s+lead|\\blead\\b|(?<!technical )staff")],
      ["senior", R("senior|\\bsr\\.?\\b")],
      ["junior", R("junior|\\bjr\\.?\\b|entry.?level|new grad")],
    ];
    const DOMAIN_BONUS_RE = R("biotech|therapeutics|biosciences|genomics|life sciences|pharmaceutical");
    const REMOTE_RES = [
      R("^\\s*remote\\s*$"),
      R("remote.{0,20}\\b(us|usa|u\\.s\\.|united states)\\b"),
      R("\\b(us|usa|united states)\\b.{0,5}remote"),
    ];

    const STAGE1_PASS_THRESHOLD = 55;
    const MIN_DESCRIPTION_CHARS = 300;

    // html.unescape equivalent. In the browser each entity is decoded by the
    // HTML parser (full HTML5 table, like Python's); without a DOM, a table of
    // the entities that actually show up in JDs.
    const NAMED = {
      amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0", mdash: "\u2014", ndash: "\u2013",
      rsquo: "\u2019", lsquo: "\u2018", rdquo: "\u201d", ldquo: "\u201c", hellip: "\u2026", bull: "\u2022",
      middot: "\u00b7", copy: "\u00a9", reg: "\u00ae", trade: "\u2122", eacute: "\u00e9", rarr: "\u2192",
      larr: "\u2190", times: "\u00d7", deg: "\u00b0", euro: "\u20ac", pound: "\u00a3", cent: "\u00a2",
    };
    let decodeEl = null;
    function decodeEntity(ent) {
      if (typeof document !== "undefined") {
        decodeEl = decodeEl || document.createElement("textarea");
        decodeEl.innerHTML = ent;
        return decodeEl.value;
      }
      const m = ent.match(/^&#(x?)([0-9a-f]+);?$/i);
      if (m) {
        const cp = parseInt(m[2], m[1] ? 16 : 10);
        try { return String.fromCodePoint(cp); } catch { return ent; }
      }
      const n = ent.match(/^&([a-z][a-z0-9]*);?$/i);
      return n && Object.prototype.hasOwnProperty.call(NAMED, n[1]) ? NAMED[n[1]] : ent;
    }
    function unescapeHtml(s) {
      return s.replace(/&(?:#x[0-9a-f]+|#\d+|[a-z][a-z0-9]*);?/gi, decodeEntity);
    }
    function cleanDescription(description) {
      const text = unescapeHtml(unescapeHtml(description || "")).replace(/<[^>]+>/g, " ");
      return text.replace(/\s+/g, " ");
    }

    function findStackMismatch(text) {
      for (const [label, re] of STACK_MISMATCH_SIGNALS) {
        re.lastIndex = 0;
        let m;
        while ((m = re.exec(text))) {
          const end = m.index + m[0].length;
          const win = text.slice(Math.max(0, m.index - ALTERNATIVES_WINDOW), end + ALTERNATIVES_WINDOW);
          if (!RESUME_LANGUAGE_RE.test(win)) return { label, hit: m[0], context: win };
          if (m[0].length === 0) re.lastIndex++;
        }
      }
      return null;
    }

    function classifySeniority(title) {
      for (const [label, re] of SENIORITY_PATTERNS) if (re.test(title)) return label;
      return "mid";
    }

    function scorePosting(title, description) {
      const text = `${title}\n${cleanDescription(description)}`;
      const matched = [];
      const gaps = [];
      const hits = {};
      for (const [cat, res] of Object.entries(CATEGORY_RES)) {
        let hit = null;
        for (const re of res) { const m = text.match(re); if (m) { hit = m[0]; break; } }
        if (hit !== null) { matched.push(cat); hits[cat] = hit; } else gaps.push(cat);
      }
      const mismatch = findStackMismatch(text);
      const seniority = classifySeniority(title);
      const domainHit = text.match(DOMAIN_BONUS_RE);

      let score = BASE_SCORE + matched.reduce((s, c) => s + CATEGORY_POINTS[c], 0);
      if (mismatch) score -= 15;
      if (seniority === "over") score -= 25;
      if (domainHit) score += 5;
      score = Math.max(0, Math.min(100, score));

      const notes = [
        `skills matched: ${matched.length ? matched.join(", ") : "none"}`,
        `gaps: ${gaps.length ? gaps.join(", ") : "none"}`,
      ];
      if (mismatch) notes.push(`stack mismatch: ${mismatch.label}`);
      if (seniority === "over") notes.push("over-leveled (Staff/Principal/Founding/Tech Lead-type role vs ~4-5 YOE)");
      else if (seniority === "senior") notes.push("senior-leaning, included (no seniority penalty)");
      else if (seniority === "junior") notes.push("junior/entry-level, included (no seniority penalty)");
      else notes.push("good seniority match (mid-level IC)");
      if (domainHit) notes.push("domain bonus: biotech/life-sciences overlap with candidate background");

      return { score, notes: notes.join("; "), matched, gaps, hits, mismatch, seniority, domainHit: domainHit ? domainHit[0] : null };
    }

    function stage1Gate(title, description, score) {
      if (score == null) score = scorePosting(title, description).score;
      if (classifySeniority(title) === "over") return [false, "over-leveled title"];
      if (cleanDescription(description).length < MIN_DESCRIPTION_CHARS) return [true, "description too short to keyword-score; needs a Stage-2 read"];
      if (score < STAGE1_PASS_THRESHOLD) return [false, `keyword score ${score} < ${STAGE1_PASS_THRESHOLD}`];
      return [true, `keyword score ${score} >= ${STAGE1_PASS_THRESHOLD}`];
    }

    function isHardwareFlavoredRole(title, description) {
      if (STRONG_SWE_TITLE_RE.test(title || "")) return false;
      return HARDWARE_ROLE_RE.test(title || "") || HARDWARE_ROLE_RE.test(description || "");
    }

    // Query-level filters from build_stage1_queryset (minus the 90-day cutoff).
    // locations: raw location strings; remoteUS: the platform says remote + US.
    function locationCheck(locations, workplaceType, remoteUS) {
      const all = locations.filter(Boolean);
      if (all.some((l) => BAY_AREA_RE.test(l))) return { ok: true, why: "Bay Area" };
      const remoteStr = all.some((l) => REMOTE_RES.some((re) => re.test(l)));
      if (remoteStr || (/^remote$/i.test(workplaceType || "") && remoteUS)) return { ok: true, why: "Remote (US)" };
      return { ok: false, why: `Not Bay Area / remote-US (${all.join("; ") || "no location"})` };
    }

    function evaluate({ title, description, locations = [], workplaceType = "", remoteUS = false }) {
      const filters = [];
      const titleOk = SWE_TITLE_RE.test(title);
      filters.push({ ok: titleOk, why: titleOk ? `SWE title (${title.match(SWE_TITLE_RE)[0]})` : "Title not in SWE whitelist" });
      if (STAFF_EXCLUDE_RE.test(title)) filters.push({ ok: false, why: "Staff title (excluded in query)" });
      const dq = title.match(DISQUALIFY_RE);
      if (dq) filters.push({ ok: false, why: `Adjacent-discipline title (${dq[0]})` });
      const clean = cleanDescription(description);
      if (titleOk && isHardwareFlavoredRole(title, clean)) {
        const hw = (title.match(HARDWARE_ROLE_RE) || clean.match(HARDWARE_ROLE_RE))[0];
        filters.push({ ok: false, why: `Hardware-flavored role (${hw})` });
      }
      const loc = locationCheck(locations, workplaceType, remoteUS);
      filters.push(loc);
      const s = scorePosting(title, description);
      const [pass, reason] = stage1Gate(title, description, s.score);
      const inQuery = filters.every((f) => f.ok);
      return { ...s, pass, reason, filters, inQuery, reachesStage2: inQuery && pass, descriptionChars: clean.length };
    }

    return {
      cleanDescription, scorePosting, stage1Gate, classifySeniority, isHardwareFlavoredRole,
      locationCheck, evaluate, CATEGORY_POINTS, BASE_SCORE, STAGE1_PASS_THRESHOLD,
    };
  })();
  // ==STAGE1-END==

  if (typeof document === "undefined") return; // loaded by the parity test

  // ---------------------------------------------------------------- storage
  const gmGet = typeof GM_getValue === "function" ? GM_getValue : (_k, d) => d;
  const gmSet = typeof GM_setValue === "function" ? GM_setValue : () => {};


  // ------------------------------------------------------------- page model
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  function route() {
    const parts = location.pathname.split("/").filter(Boolean).map(decodeURIComponent);
    if (!parts.length) return null;
    const slug = parts[0];
    if (parts[1] && UUID.test(parts[1])) return { kind: parts[2] === "application" ? "application" : "posting", slug, id: parts[1] };
    if (parts.length === 1) return { kind: "board", slug };
    return null;
  }

  function gmFetchJson(url) {
    return new Promise((resolve, reject) => {
      if (typeof GM_xmlhttpRequest !== "function") { reject(new Error("GM_xmlhttpRequest unavailable")); return; }
      GM_xmlhttpRequest({
        method: "GET", url, timeout: 20000,
        onload: (r) => { if (r.status !== 200) { reject(new Error(`HTTP ${r.status}`)); return; } try { resolve(JSON.parse(r.responseText)); } catch (e) { reject(e); } },
        onerror: () => reject(new Error("network error")),
        ontimeout: () => reject(new Error("timeout")),
      });
    });
  }

  // Public posting API: one call per board, descriptionPlain is the same text
  // fetch_postings.py stores, so scores here match the pipeline's.
  const boardCache = new Map();
  function boardJobs(slug) {
    if (!boardCache.has(slug)) {
      boardCache.set(slug, gmFetchJson(`https://api.ashbyhq.com/posting-api/job-board/${encodeURIComponent(slug)}?includeCompensation=true`)
        .then((j) => j.jobs || [])
        .catch(() => null));
    }
    return boardCache.get(slug);
  }

  // Fallback for unlisted postings / boards with the API off: the posting
  // page's server-rendered window.__appData (same as fetch_ashby_scraped).
  async function appDataPosting(slug, id) {
    const resp = await fetch(`/${encodeURIComponent(slug)}/${id}`, { credentials: "omit" });
    const html = await resp.text();
    const marker = "window.__appData = ";
    const i = html.indexOf(marker);
    if (i < 0) return null;
    let depth = 0, inStr = false, esc = false, start = i + marker.length;
    for (let k = start; k < html.length; k++) {
      const c = html[k];
      if (inStr) { if (esc) esc = false; else if (c === "\\") esc = true; else if (c === '"') inStr = false; continue; }
      if (c === '"') inStr = true;
      else if (c === "{") depth++;
      else if (c === "}" && --depth === 0) {
        try { return JSON.parse(html.slice(start, k + 1)).posting || null; } catch { return null; }
      }
    }
    return null;
  }

  const US_RE = /\b(?:US|USA|U\.S\.|United States)\b/;
  function fromApiJob(j) {
    const locs = [j.location, ...(j.secondaryLocations || []).map((l) => l.location)].filter(Boolean);
    const country = j.address?.postalAddress?.addressCountry || "";
    return {
      title: j.title || "",
      description: j.descriptionPlain || j.descriptionHtml || "",
      locations: locs,
      workplaceType: j.workplaceType || (j.isRemote ? "Remote" : ""),
      remoteUS: US_RE.test(country) || locs.some((l) => US_RE.test(l)),
      comp: j.compensation?.scrapeableCompensationSalarySummary || j.compensation?.compensationTierSummary || "",
      limit: "",
      source: "posting API (same text as the pipeline)",
    };
  }
  function fromAppData(p) {
    const locs = [p.locationName, ...(p.secondaryLocationNames || [])].filter(Boolean);
    const country = p.locationAddress?.addressCountry || p.locationAddress?.postalAddress?.addressCountry || "";
    return {
      title: p.title || "",
      description: p.descriptionHtml || "",
      locations: locs,
      workplaceType: p.workplaceType || "",
      remoteUS: US_RE.test(country) || locs.some((l) => US_RE.test(l)),
      comp: p.scrapeableCompensationSalarySummary || p.compensationTierSummary || "",
      limit: Stage1.cleanDescription(p.applicationLimitCalloutHtml || "").trim(),
      source: "page HTML (not on the public API)",
    };
  }

  async function loadPosting(r) {
    const [jobs, page] = await Promise.all([boardJobs(r.slug), appDataPosting(r.slug, r.id).catch(() => null)]);
    const j = jobs && jobs.find((x) => x.id === r.id);
    if (j) {
      const out = fromApiJob(j);
      if (page) { out.limit = fromAppData(page).limit; out.comp = out.comp || fromAppData(page).comp; }
      return out;
    }
    return page ? fromAppData(page) : null;
  }

  // ---------------------------------------------------------- info (unscored)
  const WORDNUM = { one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10 };
  function maxYoeAsk(text) {
    const norm = text.replace(/\b(one|two|three|four|five|six|seven|eight|nine|ten)\b/gi, (w) => WORDNUM[w.toLowerCase()]);
    const re = /(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:\+\s*)?years?(?:\s+of)?(?:\s+\w+){0,4}\s+experience/gi;
    let m, max = 0;
    while ((m = re.exec(norm))) { const n = parseInt(m[1], 10); if (n > 0 && n <= 15 && n > max) max = n; }
    return max;
  }

  // ------------------------------------------------------------------- UI
  const C = { pass: "#1a7f37", fail: "#cf222e", warn: "#9a6700", muted: "#57606a", border: "#d0d7de" };
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const btn = (id, label) => `<button id="${id}" style="font:inherit;font-size:12px;padding:3px 8px;border:1px solid ${C.border};border-radius:6px;background:#f6f8fa;color:#1f2328;cursor:pointer">${label}</button>`;

  // Ashby's stylesheet sets line-height: 0 on divs, which stacks every line of
  // the panel on top of the previous one. Reset inside our own elements.
  function ensureStyle() {
    if (document.getElementById("as1-style")) return;
    const s = document.createElement("style");
    s.id = "as1-style";
    s.textContent = `
      #as1-panel, #as1-panel *, #as1-board, #as1-board * { line-height: 1.4; box-sizing: border-box; letter-spacing: normal; text-align: left; }
      #as1-panel td:last-child { text-align: right; }
      #as1-panel b { font-weight: 600; }
      .as1-badge { line-height: 1.5 !important; }`;
    document.head.appendChild(s);
  }

  function panelShell() {
    ensureStyle();
    let el = document.getElementById("as1-panel");
    if (el) return el;
    el = document.createElement("div");
    el.id = "as1-panel";
    Object.assign(el.style, {
      position: "fixed", top: "12px", right: "12px", width: "340px", zIndex: 2147483647,
      background: "#fff", color: "#1f2328", border: `1px solid ${C.border}`, borderRadius: "10px",
      boxShadow: "0 8px 24px rgba(140,149,159,.3)", font: "13px/1.4 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif",
    });
    document.body.appendChild(el);
    return el;
  }

  function renderPosting(r, job, res) {
    const el = panelShell();
    const collapsed = gmGet("collapsed", false);
    const verdictColor = res.reachesStage2 ? C.pass : res.pass ? C.warn : C.fail;
    const verdict = res.reachesStage2 ? "Reaches Stage 2" : res.pass ? "Gate pass, filtered out" : "Gated out";
    const P = Stage1.CATEGORY_POINTS;
    const rows = [
      [`Base`, `+${Stage1.BASE_SCORE}`, C.muted],
      ...Object.keys(P).map((c) => res.hits[c] != null
        ? [`${c} <span style="color:${C.muted}">(${esc(res.hits[c])})</span>`, `+${P[c]}`, C.pass]
        : [`${c}`, `+0`, C.muted]),
      ...(res.mismatch ? [[`Stack mismatch: ${esc(res.mismatch.label)} <span style="color:${C.muted}">(“${esc(res.mismatch.hit)}”)</span>`, "−15", C.fail]] : []),
      ...(res.seniority === "over" ? [["Over-leveled title", "−25", C.fail]] : []),
      ...(res.domainHit ? [[`Domain bonus <span style="color:${C.muted}">(${esc(res.domainHit)})</span>`, "+5", C.pass]] : []),
    ];
    const yoe = maxYoeAsk(Stage1.cleanDescription(job.description));
    const info = [
      res.seniority !== "over" && res.seniority !== "mid" ? `${res.seniority} title (no penalty in Stage 1)` : "",
      yoe ? `Asks up to ${yoe}+ years (not scored; see YOE softness)` : "",
      job.comp ? `Pay: ${job.comp}` : "",
      job.limit ? `Application limit: ${job.limit}` : "",
    ].filter(Boolean);

    el.innerHTML = `
      <div id="as1-head" style="display:flex;align-items:center;gap:8px;cursor:pointer;padding:8px 10px;border-bottom:1px solid ${C.border}">
        <div style="font-size:22px;font-weight:700;color:${verdictColor}">${res.score}</div>
        <div style="flex:1;line-height:1.25">
          <div style="font-weight:600;color:${verdictColor}">${verdict}</div>
          <div style="font-size:11px;color:${C.muted}">Stage 1 · ${esc(res.reason)}</div>
        </div>
        <div id="as1-caret" style="font-size:14px;color:${C.muted}">${collapsed ? "▸" : "▾"}</div>
      </div>
      <div id="as1-body" style="padding:8px 10px;display:${collapsed ? "none" : "block"};max-height:75vh;overflow:auto">
        <div style="margin-bottom:6px"><b>Pipeline filters</b>
          ${res.filters.map((f) => `<div style="color:${f.ok ? C.pass : C.fail}">${f.ok ? "✓" : "✗"} ${esc(f.why)}</div>`).join("")}
        </div>
        <div style="margin-bottom:6px"><b>Score</b>
          <table style="width:100%;border-collapse:collapse;font-size:12px">
            ${rows.map(([k, v, col]) => `<tr><td style="padding:1px 0">${k}</td><td style="text-align:right;color:${col};font-variant-numeric:tabular-nums">${v}</td></tr>`).join("")}
            <tr><td style="border-top:1px solid ${C.border};padding-top:2px"><b>Total</b> (gate ≥ ${Stage1.STAGE1_PASS_THRESHOLD})</td><td style="border-top:1px solid ${C.border};text-align:right"><b>${res.score}</b></td></tr>
          </table>
        </div>
        ${info.length ? `<div style="margin-bottom:6px">${info.map((t) => `<div style="color:${C.muted}">• ${esc(t)}</div>`).join("")}</div>` : ""}
        <div style="display:flex;gap:6px;flex-wrap:wrap">${btn("as1-copy", "Copy summary")}</div>
        <div style="margin-top:6px;font-size:10px;color:#8c959f">Scored from ${esc(job.source)} · ${res.descriptionChars} chars. Rule-based Stage 1 port, not the Claude Stage 2 scorer.</div>
      </div>`;

    el.querySelector("#as1-head").onclick = () => {
      const body = el.querySelector("#as1-body");
      const hide = body.style.display !== "none";
      body.style.display = hide ? "none" : "block";
      el.querySelector("#as1-caret").textContent = hide ? "▸" : "▾";
      gmSet("collapsed", hide);
    };
    el.querySelector("#as1-copy").onclick = () => {
      const text = [
        `${r.slug} | ${job.title} | ${job.locations.join("; ")}`,
        location.href.split("?")[0].replace(/\/application$/, ""),
        `Stage 1: ${res.score} (${res.reason}); ${verdict}`,
        `Filters: ${res.filters.map((f) => `${f.ok ? "ok" : "FAIL"} ${f.why}`).join("; ")}`,
        res.notes,
        job.comp ? `Pay: ${job.comp}` : "",
      ].filter(Boolean).join("\n");
      if (typeof GM_setClipboard === "function") GM_setClipboard(text); else navigator.clipboard?.writeText(text);
      flash(el.querySelector("#as1-copy"), "Copied");
    };
  }

  function renderError(msg) {
    const el = panelShell();
    el.innerHTML = `<div style="padding:8px 10px;color:${C.muted}">Ashby Stage 1: ${esc(msg)}</div>`;
  }

  function flash(b, text) { const old = b.textContent; b.textContent = text; setTimeout(() => { b.textContent = old; }, 1200); }

  // --------------------------------------------------------- board badges
  async function decorateBoard(r) {
    const jobs = await boardJobs(r.slug);
    if (!jobs) { boardControl("Posting API is off for this board. Open a posting to score it."); return; }
    const byId = new Map(jobs.map((j) => [j.id, j]));
    const results = new Map();
    const onlyPass = gmGet("boardOnlyPass", false);
    for (const a of document.querySelectorAll(`a[href*="/${CSS.escape(r.slug)}/"], a[href*="/${encodeURIComponent(r.slug)}/"]`)) {
      if (a.dataset.as1) continue;
      const id = (a.getAttribute("href").split("/").filter(Boolean)[1] || "").split("?")[0];
      const j = byId.get(id);
      if (!j) continue;
      if (!results.has(id)) {
        const job = fromApiJob(j);
        results.set(id, Stage1.evaluate(job));
      }
      const res = results.get(id);
      a.dataset.as1 = res.reachesStage2 ? "pass" : "fail";
      const titleOk = res.filters[0].ok;
      const badge = document.createElement("span");
      badge.className = "as1-badge";
      const col = !titleOk ? "#8c959f" : res.reachesStage2 ? C.pass : res.pass ? C.warn : C.fail;
      badge.textContent = titleOk ? `S1 ${res.score}${res.reachesStage2 ? " ✓" : ""}` : "S1 –";
      badge.title = `${res.reason}\n${res.filters.map((f) => `${f.ok ? "✓" : "✗"} ${f.why}`).join("\n")}\n${res.notes}`;
      Object.assign(badge.style, {
        display: "inline-block", marginLeft: "8px", padding: "1px 7px", borderRadius: "9px",
        border: `1px solid ${col}`, color: col, font: "600 11px/1.5 -apple-system,Segoe UI,sans-serif", verticalAlign: "middle",
      });
      (a.querySelector("h3") || a.firstElementChild || a).appendChild(badge);
      if (onlyPass && !res.reachesStage2) a.style.display = "none";
    }
    boardControl();
  }

  function boardControl(message) {
    ensureStyle();
    if (document.getElementById("as1-board")) return;
    const el = document.createElement("div");
    el.id = "as1-board";
    Object.assign(el.style, {
      position: "fixed", bottom: "12px", right: "12px", zIndex: 2147483647, background: "#fff", color: "#1f2328",
      border: `1px solid ${C.border}`, borderRadius: "8px", padding: "6px 10px", boxShadow: "0 4px 12px rgba(140,149,159,.3)",
      font: "12px/1.4 -apple-system,Segoe UI,sans-serif",
    });
    const on = gmGet("boardOnlyPass", false);
    el.innerHTML = message
      ? `<span style="color:${C.muted}">Stage 1: ${esc(message)}</span>`
      : `<label style="cursor:pointer"><input type="checkbox" id="as1-onlypass" ${on ? "checked" : ""}> Only Stage-1 passes</label>`;
    document.body.appendChild(el);
    if (message) return;
    el.querySelector("#as1-onlypass").onchange = (e) => {
      gmSet("boardOnlyPass", e.target.checked);
      document.querySelectorAll("a[data-as1]").forEach((a) => { a.style.display = e.target.checked && a.dataset.as1 !== "pass" ? "none" : ""; });
    };
  }

  // ------------------------------------------------------------------- run
  let lastUrl = "";
  let busy = false;
  let boardTries = 0;
  async function tick() {
    const r = route();
    if (location.href !== lastUrl) {
      const prev = lastUrl;
      lastUrl = location.href;
      boardTries = 0;
      // Overview <-> Application tabs are the same posting: keep the panel.
      const samePosting = prev && r && r.id && prev.includes(r.id) && document.getElementById("as1-panel");
      if (!samePosting) document.getElementById("as1-panel")?.remove();
      if (r?.kind !== "board") document.getElementById("as1-board")?.remove();
      if (r && r.kind !== "board" && !samePosting) await showPosting(r);
      return;
    }
    if (r?.kind === "board" && boardTries < 40 && !busy) {
      boardTries++;
      busy = true;
      try { await decorateBoard(r); } finally { busy = false; }
    }
  }

  async function showPosting(r) {
    try {
      const job = await loadPosting(r);
      if (route()?.id !== r.id) return;
      if (!job) { renderError("couldn't load this posting"); return; }
      renderPosting(r, job, Stage1.evaluate(job));
    } catch (e) { renderError(e.message); }
  }

  setInterval(tick, 500);
  tick();
})();
