#!/usr/bin/env python3
"""Download a Baltimore County water bill using the Python standard library."""

import base64
import configparser
import getpass
import json
import os
import re
import sys
import warnings
from datetime import date, datetime
from html.parser import HTMLParser
from http.client import HTTPException
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

PORTAL = "https://baltcountywater.baltimorecity.gov"
BILLING_URL = "https://baltcountywater.baltimorecity.gov/billing/000689304/12000016539"
LOGIN = "https://dpwcb2cprod.b2clogin.us"
TENANT = "/dpwcb2cprod.onmicrosoft.us/B2C_1A_DPWCPROD_SIGNUP_SIGNIN_MFA"
CALLBACK = PORTAL + "/signin-oidc"
API = "https://waterbillportalco-api.baltimorecity.gov"
ACCOUNT_ID = BILLING_URL.rsplit("/", 1)[1]


class PortalError(Exception):
    pass


class MissingCredentials(PortalError):
    """The caller must ask the user for the water portal credentials."""


def origin(url):
    parts = urlsplit(url)
    site = f"{parts.scheme}://{parts.netloc}"
    if site not in (LOGIN, PORTAL, API):
        raise PortalError("The site requested an unexpected destination. Stopped.")
    return site


class PortalRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if API in (origin(req.full_url), origin(newurl)):
            raise PortalError("Unexpected redirect during a billing API request. Stopped.")
        if req.data is not None and origin(req.full_url) == LOGIN:
            raise PortalError("Unexpected redirect during password submission. Stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(session, url, fields=None, headers=None, *, stage, source=None):
    origin(url)
    data = urlencode(fields).encode() if fields is not None else None
    req = Request(url, data=data, headers=headers or {})
    if url == CALLBACK and data is not None:
        # The Microsoft form's Origin belongs only to the POST, not the redirected GET.
        req.add_unredirected_header("Origin", LOGIN)
    if source and origin(source) == origin(url) == PORTAL:
        # Keep the referring page local to the portal and omit query parameters.
        req.add_unredirected_header("Referer", PORTAL + urlsplit(source).path)
    try:
        with session.open(req, timeout=45) as response:
            return response.url, response.read()
    except HTTPError as error:
        with error:
            site = "Microsoft sign-in" if origin(error.url) == LOGIN else "The water portal"
            redirect = " after a redirect" if error.url != url else ""
            raise PortalError(
                f"{site} returned HTTP {error.code} while {stage}{redirect}. Nothing saved."
            ) from None


class CallbackForm(HTMLParser):
    """Read only the form submitted to the portal after sign-in."""

    def __init__(self, url, content):
        super().__init__()
        self.url = url
        self.callback = {}
        self.in_callback = False
        self.feed(content.decode("utf-8", errors="replace"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attr = {k: v or "" for k, v in attrs}
        if tag == "form":
            self.in_callback = (
                urljoin(self.url, attr.get("action", "")) == CALLBACK
                and attr.get("method", "").lower() == "post"
            )
        if tag == "input" and self.in_callback and attr.get("name"):
            self.callback[attr["name"]] = attr.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_callback = False


def read_config(config_file=None):
    config = configparser.ConfigParser(interpolation=None)
    try:
        with Path(config_file or "~/.worth").expanduser().open(encoding="utf-8") as source:
            config.read_file(source)
    except FileNotFoundError:
        pass
    except OSError:
        raise PortalError("Cannot open ~/.worth. Check the file and its permissions.") from None
    except (configparser.Error, UnicodeError):
        raise PortalError("Cannot parse ~/.worth. Check its INI format.") from None
    return config


def water_settings(*, interactive=False, config_file=None):
    config = read_config(config_file)
    username = config.get("WATER", "user", fallback="")
    password = config.get("WATER", "pass", fallback="")
    if username and password:
        return username, password
    if not interactive or not sys.stdin.isatty():
        raise MissingCredentials("Set both user and pass in the [WATER] section of ~/.worth.")

    username = input("Username: ").strip()
    if not username:
        raise PortalError("Empty username. Sign-in cancelled.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Password: ")
    if not password:
        raise PortalError("Empty password. Sign-in cancelled.")
    return username, password


def sign_in(session, username, password):
    url, content = request(session, BILLING_URL, stage="opening the portal")
    parts = urlsplit(url)
    if (
        origin(url) != LOGIN
        or parts.path.lower() != TENANT.lower() + "/oauth2/v2.0/authorize"
        or parse_qs(parts.query).get("redirect_uri") != [CALLBACK]
    ):
        raise PortalError("Expected the Baltimore water sign-in page. No credentials sent.")
    html = content.decode("utf-8", errors="replace")
    marker = re.search(r"\bvar\s+SETTINGS\s*=\s*", html)
    if not marker:
        raise PortalError("Microsoft sign-in settings unavailable. No credentials sent.")
    settings, _ = json.JSONDecoder().raw_decode(html, marker.end())
    if (
        settings["hosts"]["tenant"].lower() != TENANT.lower()
        or settings["api"] != "CombinedSigninAndSignup"
    ):
        raise PortalError("Unexpected sign-in policy. No credentials sent.")

    # Follow the portal's single local-account form submission. Never retry a password.
    base = LOGIN + TENANT
    params = {"tx": settings["transId"], "p": settings["hosts"]["policy"]}
    headers = {
        "Origin": LOGIN,
        "Referer": url,
        "X-CSRF-TOKEN": settings["csrf"],
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json",
    }
    if settings.get("isPageViewIdSentWithHeader"):
        headers["x-ms-cpim-pageviewid"] = settings["pageViewId"]
    _, body = request(
        session,
        base + "/SelfAsserted?" + urlencode(params),
        {"request_type": "RESPONSE", "signInName": username, "password": password},
        headers,
        stage="submitting the sign-in form",
    )
    del password
    result = json.loads(body)
    if str(result.get("status")) != "200":
        code = re.search(rb"\bAADB2C\d{5,8}\b", body)
        reason = code.group().decode() if code else "no error code"
        raise PortalError(f"Microsoft rejected the sign-in ({reason}). No retry attempted.")

    query = urlencode({"rememberMe": "false", "csrf_token": settings["csrf"], **params})
    url, content = request(
        session,
        base + "/api/CombinedSigninAndSignup/confirmed?" + query,
        headers={"Referer": url},
        stage="confirming sign-in",
    )
    if origin(url) == LOGIN:
        form = CallbackForm(url, content).callback
        if not all(form.get(key) for key in ("code", "state", "id_token")):
            raise PortalError(
                "Microsoft did not return the sign-in form. Interactive verification may be required."
            )
        url, content = request(
            session,
            CALLBACK,
            form,
            headers={"Referer": LOGIN + "/"},
            stage="completing portal sign-in",
        )
    if origin(url) != PORTAL:
        raise PortalError("The portal did not accept the sign-in callback.")
    billing_path = urlsplit(BILLING_URL).path
    if urlsplit(url).path.rstrip("/") != billing_path:
        url, content = request(session, BILLING_URL, stage="opening the Billing page", source=url)
        if origin(url) != PORTAL or urlsplit(url).path.rstrip("/") != billing_path:
            raise PortalError(
                "The portal redirected away from the requested Billing page. Nothing saved."
            )

    # The Billing tab fetches a fresh API token using the signed-in portal session.
    endpoint = PORTAL + "/Session/GetAuthTokenForCurrentUser"
    url, body = request(
        session, endpoint, source=BILLING_URL, stage="authorizing the billing session"
    )
    if url != endpoint:
        raise PortalError("The portal requested a new sign-in. Nothing saved.")
    token = json.loads(body)
    if not isinstance(token, str) or not token or any(c.isspace() for c in token):
        raise PortalError("The portal did not authorize the billing session.")
    return token


def latest_bill_id(bills):
    if not isinstance(bills, list) or not bills:
        raise PortalError("The portal returned no bills for this account.")
    latest = max(bills, key=lambda bill: datetime.fromisoformat(bill["billDate"]))
    if not latest.get("hasAttachments"):
        raise PortalError("The latest bill has no attachment. Nothing saved.")
    return latest["billId"]


def attachment_pdf(attachment):
    data = attachment.get("base64data")
    if not data:
        raise PortalError("The bill attachment was empty. Nothing saved.")
    return validate_pdf(base64.b64decode(data, validate=True))


def validate_pdf(pdf):
    if not pdf.startswith(b"%PDF-") or b"%%EOF" not in pdf[-1024:]:
        raise PortalError("The response was not a complete PDF. Nothing saved.")
    return pdf


def download_latest_bill(*, interactive=False, credentials=None):
    session = build_opener(PortalRedirects(), HTTPCookieProcessor(CookieJar()))
    session.addheaders = [
        ("User-Agent", "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) " "Gecko/20100101 Firefox/140.0")
    ]
    if credentials is None:
        credentials = water_settings(interactive=interactive)
    token = sign_in(session, *credentials)
    del credentials
    headers = {
        "Authorization": "Bearer " + token,
        "Origin": PORTAL,
        "Referer": PORTAL + "/",
        "Accept": "application/json",
    }
    query = urlencode({"accountId": ACCOUNT_ID, "maxCount": 3})
    _, body = request(
        session,
        API + "/api/account/getbills?" + query,
        headers=headers,
        stage="listing water bills",
    )
    bill_id = latest_bill_id(json.loads(body))
    query = urlencode({"billId": bill_id})
    _, body = request(
        session,
        API + "/api/account/getbillattachmentdata?" + query,
        headers=headers,
        stage="downloading the latest bill",
    )
    return attachment_pdf(json.loads(body))


def save_bill(pdf, *, config_file=None, today=None):
    validate_pdf(pdf)
    location = read_config(config_file).get("WATER", "PATH", fallback="")
    directory = Path(location or ".").expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{today or date.today():%Y%m%d}WaterBill.pdf"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not path.is_symlink() and path.is_file() and path.read_bytes() == pdf:
            return path
        raise PortalError(
            f"A different file already exists at {path}. Nothing overwritten."
        ) from None
    try:
        with os.fdopen(fd, "wb") as dest:
            dest.write(pdf)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path


def main():
    print("Opening the Baltimore County water portal.")
    pdf = download_latest_bill(interactive=True)
    print(f"Saved billing PDF to {save_bill(pdf)}")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nCancelled.")
    except getpass.GetPassWarning:
        sys.exit("Cannot hide password input in this terminal.")
    except (URLError, HTTPException):
        sys.exit("Could not complete the HTTPS request to the portal.")
    except PortalError as error:
        sys.exit(str(error))
    except (KeyError, ValueError, TypeError, AttributeError):
        sys.exit("Unexpected portal response. Nothing saved.")
    except OSError as error:
        sys.exit(f"System error: {error.strerror}")
