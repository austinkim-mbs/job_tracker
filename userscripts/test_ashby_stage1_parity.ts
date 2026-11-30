// Compares the Stage1 block of ashby_stage1_score.user.js with Python output
// from stage1_parity_export.py. Exit code 1 on any mismatch.
const [scriptPath, dataPath] = Deno.args;
const src = await Deno.readTextFile(scriptPath);
const block = src.slice(src.indexOf("// ==STAGE1-BEGIN=="), src.indexOf("// ==STAGE1-END=="));
const Stage1 = new Function(block + "\nreturn Stage1;")();
const rows = JSON.parse(await Deno.readTextFile(dataPath));
const SWE = /software engineer|\bswe\b|full[- ]?stack|member of technical staff|design engineer|founding engineer|back[- ]?end engineer|front[- ]?end engineer|application engineer|platform engineer|product engineer/i;
let bad = 0;
const bySrc: Record<string, [number, number]> = {};
for (const r of rows) {
  const s = Stage1.scorePosting(r.title, r.description);
  const [pass, reason] = Stage1.stage1Gate(r.title, r.description, s.score);
  const hw = Stage1.isHardwareFlavoredRole(r.title, r.description);
  const ev = Stage1.evaluate({ title: r.title, description: r.description, locations: [r.location] });
  const bay = ev.filters.at(-1).why === "Bay Area";
  const diffs: string[] = [];
  if (s.score !== r.score) diffs.push(`score ${s.score} vs ${r.score}`);
  if (s.notes !== r.notes) diffs.push(`notes\n  js: ${s.notes}\n  py: ${r.notes}`);
  if (pass !== r.pass_ || reason !== r.reason) diffs.push(`gate ${pass}/${reason} vs ${r.pass_}/${r.reason}`);
  if (Stage1.classifySeniority(r.title) !== r.seniority) diffs.push("seniority");
  if (hw !== r.hardware) diffs.push(`hardware ${hw} vs ${r.hardware}`);
  if (SWE.test(r.title) !== r.swe) diffs.push("swe title");
  if (bay !== r.bay) diffs.push(`bay ${bay} vs ${r.bay} (${r.location})`);
  const t = (bySrc[r.src] ||= [0, 0]); t[0]++;
  if (diffs.length) { t[1]++; if (bad++ < 15) console.log(`MISMATCH [${r.src}] ${r.title}: ${diffs.join("; ")}`); }
}
console.log(JSON.stringify(bySrc), `total mismatches: ${bad}/${rows.length}`);
const edges = rows.filter((r: any) => r.src === "edge").map((r: any) => `${r.score} ${r.pass_ ? "pass" : "fail"}  ${r.title} | ${r.notes.match(/stack mismatch: [^;]+/)?.[0] ?? ""}`);
console.log(edges.join("\n"));
if (bad) Deno.exit(1);
