"""Dump Stage-1 (score_bay_area_postings.py) results for recent Ashby postings
plus edge cases, for test_ashby_stage1_parity.ts.
Run from anywhere: python userscripts/stage1_parity_export.py out.json"""
import json, os, sys
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import score_bay_area_postings as s1
from tracker.models import Posting

out = []
def add(title, desc, loc="", src="db"):
    score, notes = s1.score_posting(title, desc)
    passed, reason = s1.stage1_gate(title, desc, score)
    out.append(dict(src=src, title=title, description=desc, location=loc, score=score, notes=notes,
                    pass_=passed, reason=reason, seniority=s1.classify_seniority(title),
                    hardware=s1.is_hardware_flavored_role(title, desc),
                    swe=bool(s1.re.search("|".join(s1.SWE_TITLE_PATTERNS), title, s1.re.I)),
                    dq=bool(s1.DISQUALIFY_RE.search(title)),
                    bay=bool(s1.re.search("|".join(s1.BAY_AREA_CITIES), loc, s1.re.I))))

qs = Posting.objects.filter(url__contains="ashbyhq.com").order_by("-first_seen").values_list("title", "content__text", "location")[:5000]
for t, d, l in qs.iterator():
    add(t, d or "", l or "")
# Stored descriptions are plain text now (tracker/features.to_plain_text), so
# the unescape/strip path is exercised by the HTML edge cases below instead.
edge = [
    ("Software Engineer", "We use Go and Kubernetes. " * 30),
    ("Software Engineer", "You want to go deep with React. GO team! " * 20),
    ("Software Engineer", "Languages such as Java, Go or Python. " * 20),
    ("Member of Technical Staff", "python react django " * 40),
    ("Staff Software Engineer", "python react " * 40),
    ("Senior Software Engineer, Tech Lead", "typescript " * 60),
    ("Design Engineer", "SolidWorks and CAD for sheet metal fabrication " * 20),
    ("Software Engineer", "&lt;p&gt;Python &amp;amp; React&lt;/p&gt; C# and .NET shop " * 20),
    ("Backend Engineer", "short"),
    ("Software Engineer", "We are a Golang shop, GOLANG everywhere. " * 20),
    ("Software Engineer", "c++ only, no python here.................................................................. " * 10),
]
for t, d in edge:
    add(t, d, "", "edge")
json.dump(out, open(sys.argv[1], "w", encoding="utf-8"))
print(len(out), "rows;", sum(r["src"]=="db" for r in out), "ashby")
