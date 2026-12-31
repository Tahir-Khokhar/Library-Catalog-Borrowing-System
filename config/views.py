"""Small support views (health probe used by deployment/monitoring tooling)."""

from django.http import JsonResponse


def health_check(request):
    """Minimal liveness endpoint. Deliberately reports nothing about internals."""
    return JsonResponse({"status": "ok"})
