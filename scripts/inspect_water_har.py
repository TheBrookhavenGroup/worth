"""Read a Billing-tab HAR locally. Never print raw URLs, headers, bodies or identifiers."""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

PORTAL = "baltcountywater.baltimorecity.gov"
# Show only familiar route components. A signed URL can contain secrets in its path.
ROUTES = set(
    """
    account accounts api app bill bills billing billhistory billpdf billdetails
    download downloadbill downloadpdf downloadbillpdf document documents file files
    get getbill getbillpdf getbills getpdf getinvoice getstatement history invoice
    invoices latest pdf print printbill report reports statement statements view
    viewbill viewpdf viewbillpdf water waterbill waterbills customer customers
    current details retrieve export v1 v2 v3
""".split()
)
FIELDS = set(
    """
    id account accountid accountnumber accountno bill billid billnumber billdate
    billingid customerid customernumber documentid invoiceid invoicenumber
    statementid date year month format type guid filename fileid premisesid
    premiseid serviceid locationid
""".split()
)


def describe_url(parts):
    host = PORTAL if parts.hostname == PORTAL else "<other-host>"
    path = []
    for segment in parts.path.split("/"):
        if not segment:
            continue
        if segment.lower() in ROUTES:
            path.append(segment)
        elif segment.isdecimal():
            path.append("<number>")
        elif segment.lower().endswith(".pdf"):
            path.append("<file>.pdf")
        else:
            path.append("<redacted>")
    fields = [
        key if key.lower() in FIELDS else "<field>"
        for key, _ in parse_qsl(parts.query, keep_blank_values=True)
    ]
    query = "?" + "&".join(key + "=…" for key in fields) if fields else ""
    return "https://" + host + "/" + "/".join(path) + query


def summarize(entries):
    seen = set()
    for entry in entries:
        req, res = entry["request"], entry["response"]
        parts = urlsplit(req["url"])
        method = req["method"].upper()
        if parts.scheme != "https" or method not in ("GET", "POST"):
            continue
        content = res.get("content", {})
        mime = next(
            (h["value"] for h in res.get("headers", []) if h["name"].lower() == "content-type"),
            content.get("mimeType", ""),
        )
        mime = mime.partition(";")[0].strip().lower()
        if mime not in {
            "application/pdf",
            "application/octet-stream",
            "application/json",
            "text/json",
            "text/html",
            "text/plain",
        }:
            mime = "<other>"
        pdf = mime == "application/pdf" or parts.path.lower().endswith(".pdf")
        if not pdf and parts.hostname != PORTAL:
            continue
        if (
            not pdf
            and mime == "<other>"
            and not re.search("bill|pdf|statement|invoice", parts.path, re.I)
        ):
            continue
        status = res.get("status")
        status = status if isinstance(status, int) and 0 <= status <= 599 else "-"
        summary = (method, describe_url(parts), status, mime)
        if summary not in seen:
            print(*summary)
            seen.add(summary)
    if not seen:
        print("No matching requests. Record from before opening Billing through the PDF download.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="Network export from the Billing tab (.har)")
    args = parser.parse_args()
    try:
        with args.file.open(encoding="utf-8-sig") as source:
            summarize(json.load(source)["log"]["entries"])
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        parser.exit(1, "Could not read this file as a HAR network export.\n")
