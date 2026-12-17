from http.client import HTTPException

from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from scripts import get_water_bill as water


@staff_member_required
@require_POST
@never_cache
def water_bill(request):
    context = {"title": "Water bill"}
    try:
        pdf = water.download_latest_bill()
    except water.PortalError as error:
        context["error"] = str(error)
    except (OSError, HTTPException, KeyError, ValueError, TypeError, AttributeError):
        context["error"] = "Could not retrieve the water bill. Check the water portal."
    else:
        try:
            context["path"] = water.save_bill(pdf)
        except OSError as error:
            context["error"] = f"Could not save the water bill. {error.strerror}"
            return render(request, "water_bill.html", context, status=500)
        return render(request, "water_bill.html", context)

    return render(request, "water_bill.html", context, status=502)
