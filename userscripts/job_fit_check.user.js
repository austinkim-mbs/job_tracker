// ==UserScript==
// @name         Job Fit Check
// @namespace    job_tracker
// @version      1.2.0
// @description  Requirements-first fit check on Greenhouse job pages and on Amazon, Google, Meta, Apple, Microsoft and Netflix career sites: knockouts (level, YOE, required languages, LLM, location, citizenship), stack match, preferred quals met, level hint, application limits. A rough in-browser version of interview_funnel/prompts/prep/fit_scorer_prompt.md -- not the Claude scorer. On Greenhouse only, it also autofills the application form from a profile kept in Tampermonkey storage (never in this file); it never submits.
// @match        https://job-boards.greenhouse.io/*
// @match        https://job-boards.eu.greenhouse.io/*
// @match        https://boards.greenhouse.io/*
// @match        https://boards.eu.greenhouse.io/*
// @match        https://www.amazon.jobs/*
// @match        https://amazon.jobs/*
// @match        https://www.google.com/about/careers/applications/*
// @match        https://www.metacareers.com/*
// @match        https://jobs.apple.com/*
// @match        https://apply.careers.microsoft.com/*
// @match        https://jobs.careers.microsoft.com/*
// @match        https://explore.jobs.netflix.net/*
// @grant        GM_setClipboard
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @grant        unsafeWindow
// @sandbox      JavaScript
// @run-at       document-idle
// ==/UserScript==

