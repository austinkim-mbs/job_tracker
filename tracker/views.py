"""SWE market dashboard: serves the generated HTML and backs its "seen" column.

The dashboard is a static file written by generate_swe_market_dashboard.py;
serving it from Django makes the seen API same-origin. The page fetches the
current seen set on load, so it stays correct between regenerations.
"""

import json
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponseNotAllowed, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from tracker.models import Posting

DASHBOARD_PATH = Path(settings.BASE_DIR) / "swe_market_dashboard.html"


def swe_dashboard(request):
    if not DASHBOARD_PATH.exists():
        raise Http404("swe_market_dashboard.html not generated yet")
    return FileResponse(
        open(DASHBOARD_PATH, "rb"), content_type="text/html; charset=utf-8"
    )


@csrf_exempt  # local single-user tool; the static page has no CSRF token to send
def swe_seen(request):
    if request.method == "GET":
        ids = list(
            Posting.objects.filter(seen_at__isnull=False).values_list("id", flat=True)
        )
        return JsonResponse({"seen": ids})

    if request.method == "POST":
        try:
            body = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid JSON"}, status=400)
        ids = body.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return JsonResponse({"error": "ids must be a list of strings"}, status=400)
        seen = bool(body.get("seen", True))
        # .update() rather than save(): save() would bump Posting.last_seen (auto_now),
        # which the crawler uses to mean "still live on the ATS".
        updated = Posting.objects.filter(id__in=ids).update(
            seen_at=timezone.now() if seen else None
        )
        return JsonResponse({"updated": updated, "seen": seen})

    return HttpResponseNotAllowed(["GET", "POST"])
