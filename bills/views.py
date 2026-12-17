from http.client import HTTPException

from django import forms
from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from scripts import get_water_bill


class WaterLoginForm(forms.Form):
    username = forms.CharField(label="Water portal username")
    password = forms.CharField(strip=False, widget=forms.PasswordInput)


@staff_member_required
@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("password")
@sensitive_variables("credentials")
def water(request):
    context = {"title": "Water bill"}
    template = "bills/water.html"
    try:
        if request.method == "POST" and "sign_in" in request.POST:
            form = WaterLoginForm(request.POST)
            context["form"] = form
            if not form.is_valid():
                return render(request, template, context)
            credentials = (form.cleaned_data["username"], form.cleaned_data["password"])
        else:
            credentials = get_water_bill.water_settings(config_file=settings.WORTH_CONFIG_FILE)
            if request.method == "GET":
                return render(request, template, context)
        pdf = get_water_bill.download_latest_bill(credentials=credentials)
    except get_water_bill.MissingCredentials:
        context["form"] = WaterLoginForm()
        return render(request, template, context)
    except get_water_bill.PortalError as error:
        context["error"] = str(error)
    except (OSError, HTTPException):
        context["error"] = "Could not connect to the water portal. Try again later."
    except (KeyError, ValueError, TypeError, AttributeError):
        context["error"] = "The water portal returned an unexpected response. Nothing saved."
    else:
        try:
            context["path"] = get_water_bill.save_bill(
                pdf, config_file=settings.WORTH_CONFIG_FILE, today=timezone.localdate()
            )
        except get_water_bill.PortalError as error:
            context["error"] = str(error)
            return render(request, template, context, status=500)
        except OSError as error:
            context["error"] = f"Could not save the water bill. {error.strerror}"
            return render(request, template, context, status=500)
        return render(request, template, context)

    return render(request, template, context, status=502)