(function () {
  "use strict";

  // ---------------------------------------------------------------- settings
  const gmGet = typeof GM_getValue === "function" ? GM_getValue : (_k, d) => d;
  const gmSet = typeof GM_setValue === "function" ? GM_setValue : () => {};

  const CONFIG = {
    yoe: 4.75, // professional, non-internship years
    // "citizen" | "lpr" | "visa" | "unknown" -- set from the Tampermonkey menu
    workAuth: gmGet("workAuth", "unknown"),
    hasLLMProduction: gmGet("hasLLMProduction", false), // production LLM/agent work on the resume
    hasClearance: false,
    homeMetro: /San Francisco|\bSF\b|Bay Area|Oakland|Berkeley|Emeryville|San Jose|Palo Alto|Menlo Park|Mountain View|Sunnyvale|Santa Clara|Redwood City|San Mateo|South San Francisco|Brisbane|Foster City|Burlingame|Cupertino|Fremont|Hayward|Pleasanton|San Bruno|Millbrae|Los Altos|Milpitas|San Carlos|Belmont|Alameda|Walnut Creek|Berkeley/i,
  };

  if (typeof GM_registerMenuCommand === "function") {
    GM_registerMenuCommand("Set work authorization", () => {
      const v = prompt("Work authorization: citizen, lpr, visa or unknown", CONFIG.workAuth);
      if (v && /^(citizen|lpr|visa|unknown)$/i.test(v.trim())) { gmSet("workAuth", v.trim().toLowerCase()); location.reload(); }
    });
    GM_registerMenuCommand(`Toggle "has production LLM work" (now ${CONFIG.hasLLMProduction})`, () => {
      gmSet("hasLLMProduction", !CONFIG.hasLLMProduction); location.reload();
    });
  }

  // ------------------------------------------------------------- tech terms
  // have: direct (on the resume), transferable (Step 4 rule), none.
  // ko: a primary language/specialty whose absence is a knockout when required (Step 3.4).
  const TECH = [
    ["TypeScript", /\bTypeScript\b/i, "direct"],
    ["JavaScript", /\bJavaScript\b|\bJS\b|\bES6\b/, "direct"],
    ["Python", /\bPython\b/i, "direct"],
    ["SQL", /\bSQL\b/i, "direct"],
    ["Java", /\bJava\b(?!\s*Script)/, "direct"],
    ["React", /\bReact(?:\.js|JS)?\b(?!\s*Native)/i, "direct"],
    ["Redux", /\bRedux\b/i, "direct"],
    ["D3", /\bD3(?:\.js)?\b/, "direct"],
    ["HTML/CSS", /\bHTML5?\b|\bCSS3?\b/i, "direct"],
    ["Jest/RTL", /\bJest\b|React Testing Library/i, "direct"],
    ["Node.js", /\bNode(?:\.js|JS)?\b/i, "direct"],
    ["Django", /\bDjango\b/i, "direct"],
    ["REST APIs", /\bREST(?:ful)?\b/i, "direct"],
    ["GraphQL", /\bGraphQL\b/i, "direct"],
    ["AWS", /\bAWS\b|Amazon Web Services/i, "direct"],
    ["Terraform", /\bTerraform\b/i, "direct"],
    ["Docker", /\bDocker\b/i, "direct"],
    ["CI/CD", /\bCI\s*\/\s*CD\b|GitHub Actions/i, "direct"],
    ["MySQL", /\bMySQL\b/i, "direct"],
    ["Prefect/Celery", /\bPrefect\b|\bCelery\b/i, "direct"],
    ["Pandas/NumPy", /\bPandas\b|\bNumPy\b/i, "direct"],
    ["Dart", /\bDart\b/, "direct"],
    ["Next.js", /\bNext(?:\.js|JS)\b/i, "transferable"],
    ["Vue", /\bVue(?:\.js)?\b/i, "transferable"],
    ["Angular", /\bAngular\b/i, "transferable"],
    ["Svelte", /\bSvelte\b/i, "transferable"],
    ["Express/NestJS", /\bExpress(?:\.js)?\b|\bNestJS\b/, "transferable"],
    ["FastAPI/Flask", /\bFastAPI\b|\bFlask\b/i, "transferable"],
    ["PostgreSQL", /\bPostgre(?:SQL|s)\b/i, "transferable"],
    ["Airflow/Temporal", /\bAirflow\b|\bTemporal\b/, "transferable"],
    ["GCP/Azure", /\bGCP\b|Google Cloud|\bAzure\b/i, "transferable"],
    ["Rails", /\bRails\b/, "transferable"],
    ["Tailwind", /\bTailwind\b/i, "transferable"],
    ["Kubernetes", /\bKubernetes\b|\bK8s\b/i, "none"],
    ["Kafka", /\bKafka\b/i, "none"],
    ["Spark", /\bSpark\b/, "none"],
    ["Snowflake/dbt", /\bSnowflake\b|\bdbt\b/, "none"],
    ["Redis", /\bRedis\b/i, "none"],
    ["Elasticsearch", /\bElastic(?:search)?\b|OpenSearch/, "none"],
    ["gRPC", /\bgRPC\b/i, "none"],
    ["Go", /\bGolang\b|\bGo\b(?![- ]?(?:to|live|-to-market|getter))/, "none", true],
    ["Ruby", /\bRuby\b/, "none", true],
    ["Kotlin", /\bKotlin\b/i, "none", true],
    ["Scala", /\bScala\b/, "none", true],
    ["C#/.NET", /C#|\.NET\b/, "none", true],
    ["C++", /C\+\+/, "none", true],
    ["Rust", /\bRust\b/, "none", true],
    ["PHP", /\bPHP\b/, "none", true],
    ["Elixir", /\bElixir\b/, "none", true],
    ["iOS/Swift", /\biOS\b|\bSwift(?:UI)?\b/, "none", true],
    ["Android", /\bAndroid\b/, "none", true],
    ["React Native", /React Native/i, "none", true],
    ["3D/WebGL", /\bWebGL\b|\bThree\.js\b|\bWebGPU\b|3D graphics/i, "none", true],
    ["Compilers", /\bcompilers?\b|query (?:language|engine)/i, "none", true],
    ["Kernel/networking", /\bkernel\b|\bTCP\/IP\b|network stack/i, "none", true],
  ].map(([name, re, have, ko]) => ({ name, re, have, ko: !!ko }));

  const DOMAIN_RE = /scien|research|\blab(?:s|oratory)?\b|biotech|life sciences?|biolog|genom|sequenc|clinical|\bLIMS\b|observability|monitoring|dashboards?|visuali[sz]|\bD3\b|internal tools?|workflow|data platform|data quality|enterprise|audit|compliance/gi;
  const LLM_RE = /\b(?:LLMs?|large language models?|RAG|retrieval[- ]augmented|AI agents?|agentic|generative AI|Gen ?AI|prompt engineering|fine[- ]tun\w*|embeddings?|vector (?:db|database|search|store)|machine learning|ML models?|evals?)\b/i;
  const AI_TOOLING_RE = /cursor|copilot|claude code|ai[- ]assisted (?:coding|development)|ai coding tools|ai-native workflow|using ai tools/i;
  const AI_DISCLOSURE_RE = /AI Usage Disclosure|uses? (?:artificial intelligence|AI)(?: tools)? to (?:support|assist|help|screen)|leverag\w+ (?:artificial intelligence|AI)[^.]{0,60}(?:recruit|hiring|screen)/i;

  const REQ_HEAD = /what you(?:'|’)?ll (?:need|bring)|what you bring|you (?:have|bring|might be)|requirements|qualifications|must[- ]haves?|minimum|basic|about you|who you are|what we(?:'|’)?re looking for|you(?:'|’)?re a (?:good|great) fit|skills|experience/i;
  const PREF_HEAD = /nice[- ]to[- ]haves?|bonus|preferred|pluses|even better|extra credit|it(?:'|’)?s a plus|would be great|stand out/i;
  const OTHER_HEAD = /what you(?:'|’)?ll do|responsibilit|the role|about (?:the|us|our)|benefits|what we offer|perks|compensation|pay|salary|our (?:team|mission)|why join|equal opportunity|position restriction|application limit/i;
  const HEDGE = /\b(?:ideally|a plus|is a plus|bonus|nice to have|preferred|preferably|not required|helpful|desirable|exposure to)\b/i;
  const ALTERNATIVES = /\bor\b|such as|e\.g\.|similar|equivalent|any of|one of|comparable|like /i;
  // A lead-in whose following bullets are alternatives ("ideally one of the below:").
  const OPTIONS_RE = /\b(?:one|any|either|at least one) of the (?:below|following)\b|\bone or more of the (?:below|following)\b|\bany combination of\b/i;

  const WORDNUM = { one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10 };

  // ------------------------------------------------------ big-tech sites
  // Page chrome that ends up in the description text (Google's icon names, buttons).
  const NOISE_RE = /^(?:corporate_fare|place|bar_chart|info_outline|x|apply|apply now|share|share .{0,140}|submit resume|back to search results|add to cart|upload resume|view all jobs)$/i;
  // EEO / pay / accommodation paragraphs that follow the preferred list without a heading.
  const BOILER_RE = /equal (?:opportunity|employment)|inclusive culture|base (?:pay|salary) range|pay range|individual pay is|compensation (?:range|package|structure|reflects)|bonus target|workplace accommodation|reasonable accommodation|Fair Chance|Los Angeles County|criminal histor|^#[\w+]+$/i;
  const BIG_REQ_HEAD = /what sets you apart|what you(?:'|’)?ll need|required qualifications|basic qualifications|minimum qualifications/i;
  // These sites' bullets often lack a final period, so only known headings count as headings.
  const BIG_HEAD = /^(?:(?:minimum|basic|required|preferred|additional) )?qualifications|^(?:key (?:job )?)?responsibilities|responsibilities:?$|^description$|^summary$|^overview$|^about (?:the (?:job|team|role)|us|meta|apple|netflix|microsoft|google|amazon)\b|^a day in the life|^what (?:you(?:'|’)?ll|will you) do\b|^what sets you apart|^bonus points|^other requirements|^pay (?:&|and) benefits|^benefits$|^what(?:'|’)s different about us|^who you are|^what you(?:'|’)?ll need/i;
  // Preferred lines that the resume covers without naming a tool.
  const PREF_MET_RE = /full[- ]?stack|web (?:applications?|apps?|development)|front[- ]?end|back[- ]?end|\bAPIs?\b|code reviews?|testing|unit tests|data visuali[sz]|dashboards?|internal tools?|\bUX\b|\bUI\b|user experience|software development life ?cycle|\bSDLC\b|software design|data structures|algorithms|bachelor|problem[- ]solving|root[- ]cause|communicat|collaborat|prioriti[sz]|learn(?:ing)? new|quickly learn|design and development|\bAI (?:tools?|coding|technology adoption|skill)|integrate AI tools/i;
  const PREF_UNMET_RE = /master(?:'|’)?s|\bPh\.?D\b|doctorate|technical leadership|tech(?:nical)? lead\b|leading (?:project )?teams|people manag|managing (?:a team|engineers)/i;
  // [level, minimum years these companies list for it]. Meta and Apple don't
  // print levels, so theirs are inferred from the YOE ask and are approximate.
  const LADDERS = {
    google: [["L3 (SWE II)", 1], ["L4 (SWE III)", 2], ["L5 (Senior SWE)", 5], ["L6 (Staff)", 8], ["L7 (Senior Staff)", 10]],
    amazon: [["SDE I (L4)", 0], ["SDE II (L5)", 3], ["SDE III / Senior (L6)", 5], ["Principal (L7)", 10]],
    meta: [["E3", 0], ["E4", 2], ["E5", 5], ["E6", 8], ["E7", 11]],
    microsoft: [["SWE (IC2)", 0], ["SWE II (IC3)", 2], ["Senior SWE (IC4)", 4], ["Principal (IC5)", 6]],
    netflix: [["L3", 0], ["L4", 3], ["L5 (Senior)", 5], ["L6", 8], ["L7", 11]],
    apple: [["ICT2", 0], ["ICT3", 3], ["ICT4", 5], ["ICT5", 8]],
  };
  const SITE_NAMES = { amazon: "Amazon", google: "Google", meta: "Meta", apple: "Apple", microsoft: "Microsoft", netflix: "Netflix" };

  // Posted level as an index into LADDERS[site], from the title or level text; null if unknown.
  function postedLevel(site, title, full) {
    const sr = /\b(?:senior|sr\.?)\b/i.test(title);
    const staff = /\b(?:staff|principal|distinguished)\b/i.test(title);
    if (site === "google") {
      if (/\bprincipal\b|senior staff/i.test(title)) return 4;
      if (staff) return 3;
      if (sr) return 2;
      if (/Engineer,? III\b/i.test(title)) return 1;
      if (/Engineer,? II\b/i.test(title)) return 0;
    } else if (site === "amazon") {
      if (/\bprincipal\b/i.test(title)) return 3;
      if (sr || /\b(?:SDE|Engineer)\s*III\b/i.test(title)) return 2;
      if (/\b(?:SDE|Engineer)\s*II\b/i.test(title)) return 1;
      if (/\b(?:SDE|Engineer)\s*I\b/i.test(title)) return 0;
    } else if (site === "microsoft") {
      const ic = full.match(/\bSoftware Engineering IC\s?([2-6])\b/i);
      if (ic) return Math.min(3, parseInt(ic[1], 10) - 2);
      if (staff) return 3;
      if (sr) return 2;
      if (/Engineer\s*II\b/i.test(title)) return 1;
    } else if (site === "netflix") {
      const l = title.match(/\(L([3-7])\)|\bEngineer\s+([3-7])\b/i);
      if (l) return parseInt(l[1] || l[2], 10) - 3;
      if (staff) return 3;
      if (sr) return 2;
    } else if (site === "meta") {
      const e = `${title} ${full}`.match(/\b(?:IC|E)([3-7])\b/);
      if (e) return parseInt(e[1], 10) - 3;
      if (staff) return 3;
    } else if (site === "apple") {
      const ict = full.match(/\bICT\s?([2-5])\b/);
      if (ict) return parseInt(ict[1], 10) - 2;
      if (staff) return 3;
      if (sr) return 2;
    }
    return null;
  }

  function levelHint(site, title, full, yoeAsk) {
    const ladder = LADDERS[site];
    if (!ladder) return null;
    let idx = postedLevel(site, title, full);
    let how = "from title";
    if (idx === null && yoeAsk) {
      idx = ladder.reduce((best, [, min], i) => (min <= yoeAsk ? i : best), 0);
      how = `from the ${yoeAsk}+ yr ask`;
    }
    const fit = ladder.reduce((best, [, min], i) => (min <= CONFIG.yoe ? i : best), 0);
    const stretch = ladder[fit + 1] && ladder[fit + 1][1] <= CONFIG.yoe + 1 ? fit + 1 : null;
    const chip = site === "google" ? (full.match(/\nbar_chart\n(Early|Mid|Advanced|Director)\b/) || [])[1] : null;
    return {
      posted: idx === null ? null : ladder[idx][0], how, fit: ladder[fit][0], stretch: stretch === null ? null : ladder[stretch][0], chip,
      above: idx === null ? 0 : idx - (stretch === null ? fit : stretch),
    };
  }

  // ------------------------------------------------------------ extraction
  const SITE = (() => {
    const h = location.hostname;
    if (/amazon\.jobs$/.test(h)) return "amazon";
    if (h === "www.google.com") return "google";
    if (/metacareers\.com$/.test(h)) return "meta";
    if (h === "jobs.apple.com") return "apple";
    if (/careers\.microsoft\.com$/.test(h)) return "microsoft";
    if (/jobs\.netflix\.net$/.test(h)) return "netflix";
    return "greenhouse";
  })();

  // Climb from el to the first ancestor whose text passes test.
  const climb = (el, test) => { while (el && el !== document.body && !test(el.innerText || "")) el = el.parentElement; return el && el !== document.body ? el : null; };
  const firstText = (sels) => sels.map((s) => document.querySelector(s)).find((e) => e && (e.innerText || "").trim());
  const headingEl = (re) => [...document.querySelectorAll("h1, h2, h3, h4, strong, b, p")].find((e) => re.test((e.innerText || "").trim()));

  function grabBigTech() {
    const p = location.pathname;
    let titleEl, locText = "", descEl;
    if (SITE === "amazon") {
      if (!/\/jobs\/\d+/.test(p)) return null;
      titleEl = firstText(["h1.title", "#job-detail h1", "h1"]);
      locText = firstText([".association.location-icon", ".location-icon", "#job-detail .location"])?.innerText || "";
      descEl = firstText(["#job-detail-body .content", "#job-detail-body", "#job-detail"]);
    } else if (SITE === "google") {
      if (!/\/jobs\/results\/\d+/.test(p)) return null;
      const h = headingEl(/^Minimum qualifications/i);
      descEl = h && climb(h, (t) => /About the job/i.test(t) && /Responsibilities/i.test(t));
      titleEl = descEl && (descEl.querySelector("h2") || descEl.querySelector("h1"));
      const ls = (descEl?.innerText || "").split("\n").map((s) => s.trim());
      const pi = ls.indexOf("place");
      locText = pi >= 0 ? ls[pi + 1] || "" : "";
    } else if (SITE === "meta") {
      if (!/\/(?:jobs|job_details)\/\d+/.test(p)) return null;
      const h = headingEl(/^Minimum Qualifications$/i);
      descEl = h && climb(h, (t) => /Responsibilities/i.test(t) && /Preferred Qualifications/i.test(t));
      titleEl = document.querySelector("h1");
      const ls = (descEl?.innerText || "").split("\n").map((s) => s.trim());
      const tt = (titleEl?.innerText || "").trim();
      locText = ls.find((l) => l !== tt && /^(?:[A-Z][\w .'-]+, [A-Z]{2}\b|Remote\b)/.test(l)) || "";
    } else if (SITE === "apple") {
      if (!/\/details\//.test(p)) return null;
      titleEl = firstText(["#jobdetails-postingtitle", "h1"]);
      locText = firstText(["#jobdetails-joblocation"])?.innerText || "";
      descEl = firstText(["#jobdetails-wrapper", "main"]);
    } else if (SITE === "microsoft") {
      titleEl = firstText(["h2[class*='position-title']", "h1[class*='position-title']", ".position-title"]);
      locText = firstText(["[class*='position-location']"])?.innerText || "";
      const h = headingEl(/^(?:Required Qualifications|Qualifications)$/i);
      descEl = h && climb(h, (t) => /Overview|Responsibilities/i.test(t) && /Qualifications/i.test(t) && t.length > 1500);
    } else if (SITE === "netflix") {
      titleEl = firstText(["h1.position-title", ".position-title"]);
      locText = firstText(["p.position-location", ".position-location"])?.innerText || "";
      descEl = firstText([".position-job-description"]);
    }
    if (!titleEl || !descEl || (descEl.innerText || "").length < 200) return null;
    return { site: SITE, title: titleEl.innerText.trim(), location: locText.trim(), company: SITE_NAMES[SITE], descEl, text: descEl.innerText };
  }

  function grab() {
    if (SITE !== "greenhouse") return grabBigTech();
    const q = (sels) => sels.map((s) => document.querySelector(s)).find((e) => e && e.innerText.trim());
    const titleEl = q(["h1.section-header", ".job__title h1", "h1.app-title", ".app-title", "h1"]);
    const locEl = q([".job__location", ".location", ".job__header .location"]);
    const descEl = q([".job__description", "#content", ".job-post .body", "#app_body"]);
    if (!titleEl || !descEl || descEl.innerText.length < 200) return null;
    const m = location.pathname.match(/^\/([^/]+)\/jobs\/(\d+)/);
    const companyEl = q([".company-name", ".job__company"]);
    return {
      title: titleEl.innerText.trim(),
      location: locEl ? locEl.innerText.trim() : "",
      company: companyEl ? companyEl.innerText.replace(/^at\s+/i, "").trim() : (m ? m[1] : new URLSearchParams(location.search).get("for") || ""),
      descEl,
      text: descEl.innerText,
    };
  }

  // -------------------------------------------------------------- analysis
  function analyze(job) {
    // Big-tech career sites get their own rules; Greenhouse scoring is unchanged.
    const big = !!job.site && job.site !== "greenhouse";
    let lines = job.text.split(/\n+/).map((s) => s.trim()).filter(Boolean);
    if (big) lines = lines.filter((l) => !NOISE_RE.test(l));
    let section = "other";
    let sawReq = false;
    let inOptions = false; // inside an "one of the below" list: any one bullet satisfies it
    const tagged = [];
    for (const line of lines) {
      if (big && BOILER_RE.test(line)) { section = "other"; inOptions = false; tagged.push({ line, section }); continue; }
      if (big && line.length < 80 && BIG_REQ_HEAD.test(line) && !PREF_HEAD.test(line)) { section = "required"; sawReq = true; inOptions = false; continue; }
      if (OPTIONS_RE.test(line) && section !== "other") {
        inOptions = true;
        tagged.push({ line, section: "preferred" });
        continue;
      }
      const isHeader = big ? line.length < 80 && BIG_HEAD.test(line) : line.length < 80 && !/[.;]$/.test(line) && !/^[-•*]/.test(line);
      if (isHeader && PREF_HEAD.test(line)) { section = "preferred"; inOptions = false; continue; }
      if (isHeader && OTHER_HEAD.test(line) && !REQ_HEAD.test(line.replace(/experience/i, ""))) { section = "other"; inOptions = false; continue; }
      if (isHeader && REQ_HEAD.test(line) && !/^\d/.test(line)) { section = "required"; sawReq = true; inOptions = false; continue; }
      let s = inOptions ? "options" : section;
      if (s === "required" && HEDGE.test(line)) s = "preferred";
      tagged.push({ line, section: s });
    }
    // No requirements heading: treat lines that read like requirements as required.
    if (!sawReq) {
      for (const t of tagged) {
        if (t.section === "other" && /years|experience|proficien|familiar|strong|knowledge of|expert/i.test(t.line) && !OTHER_HEAD.test(t.line)) {
          t.section = HEDGE.test(t.line) ? "preferred" : "required";
        }
      }
    }
    const reqLines = tagged.filter((t) => t.section === "required");
    const prefLines = tagged.filter((t) => t.section === "preferred");
    const optLines = tagged.filter((t) => t.section === "options");
    const full = job.text;

    const caps = []; // {cap, why}
    const deducts = []; // {pts, why}
    const notes = []; // {level: info|warn|bad, text}
    const lineFlags = new Map(); // line -> "bad" | "warn" | "ok"
    const flag = (line, lvl) => {
      const order = { ok: 0, warn: 1, bad: 2 };
      if (!lineFlags.has(line) || order[lvl] > order[lineFlags.get(line)]) lineFlags.set(line, lvl);
    };

    // Step 1: role type
    const t = job.title;
    if (/\b(?:ASIC|FPGA|PCB|mechanical|electrical|firmware|RF|analog|DFT|verification|manufacturing|hardware)\b/i.test(t)) caps.push({ cap: 25, why: "Hardware role" });
    if (/\b(?:sales|solutions? engineer|field engineer|support engineer|customer engineer|recruit\w*|account (?:exec|manager)|sales engineer)\b/i.test(t)) caps.push({ cap: 25, why: "Not a software-building role" });

    // Step 3.2: years of experience (largest minimum ask among required lines)
    let yoeAsk = 0;
    let yoeLine = "";
    for (const { line } of reqLines) {
      const norm = line.replace(/\b(one|two|three|four|five|six|seven|eight|nine|ten)\b/gi, (w) => WORDNUM[w.toLowerCase()]);
      const re = /(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:\+\s*)?years?/gi;
      let mm;
      while ((mm = re.exec(norm))) {
        const n = parseInt(mm[1], 10);
        if (n > 0 && n <= 15 && n > yoeAsk) { yoeAsk = n; yoeLine = line; }
      }
    }
    const gap = yoeAsk - CONFIG.yoe;
    if (yoeAsk) {
      if (gap > 2) { caps.push({ cap: 40, why: `Asks ${yoeAsk}+ years (you have ${CONFIG.yoe})` }); flag(yoeLine, "bad"); }
      else if (gap >= 1) { caps.push({ cap: 60, why: `Asks ${yoeAsk}+ years (you have ${CONFIG.yoe})` }); flag(yoeLine, "warn"); }
      else if (gap > 0) { deducts.push({ pts: 5, why: `Asks ${yoeAsk}+ years, just over yours` }); flag(yoeLine, "warn"); }
      else flag(yoeLine, "ok");
    }

    // Step 3.1: title level + hidden seniority
    const hidden = reqLines.find(({ line }) => /mentor(?:ing)? (?:other |junior )?engineers|technical (?:direction|vision|leadership) (?:for|across)|org-wide|as a senior engineer/i.test(line));
    if (/\b(?:staff|principal|distinguished|architect)\b/i.test(t) || /\blead\b/i.test(t)) caps.push({ cap: 30, why: "Staff / Principal / Lead title" });
    else if (/\b(?:senior|sr\.?)\b/i.test(t) || hidden) {
      const domainHits = (full.match(DOMAIN_RE) || []).length;
      // Big tech levels by years: a Senior title asking for at most a year more than you is a real shot.
      const bigSoft = big && yoeAsk && yoeAsk <= CONFIG.yoe + 1;
      const cap = bigSoft ? 70 : yoeAsk && yoeAsk <= CONFIG.yoe && domainHits >= 4 ? 65 : 55;
      caps.push({ cap, why: hidden && !/senior|sr\.?/i.test(t) ? "Senior expectations in the requirements" : `Senior title${bigSoft ? ` (asks ${yoeAsk}+ yrs, within a year of yours: cap raised)` : cap === 65 ? " (YOE and domain fit, cap raised)" : ""}` });
      if (hidden) flag(hidden.line, "warn");
    }

    // Tech terms
    const tech = new Map(); // name -> {term, req, pref, any, metAlt}
    for (const { line, section } of tagged) {
      for (const term of TECH) {
        if (!term.re.test(line)) continue;
        const e = tech.get(term.name) || { term, req: false, pref: false, opt: false, metAlt: false, lines: [] };
        if (section === "required") e.req = true; else if (section === "preferred") e.pref = true; else if (section === "options") e.opt = true;
        e.lines.push({ line, section });
        if (term.have === "none" && ALTERNATIVES.test(line) && TECH.some((o) => o.have !== "none" && o !== term && o.re.test(line))) e.metAlt = true;
        tech.set(term.name, e);
      }
    }
    const items = [...tech.values()];
    const status = (e) => (e.term.have === "direct" ? "matched" : e.term.have === "transferable" ? "transferable" : e.metAlt ? "matched" : "missing");

    // Step 3.4: required specialty languages
    for (const e of items) {
      if (!e.term.ko || e.metAlt) continue;
      if (e.req) {
        const central = new RegExp(e.term.re.source, e.term.re.flags.replace("g", "")).test(t) || e.lines.length >= 3;
        if (central) caps.push({ cap: 45, why: `${e.term.name} required and central` });
        else deducts.push({ pts: 10, why: `${e.term.name} required` });
        e.lines.filter((l) => l.section === "required").forEach((l) => flag(l.line, central ? "bad" : "warn"));
      } else if (e.pref && !big) { // big tech: counted in the preferred-quals tally instead
        deducts.push({ pts: 3, why: `${e.term.name} preferred` });
        e.lines.forEach((l) => flag(l.line, "warn"));
      }
    }
    for (const e of items) if (e.req && status(e) !== "missing") e.lines.filter((l) => l.section === "required").forEach((l) => flag(l.line, "ok"));

    // "One of the below" lists: satisfied if any single option is met.
    if (optLines.length) {
      const metOpt = optLines.filter(({ line }) =>
        TECH.some((term) => term.have !== "none" && term.re.test(line)) || (CONFIG.hasLLMProduction && LLM_RE.test(line)));
      if (metOpt.length) metOpt.forEach(({ line }) => flag(line, "ok"));
      else {
        deducts.push({ pts: 10, why: "None of the listed experience options matched" });
        optLines.forEach(({ line }) => flag(line, "warn"));
      }
    }

    // Step 3.3: required LLM / AI production work
    const llmReq = reqLines.find(({ line }) => LLM_RE.test(line) && !AI_TOOLING_RE.test(line) && !AI_DISCLOSURE_RE.test(line));
    const llmPref = prefLines.find(({ line }) => LLM_RE.test(line) && !AI_TOOLING_RE.test(line) && !AI_DISCLOSURE_RE.test(line));
    if (!CONFIG.hasLLMProduction) {
      if (llmReq) { caps.push({ cap: 45, why: "Requires production LLM / AI work" }); flag(llmReq.line, "bad"); }
      else if (llmPref && !big) { deducts.push({ pts: 3, why: "LLM / AI work preferred" }); flag(llmPref.line, "warn"); }
    }

    // Big tech: preferred quals separate candidates who all clear the minimums, so tally them.
    let pref = null;
    if (big) {
      const yearsIn = (line) => {
        const n = line.replace(/\b(one|two|three|four|five|six|seven|eight|nine|ten)\b/gi, (w) => WORDNUM[w.toLowerCase()]);
        const m = n.match(/(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?years?/i);
        return m ? parseInt(m[1], 10) : 0;
      };
      const judge = (line) => {
        if (PREF_UNMET_RE.test(line)) return "unmet";
        const y = yearsIn(line);
        if (y > CONFIG.yoe) return "unmet";
        if (LLM_RE.test(line) && !AI_TOOLING_RE.test(line) && !CONFIG.hasLLMProduction) return "unmet";
        if (AI_TOOLING_RE.test(line)) return "met";
        const terms = TECH.filter((term) => term.re.test(line));
        if (terms.length) return terms.some((term) => term.have !== "none") ? "met" : "unmet";
        if (PREF_MET_RE.test(line) || y) return "met";
        return "unclear";
      };
      const list = [...new Set(prefLines.map(({ line }) => line))]
        .filter((line) => line.length >= 15 && line.length < 400 && !/:$/.test(line)).map((line) => ({ line, s: judge(line) }));
      const met = list.filter((x) => x.s === "met").length;
      const unmet = list.filter((x) => x.s === "unmet").length;
      list.forEach((x) => { if (x.s !== "unclear") flag(x.line, x.s === "met" ? "ok" : "warn"); });
      pref = { total: list.length, met, unmet, unclear: list.length - met - unmet };
      if (list.length) notes.push({ level: unmet > met ? "warn" : "info", text: `Preferred quals: ${met} of ${list.length} met, ${unmet} not met${pref.unclear ? `, ${pref.unclear} unclear` : ""}` });
      const pts = list.length >= 2 ? Math.round((12 * unmet) / list.length) : 0;
      if (pts) deducts.push({ pts, why: `Preferred quals not met (${unmet} of ${list.length})` });
    }

    // Step 3.5: location and eligibility
    const where = `${job.location} ${full.slice(0, 4000)}`;
    const inMetro = CONFIG.homeMetro.test(job.location) || CONFIG.homeMetro.test(full.match(/based in [^.]{0,120}/i)?.[0] || "");
    const remote = /\bremote\b/i.test(job.location) || /\b(?:fully remote|remote[- ](?:first|friendly)|remote (?:in|within) the (?:US|United States))\b/i.test(full);
    const daysM = full.match(/(\d)\s*(?:days?|x)\s*(?:a|per|\/)\s*week/i);
    const days = daysM ? parseInt(daysM[1], 10) : /\b(?:fully on[- ]?site|in[- ]office five|five days)\b/i.test(full) ? 5 : 0;
    if (inMetro) notes.push({ level: "info", text: `Bay Area${days ? `, ${days} days/week in office` : ""}` });
    else if (remote) notes.push({ level: "info", text: "Remote" });
    else if (job.location) {
      if (days >= 5 || /\bon[- ]?site\b/i.test(where)) caps.push({ cap: 45, why: `Onsite outside the Bay Area (${job.location})` });
      else deducts.push({ pts: 5, why: `Hybrid outside the Bay Area (${job.location})` });
    }
    const clearance = full.match(/(?:active|current|ability to obtain)?\s*(?:security clearance|TS\/SCI|top secret|secret clearance|public trust)/i);
    if (clearance && !CONFIG.hasClearance) caps.push({ cap: 20, why: "Security clearance" });
    // A real restriction ("restricted to US citizens", "must be a US person", ITAR), not the
    // I-9 boilerplate ("employment is contingent on verification of US citizenship or ...").
    const citizen = (full.match(/[^.\n]*(?:U\.?S\.? citizens?(?:hip)?|lawful permanent residents?|green card|U\.?S\.? persons?|\bITAR\b|export control)[^.\n]*/gi) || [])
      .map((s) => s.trim())
      .filter((s) => /restricted|must be|must have|required|requires|only|limited to|ITAR/i.test(s) && /citizen|permanent resident|green card|U\.?S\.? person|ITAR/i.test(s))
      .filter((s) => !/verif(?:y|ication)|I-9|contingent|acknowledge|agree to participate|sanctions compliance/i.test(s))
      .map((s) => [s])[0];
    if (citizen) {
      const lprOk = /permanent resident|green card|U\.?S\.? person/i.test(citizen[0]);
      if (CONFIG.workAuth === "citizen" || (CONFIG.workAuth === "lpr" && lprOk)) notes.push({ level: "info", text: "Citizenship / residency restriction (you meet it)" });
      else if (CONFIG.workAuth === "unknown") notes.push({ level: "warn", text: `Restricted: ${citizen[0].trim().slice(0, 120)}. Set your work authorization in the Tampermonkey menu.` });
      else { caps.push({ cap: 20, why: "Citizenship / residency restriction" }); }
      flag(citizen[0].trim(), CONFIG.workAuth === "unknown" ? "warn" : "ok");
    }
    if (/(?:not|unable to|cannot|can't|won't|will not)\s+(?:be able to\s+)?(?:offer\s+)?(?:visa\s+)?sponsor/i.test(full)) {
      if (CONFIG.workAuth === "visa") caps.push({ cap: 20, why: "No visa sponsorship" });
      else notes.push({ level: "info", text: "No visa sponsorship" });
    }

    // Process signals
    const limit = full.match(/no more than (\d+) applications? in any (\d+) days|(\d+) applications? (?:per|every|in any|within) (\d+) days|up to (\d+) (?:jobs|applications|roles) (?:every|per|in|within) (\d+) days/i) ||
                  (big && full.match(/(?:up to|a maximum of|no more than|only)\s+(\d+|one|two|three|four|five)\s+(?:jobs|applications|roles|positions)\s+(?:with)?in\s+(?:a\s+|any\s+)?(\d+)[- ]days?/i));
    if (limit) {
      const num = (s) => WORDNUM[String(s).toLowerCase()] || s;
      const n = num(limit[1] || limit[3] || limit[5]);
      const d = limit[2] || limit[4] || limit[6];
      notes.push({ level: "warn", text: `Application limit: ${n} per ${d} days at this company. Use one on your best-fit role.` });
    }
    if (AI_DISCLOSURE_RE.test(full)) notes.push({ level: "info", text: "AI-assisted screening disclosed. Mirror the requirement wording in your resume." });
    const RANGE = "\\$\\s?\\d{2,3}(?:,\\d{3})+(?:\\.\\d+)?(?:\\s*\\/\\s*(?:year|yr))?\\s*(?:USD\\s*)?(?:-|–|to|and)\\s*\\$?\\s?\\d{2,3}(?:,\\d{3})+(?:\\.\\d+)?(?:\\s*\\/\\s*(?:year|yr))?";
    // Microsoft prints a national range then a Bay Area / NYC one; show the Bay Area one.
    const bayComp = big && full.match(new RegExp(`(?:San Francisco|Bay Area)[^$]{0,160}(${RANGE})`, "i"));
    const comp = (bayComp && [`${bayComp[1]} (Bay Area)`]) ||
                 (big && full.match(new RegExp(RANGE))) ||
                 (big && full.match(/\$\s?\d{6}\s*(?:-|–|to)\s*\$?\s?\d{6}(?:\s*\(USD\))?/)) ||
                 (big && full.match(/\d{2,3},\d{3}(?:\.\d{2})?\s*(?:-|–)\s*\d{2,3},\d{3}(?:\.\d{2})?\s*USD(?: annually)?/)) ||
                 full.match(/\$\s?\d{2,3}(?:,\d{3})+(?:\.\d+)?\s*(?:USD\s*)?(?:-|–|to)\s*\$?\s?\d{2,3}(?:,\d{3})+/) ||
                 full.match(/\$\s?\d{2,3}k\s*(?:-|–|to)\s*\$?\s?\d{2,3}k/i) ||
                 full.match(/\$\s?\d{2,3}(?:\.\d+)?\s*(?:-|–|to)\s*\$?\s?\d{2,3}(?:\.\d+)?\s*(?:\/|per)\s*(?:hr|hour)/i) ||
                 full.match(/\$\s?\d{2,3}(?:\.\d+)?\s*(?:\/|per)\s*(?:hr|hour)/i) ||
                 full.match(/\$\s?\d{1,3}(?:,\d{3})+\s*(?:\/|per)\s*(?:month|mo)\b/i);
    if (/\bcontract(?:or)?\b|fixed[- ]term|contract[- ]to[- ]hire|\b1099\b/i.test(`${t} ${full.slice(0, 2500)}`)) notes.push({ level: "info", text: "Contract / fixed-term role" });

    // Step 5: four parts
    const req = items.filter((e) => e.req);
    const reqScore = req.length
      ? 40 * req.reduce((s, e) => s + (status(e) === "matched" ? 1 : status(e) === "transferable" ? 0.85 : e.term.ko ? 0 : 0.4), 0) / req.length
      : 32;
    const all = items;
    const stackScore = all.length
      ? 30 * all.reduce((s, e) => s + (status(e) === "matched" ? 1 : status(e) === "transferable" ? 0.8 : 0), 0) / all.length
      : 20;
    const domainHits = new Set((full.match(DOMAIN_RE) || []).map((s) => s.toLowerCase())).size;
    const domainScore = Math.min(20, 6 + domainHits * 2);
    let levelScore = 10;
    if (/\b(?:staff|principal|lead|architect)\b/i.test(t)) levelScore = 0;
    else if (/\b(?:senior|sr\.?)\b/i.test(t)) levelScore = 5;
    else if (/\b(?:new grad|early career|junior|entry[- ]level|intern|university)\b/i.test(t) || (yoeAsk && yoeAsk <= 1)) levelScore = 4;
    else if (gap >= 1) levelScore = 6;

    const level = big ? levelHint(job.site, t, full, yoeAsk) : null;
    if (level) {
      const posted = level.posted ? `${level.posted} (${level.how})` : "not stated";
      const fitText = `${level.fit}${level.stretch ? `, ${level.stretch} is a stretch` : ""}`;
      notes.unshift({ level: level.above > 0 ? "warn" : "info", text: `Level: ${posted}${level.chip ? ` · Google filter "${level.chip}"` : ""} · your fit at ${CONFIG.yoe} yrs: ${fitText}` });
    }

    const sum = Math.round(reqScore + stackScore + domainScore + levelScore);
    const afterDeduct = sum - deducts.reduce((s, d) => s + d.pts, 0);
    const tightest = caps.reduce((m, c) => (c.cap < m.cap ? c : m), { cap: 100, why: "" });
    const score = Math.max(0, Math.min(100, Math.min(afterDeduct, tightest.cap)));
    const tier = score >= 75 ? "must_pass" : score >= 55 ? "borderline" : score >= 41 ? "weak" : "hard_reject";
    const confidence = !sawReq || req.length === 0 ? "low" : items.length < 4 ? "medium" : "high";

    return {
      score, tier, confidence, sum, caps, deducts, notes, lineFlags, yoeAsk, level, pref,
      parts: { reqScore: Math.round(reqScore), stackScore: Math.round(stackScore), domainScore, levelScore },
      matched: items.filter((e) => status(e) === "matched").map((e) => e.term.name),
      transferable: items.filter((e) => status(e) === "transferable").map((e) => e.term.name),
      missing: items.filter((e) => status(e) === "missing").map((e) => `${e.term.name}${e.req ? "" : e.pref ? " (pref)" : e.opt ? " (option)" : " (mentioned)"}`),
      comp: comp ? comp[0].replace(/\s+/g, " ") : "",
    };
  }

  // -------------------------------------------------------------- autofill
  // The profile and resume file live in Tampermonkey storage (GM_setValue),
  // never in this file -- the repo is public. Autofill only runs when you
  // click it, skips fields that already have a value, and never submits.
  const W = typeof unsafeWindow !== "undefined" ? unsafeWindow : window;
  const PROFILE_FIELDS = [
    ["firstName", "First name"], ["lastName", "Last name"], ["preferredName", "Preferred name (optional)"],
    ["email", "Email"], ["phone", "Phone"],
    ["country", "Country, as listed (e.g. United States)"], ["city", "City for the location search (e.g. San Francisco)"],
    ["linkedin", "LinkedIn URL"], ["github", "GitHub URL"], ["website", "Website / portfolio URL"],
    ["currentCompany", "Current or most recent company"], ["currentTitle", "Current or most recent title"],
    ["howHeard", "How did you hear about this job (e.g. LinkedIn)"],
    ["workAuthorized", "Authorized to work in the US? (Yes/No)"],
    ["needSponsorship", "Need visa sponsorship now or later? (Yes/No)"],
    ["usPerson", "US citizen or permanent resident? (Yes/No)"],
    ["willingOffice", "Willing to work from the listed office? (Yes/No)"],
    ["relocate", "Willing to relocate? (Yes/No)"],
    ["formerEmployee", "Ever worked for the company? (Yes/No)"],
    ["conflicts", "Relatives at the company / conflicts of interest? (Yes/No)"],
    ["govtOfficial", "Government official / politically exposed? (Yes/No)"],
    ["startDate", "Earliest start date / notice period"],
    ["salary", "Salary expectation (blank = leave for you)"],
    ["gender", "Gender (or Decline)"], ["pronouns", "Pronouns"], ["hispanic", "Hispanic or Latino? (or Decline)"],
    ["race", "Race / ethnicity (or Decline)"], ["veteran", "Veteran status (or Decline)"],
    ["disability", "Disability status (or Decline)"], ["lgbtq", "LGBTQ+ (or Decline)"],
  ];
  const ID_KEYS = { first_name: "firstName", last_name: "lastName", preferred_name: "preferredName", email: "email", phone: "phone", country: "country", "candidate-location": "city" };
  const LABEL_RULES = [
    [/preferred (?:first )?name/i, "preferredName"],
    [/first name|given name/i, "firstName"], [/last name|surname|family name/i, "lastName"],
    [/e-?mail/i, "email"], [/\bphone\b|mobile/i, "phone"],
    [/linkedin/i, "linkedin"], [/github/i, "github"], [/website|portfolio|personal (?:site|url)|\bblog\b/i, "website"],
    [/how did you (?:hear|find)|where did you (?:hear|find)|referral source|source of (?:your )?application/i, "howHeard"],
    [/sponsor/i, "needSponsorship"],
    [/citizen|lawful permanent|permanent resident|green card|u\.?s\.? person/i, "usPerson"],
    [/authori[sz]ed to work|legally (?:work )?authori[sz]ed|eligible to work|right to work/i, "workAuthorized"],
    [/relocat/i, "relocate"],
    [/preferred office|office location|which office/i, "preferredOffice"],
    [/willing to (?:work|commute)|from the office|in[- ]office|on[- ]?site|\bhybrid\b|in[- ]person/i, "willingOffice"],
    [/(?:ever|previously|formerly) (?:been )?(?:worked|employed)|former employee/i, "formerEmployee"],
    [/government officials?|politically exposed|public officials?/i, "govtOfficial"],
    [/relationships?|relatives?|family members?|conflicts? of interest/i, "conflicts"],
    [/current (?:company|employer)|most recent (?:company|employer)/i, "currentCompany"],
    [/current (?:job )?title|most recent title/i, "currentTitle"],
    [/start date|notice period|when can you start|available to start/i, "startDate"],
    [/salary|compensation expectation|expected (?:base|pay|compensation)/i, "salary"],
    [/pronoun/i, "pronouns"], [/gender/i, "gender"], [/hispanic|latin[oax]/i, "hispanic"], [/\brace\b|ethnic/i, "race"],
    [/veteran|military/i, "veteran"], [/disabilit/i, "disability"], [/lgbt|sexual orientation|transgender/i, "lgbtq"],
    [/^country/i, "country"], [/location|\bcity\b/i, "city"],
  ];
  const DECLINE_RE = /decline|prefer not|don'?t wish|do not wish|not to (?:answer|disclose|self)|choose not|rather not/i;

  const loadProfile = () => { const p = gmGet("profile", {}); return typeof p === "string" ? JSON.parse(p || "{}") : p || {}; };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const norm = (s) => String(s || "").toLowerCase().replace(/\s+/g, " ").trim();

  function findForm() {
    const f = document.querySelector("form#application-form, form#application_form, #application_form form, form");
    return f && f.querySelector("#first_name, input[name*='first_name']") ? f : null;
  }

  function labelFor(el, form) {
    let l = el.id && form.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    const by = el.getAttribute("aria-labelledby");
    if (!l && by) l = document.getElementById(by.split(" ")[0]);
    if (!l) l = el.closest("label");
    if (!l) l = el.closest(".field, .select__container, .input-wrapper, .text-input-wrapper, .application-question, fieldset, li")?.querySelector("label, legend, .application-label");
    return (l?.innerText || el.getAttribute("aria-label") || el.placeholder || "").replace(/\s+/g, " ").replace(/\s*\*\s*$/, "").trim();
  }

  function chooseOption(labels, answer) {
    const a = norm(answer);
    if (!a) return -1;
    const L = labels.map(norm);
    if (/^decline/.test(a)) return L.findIndex((l) => DECLINE_RE.test(l));
    let i = L.indexOf(a);
    if (i >= 0) return i;
    if (/^(?:yes|no)$/.test(a)) {
      i = L.findIndex((l) => new RegExp(`^${a}\\b`).test(l));
      if (i >= 0) return i;
      // Sentence options ("I have never worked at ..."): only a clear negative is safe to pick.
      const neg = L.map((l, j) => (/\b(?:never|not|none|no)\b/.test(l) && !DECLINE_RE.test(l) ? j : -1)).filter((j) => j >= 0);
      return a === "no" && neg.length === 1 ? neg[0] : -1;
    }
    i = L.findIndex((l) => l.startsWith(a)); if (i >= 0) return i;
    i = L.findIndex((l) => l.includes(a)); if (i >= 0) return i;
    return L.findIndex((l) => l.length > 2 && a.includes(l));
  }

  function selectInstance(el) {
    const k = Object.keys(el).find((x) => x.startsWith("__reactFiber"));
    let f = k && el[k];
    for (let d = 0; f && d < 50; d++, f = f.return) if (f.stateNode && typeof f.stateNode.selectOption === "function") return f.stateNode;
    return null;
  }
  const selectControl = (el) => el.closest(".select__control, [class*='-control']");
  const hasSelectValue = (el) => !!selectControl(el)?.querySelector(".select__single-value, .select__multi-value, [class*='singleValue'], [class*='multiValue']");

  // react-select (job-boards.greenhouse.io): drive the component directly, since
  // synthetic mouse/keyboard events don't open its menu reliably.
  async function fillReactSelect(el, answer, pick) {
    let inst = selectInstance(el);
    if (!inst) return false;
    let options = inst.props.options || [];
    if (!options.length && answer && typeof inst.props.onInputChange === "function") { // async search, e.g. Location (City)
      inst.props.onInputChange(answer, { action: "input-change", prevInputValue: "" });
      for (let t = 0; t < 20; t++) {
        await sleep(200);
        inst = selectInstance(el);
        options = inst?.props.options || [];
        if (options.length && !inst.props.isLoading) break;
      }
    }
    options = options.flatMap((o) => (o && o.options ? o.options : [o]));
    const labels = options.map((o) => (inst.props.getOptionLabel ? inst.props.getOptionLabel(o) : o.label));
    const i = pick ? labels.findIndex(pick) : chooseOption(labels, answer);
    if (i < 0) return false;
    inst.selectOption(options[i]);
    await sleep(120);
    return true;
  }

  function setText(el, value) {
    const proto = (el.tagName === "TEXTAREA" ? W.HTMLTextAreaElement : W.HTMLInputElement).prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);
    for (const t of ["input", "change", "blur"]) el.dispatchEvent(new Event(t, { bubbles: true }));
    return true;
  }

  function setNativeSelect(sel, answer, pick) {
    const labels = [...sel.options].map((o) => o.text);
    const i = pick ? labels.findIndex(pick) : chooseOption(labels, answer);
    if (i < 0 || !sel.options[i].value) return false;
    sel.value = sel.options[i].value;
    sel.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }

  function attachResume(input, file) {
    if (!file || !file.data || input.files?.length) return false;
    const bin = atob(file.data.split(",")[1]);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const dt = new DataTransfer();
    dt.items.add(new File([bytes], file.name, { type: file.type || "application/pdf" }));
    input.files = dt.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }

  function parseCustom(text) {
    return String(text || "").split(/\n/).map((l) => l.split("=>")).filter((p) => p.length === 2 && p[0].trim() && p[1].trim())
      .map(([p, a]) => { try { return [new RegExp(p.trim(), "i"), a.trim()]; } catch { return null; } }).filter(Boolean);
  }

  async function autofill() {
    const form = findForm();
    if (!form) return { error: "No application form on this page." };
    const profile = loadProfile();
    if (!Object.keys(profile).some((k) => profile[k])) return { error: "Your autofill profile is empty. Click Profile first." };
    const custom = parseCustom(profile.custom);
    const filled = [];
    const unmatched = [];
    const controls = [...form.querySelectorAll("input, textarea, select")]
      .filter((el) => el.type !== "hidden" && !el.disabled && !/requiredInput|iti__search/.test(el.className));
    const kindOf = (el) => (el.type === "file" ? "file" : el.tagName === "SELECT" ? "select"
      : el.getAttribute("role") === "combobox" && selectControl(el) ? "react-select"
      : el.type === "checkbox" || el.type === "radio" ? "check" : "text");

    for (const el of controls) {
      const kind = kindOf(el);
      const label = labelFor(el, form);
      if (kind === "check") continue;
      if (kind === "file") {
        if (/resume|cv/i.test(`${el.id} ${el.name} ${label}`) && attachResume(el, gmGet("resumeFile", null))) filled.push("Resume");
        continue;
      }
      if ((kind === "text" && el.value.trim()) || (kind === "react-select" && hasSelectValue(el)) || (kind === "select" && el.value)) continue;

      let answer = custom.find(([re]) => re.test(label))?.[1] ?? null;
      let key = null;
      if (answer == null) {
        key = ID_KEYS[el.id] || LABEL_RULES.find(([re]) => re.test(label))?.[1] || null;
        answer = key ? profile[key] : null;
        if (key === "website" && !answer) answer = profile.github;
      }
      // "Preferred office": pick the Bay Area option when there is one.
      const pick = key === "preferredOffice" ? (l) => CONFIG.homeMetro.test(l) : null;
      if (!answer && !pick) { if (label && kind !== "text") unmatched.push(label); continue; }

      let ok = false;
      if (kind === "react-select") ok = await fillReactSelect(el, answer, pick);
      else if (kind === "select") ok = setNativeSelect(el, answer, pick);
      else if (answer) ok = setText(el, answer);
      if (ok) {
        filled.push(label || el.id);
        (selectControl(el) || el).style.outline = "2px solid rgba(26,127,55,.6)";
      } else if (label) unmatched.push(label);
    }

    // Required fields still empty after the fill.
    const missing = [];
    for (const el of controls) {
      const req = el.required || el.getAttribute("aria-required") === "true";
      const kind = kindOf(el);
      if (!req || kind === "check" || kind === "file") continue;
      const empty = kind === "react-select" ? !hasSelectValue(el) : !String(el.value || "").trim();
      if (empty) {
        missing.push(labelFor(el, form) || el.id);
        (selectControl(el) || el).style.outline = "2px solid rgba(207,34,46,.8)";
      }
    }
    return { filled, missing, unmatched: unmatched.filter((l) => !missing.includes(l)) };
  }

  function openProfile() {
    document.getElementById("ghfc-profile")?.remove();
    const p = loadProfile();
    const resume = gmGet("resumeFile", null);
    const box = document.createElement("div");
    box.id = "ghfc-profile";
    const input = (k, label) => `<label style="display:block;margin:4px 0;font-size:12px">${esc(label)}
      <input data-k="${k}" value="${esc(p[k] || "")}" style="display:block;width:100%;box-sizing:border-box;padding:4px 6px;border:1px solid #d0d7de;border-radius:6px;font:inherit"></label>`;
    box.innerHTML = `
      <div style="background:#fff;color:#1f2328;width:min(560px,92vw);max-height:86vh;overflow:auto;border-radius:10px;padding:14px 16px;font:13px/1.4 -apple-system,'Segoe UI',Helvetica,Arial,sans-serif">
        <div style="font-weight:600;font-size:15px;margin-bottom:4px">Autofill profile</div>
        <div style="font-size:11px;color:#57606a;margin-bottom:8px">Saved in Tampermonkey storage on this computer only. Blank fields are left for you to fill.</div>
        ${PROFILE_FIELDS.map(([k, l]) => input(k, l)).join("")}
        <label style="display:block;margin:8px 0 4px;font-size:12px">Custom answers, one per line: <code>question regex =&gt; answer</code>
          <textarea data-k="custom" rows="4" placeholder="Have you used Robinhood => Yes" style="display:block;width:100%;box-sizing:border-box;padding:4px 6px;border:1px solid #d0d7de;border-radius:6px;font:12px ui-monospace,monospace">${esc(p.custom || "")}</textarea></label>
        <label style="display:block;margin:8px 0 4px;font-size:12px">Resume file (attached on autofill)${resume ? ` · current: <b>${esc(resume.name)}</b>` : ""}
          <input type="file" id="ghfc-resume" accept=".pdf,.doc,.docx" style="display:block;margin-top:2px"></label>
        <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:10px">
          <button id="ghfc-cancel" style="font:inherit;padding:4px 10px;border:1px solid #d0d7de;border-radius:6px;background:#f6f8fa;cursor:pointer">Cancel</button>
          <button id="ghfc-save" style="font:inherit;padding:4px 10px;border:1px solid #1a7f37;border-radius:6px;background:#1f883d;color:#fff;cursor:pointer">Save</button>
        </div>
      </div>`;
    Object.assign(box.style, { position: "fixed", inset: "0", background: "rgba(0,0,0,.35)", zIndex: 2147483647, display: "flex", alignItems: "center", justifyContent: "center" });
    document.body.appendChild(box);
    box.querySelector("#ghfc-cancel").onclick = () => box.remove();
    box.querySelector("#ghfc-save").onclick = async () => {
      const next = {};
      box.querySelectorAll("[data-k]").forEach((i) => { next[i.dataset.k] = i.value.trim(); });
      gmSet("profile", next);
      const f = box.querySelector("#ghfc-resume").files[0];
      if (f) {
        const data = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(f); });
        gmSet("resumeFile", { name: f.name, type: f.type, data });
      }
      box.remove();
    };
  }
  if (typeof GM_registerMenuCommand === "function") GM_registerMenuCommand("Edit autofill profile", openProfile);

  function autofillControls() {
    return `<div style="margin-top:8px;display:flex;gap:6px">
        <button id="ghfc-fill" style="font:inherit;font-size:12px;padding:3px 8px;border:1px solid #1a7f37;border-radius:6px;background:#1f883d;color:#fff;cursor:pointer">Autofill</button>
        <button id="ghfc-prof" style="font:inherit;font-size:12px;padding:3px 8px;border:1px solid #d0d7de;border-radius:6px;background:#f6f8fa;cursor:pointer">Profile</button>
      </div><div id="ghfc-fillout" style="margin-top:6px;font-size:12px"></div>`;
  }

  function wireAutofill(panel) {
    panel.querySelector("#ghfc-prof").onclick = openProfile;
    panel.querySelector("#ghfc-fill").onclick = async () => {
      const btn = panel.querySelector("#ghfc-fill");
      const out = panel.querySelector("#ghfc-fillout");
      btn.disabled = true; btn.textContent = "Filling…";
      const r = await autofill();
      btn.disabled = false; btn.textContent = "Autofill";
      const list = (xs) => xs.map((x) => `<div>• ${esc(x.length > 70 ? `${x.slice(0, 70)}…` : x)}</div>`).join("");
      out.innerHTML = r.error ? `<div style="color:#cf222e">${esc(r.error)}</div>` : `
        <div style="color:#1a7f37">Filled ${r.filled.length} field${r.filled.length === 1 ? "" : "s"}.</div>
        ${r.missing.length ? `<div style="color:#cf222e;margin-top:4px"><b>Still required:</b>${list(r.missing)}</div>` : ""}
        ${r.unmatched.length ? `<div style="color:#9a6700;margin-top:4px"><b>Left for you:</b>${list(r.unmatched)}</div>` : ""}
        <div style="color:#57606a;margin-top:4px">Review every answer, then submit yourself.</div>`;
    };
  }

  function renderMini() {
    if (document.getElementById("ghfc-panel")) return;
    const el = document.createElement("div");
    el.id = "ghfc-panel";
    el.innerHTML = `<div style="padding:8px 10px"><div style="font-weight:600">Greenhouse autofill</div>${autofillControls()}</div>`;
    Object.assign(el.style, {
      position: "fixed", top: "12px", right: "12px", width: "300px", zIndex: 2147483647, background: "#fff", color: "#1f2328",
      border: "1px solid #d0d7de", borderRadius: "10px", boxShadow: "0 8px 24px rgba(140,149,159,.3)",
      font: "13px/1.4 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif",
    });
    document.body.appendChild(el);
    wireAutofill(el);
  }

  // ------------------------------------------------------------------- UI
  const COLORS ={ must_pass: "#1a7f37", borderline: "#9a6700", weak: "#bc4c00", hard_reject: "#cf222e" };
  const LINE_COLORS = { ok: "rgba(26,127,55,.55)", warn: "rgba(191,135,0,.75)", bad: "rgba(207,34,46,.8)" };

  function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

  function render(job, r) {
    document.getElementById("ghfc-panel")?.remove();
    const collapsed = gmGet("collapsed", false);
    const el = document.createElement("div");
    el.id = "ghfc-panel";
    const chips = (arr, bg) => arr.map((x) => `<span style="display:inline-block;margin:2px 3px 0 0;padding:1px 6px;border-radius:9px;background:${bg};font-size:11px">${esc(x)}</span>`).join("");
    const noteColor = { info: "#57606a", warn: "#9a6700", bad: "#cf222e" };
    el.innerHTML = `
      <div id="ghfc-head" style="display:flex;align-items:center;gap:8px;cursor:pointer;padding:8px 10px;border-bottom:1px solid #d0d7de">
        <div style="font-size:22px;font-weight:700;color:${COLORS[r.tier]}">${r.score}</div>
        <div style="flex:1;line-height:1.25">
          <div style="font-weight:600;color:${COLORS[r.tier]}">${r.tier.replace("_", " ")}</div>
          <div style="font-size:11px;color:#57606a">Fit check · confidence ${r.confidence}${r.yoeAsk ? ` · asks ${r.yoeAsk}+ yrs` : ""}${r.level?.posted ? ` · ${esc(r.level.posted.split(" ")[0])}` : ""}</div>
        </div>
        <div style="font-size:14px;color:#57606a">${collapsed ? "▸" : "▾"}</div>
      </div>
      <div id="ghfc-body" style="padding:8px 10px;display:${collapsed ? "none" : "block"};max-height:70vh;overflow:auto">
        <div style="font-size:11px;color:#57606a;margin-bottom:6px">
          Reqs ${r.parts.reqScore}/40 · Stack ${r.parts.stackScore}/30 · Domain ${r.parts.domainScore}/20 · Level ${r.parts.levelScore}/10 = ${r.sum}
        </div>
        ${r.caps.length ? `<div style="margin-bottom:6px"><b>Caps</b>${r.caps.map((c) => `<div style="color:#cf222e">≤${c.cap}: ${esc(c.why)}</div>`).join("")}</div>` : ""}
        ${r.deducts.length ? `<div style="margin-bottom:6px"><b>Deductions</b>${r.deducts.map((d) => `<div style="color:#9a6700">−${d.pts}: ${esc(d.why)}</div>`).join("")}</div>` : ""}
        ${r.notes.length ? `<div style="margin-bottom:6px">${r.notes.map((n) => `<div style="color:${noteColor[n.level]}">• ${esc(n.text)}</div>`).join("")}</div>` : ""}
        ${r.comp ? `<div style="margin-bottom:6px"><b>Pay</b> ${esc(r.comp)}</div>` : ""}
        ${r.matched.length ? `<div><b>Matched</b><br>${chips(r.matched, "#dafbe1")}</div>` : ""}
        ${r.transferable.length ? `<div style="margin-top:4px"><b>Transferable</b><br>${chips(r.transferable, "#ddf4ff")}</div>` : ""}
        ${r.missing.length ? `<div style="margin-top:4px"><b>Missing</b><br>${chips(r.missing, "#ffebe9")}</div>` : ""}
        <div style="margin-top:8px;display:flex;gap:6px">
          <button id="ghfc-copy" style="font:inherit;font-size:12px;padding:3px 8px;border:1px solid #d0d7de;border-radius:6px;background:#f6f8fa;cursor:pointer">Copy summary</button>
          <button id="ghfc-lines" style="font:inherit;font-size:12px;padding:3px 8px;border:1px solid #d0d7de;border-radius:6px;background:#f6f8fa;cursor:pointer">Toggle highlights</button>
        </div>
        ${SITE === "greenhouse" && findForm() ? autofillControls() : ""}
        <div style="margin-top:6px;font-size:10px;color:#8c959f">Rule-based estimate, not the Claude scorer. Usually runs a few points high on mid-level roles.</div>
      </div>`;
    Object.assign(el.style, {
      position: "fixed", top: "12px", right: "12px", width: "330px", zIndex: 2147483647,
      background: "#fff", color: "#1f2328", border: "1px solid #d0d7de", borderRadius: "10px",
      boxShadow: "0 8px 24px rgba(140,149,159,.3)", font: "13px/1.4 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif",
    });
    document.body.appendChild(el);

    el.querySelector("#ghfc-head").onclick = () => {
      const body = el.querySelector("#ghfc-body");
      const hide = body.style.display !== "none";
      body.style.display = hide ? "none" : "block";
      gmSet("collapsed", hide);
      el.querySelector("#ghfc-head > div:last-child").textContent = hide ? "▸" : "▾";
    };
    el.querySelector("#ghfc-copy").onclick = () => {
      const text = [
        `${job.company} | ${job.title} | ${job.location}`,
        location.href.split("?")[0],
        `Fit ${r.score} (${r.tier}, confidence ${r.confidence})`,
        r.caps.length ? `Caps: ${r.caps.map((c) => `<=${c.cap} ${c.why}`).join("; ")}` : "",
        r.deducts.length ? `Deductions: ${r.deducts.map((d) => `-${d.pts} ${d.why}`).join("; ")}` : "",
        r.notes.length ? `Notes: ${r.notes.map((n) => n.text).join("; ")}` : "",
        `Matched: ${r.matched.join(", ") || "none"}`,
        `Transferable: ${r.transferable.join(", ") || "none"}`,
        `Missing: ${r.missing.join(", ") || "none"}`,
        r.comp ? `Pay: ${r.comp}` : "",
      ].filter(Boolean).join("\n");
      if (typeof GM_setClipboard === "function") GM_setClipboard(text); else navigator.clipboard?.writeText(text);
      el.querySelector("#ghfc-copy").textContent = "Copied";
      setTimeout(() => { el.querySelector("#ghfc-copy").textContent = "Copy summary"; }, 1200);
    };
    el.querySelector("#ghfc-lines").onclick = () => {
      const on = !gmGet("highlights", true);
      gmSet("highlights", on);
      highlight(job, r, on);
    };
    if (el.querySelector("#ghfc-fill")) wireAutofill(el);
  }

  function highlight(job, r, on) {
    // Big-tech pages often put each bullet in a bare div, so leaf divs count as blocks there.
    const sel = SITE === "greenhouse" ? "li, p" : "li, p, div";
    const blocks = [...job.descEl.querySelectorAll(sel)];
    for (const b of blocks) {
      b.style.boxShadow = "";
      b.style.paddingLeft = b.dataset.ghfcPad ?? b.style.paddingLeft;
      if (!on) continue;
      const txt = (b.innerText || "").trim();
      if (!txt || b.querySelector(sel)) continue;
      let lvl = null;
      for (const [line, l] of r.lineFlags) {
        if (txt.includes(line) || line.includes(txt)) {
          if (!lvl || l === "bad" || (l === "warn" && lvl === "ok")) lvl = l;
        }
      }
      if (lvl) {
        b.dataset.ghfcPad = b.style.paddingLeft;
        b.style.boxShadow = `inset 3px 0 0 ${LINE_COLORS[lvl]}`;
        b.style.paddingLeft = "8px";
      }
    }
  }

  // ------------------------------------------------------------------ run
  let lastUrl = "";
  let tries = 0;
  function tick() {
    if (location.href !== lastUrl) { lastUrl = location.href; tries = 0; document.getElementById("ghfc-panel")?.remove(); }
    if (document.getElementById("ghfc-panel") || tries > 50) return;
    tries++;
    const job = grab();
    if (!job) {
      // Application-only pages (e.g. the embedded job_app frame on company sites).
      if (SITE === "greenhouse" && tries > 20 && findForm()) renderMini();
      return;
    }
    const r = analyze(job);
    render(job, r);
    highlight(job, r, gmGet("highlights", true));
  }
  setInterval(tick, 400);
  tick();
})();
