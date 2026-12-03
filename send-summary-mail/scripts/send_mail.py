#!/usr/bin/env python3
"""Send one summary mail to the owner through mail-relay on vps-tokyo, via cred-broker.

Usage:
  send_mail.py --subject "..." --text-file summary.txt [--html-file summary.html]
  echo "body" | send_mail.py --subject "..."
  send_mail.py --check          # only GET /healthz through the broker; sends nothing

This script holds no mail credential. It asks cred-broker to call
https://mail-relay.mltz.tech/send with three placeholders that the broker fills in:
  Authorization: Bearer {{bws:mail_relay_token}}           (relay bearer token)
  CF-Access-Client-Id / -Secret: {{bws:mail_relay_cf_*}}   (relay's Access service token)

Broker: CRED_BROKER_BASE (default http://127.0.0.1:18443, or https://broker-vpsde.mltz.tech
when CRED_BROKER_CF_ACCESS_ID is set). For an https broker such as
https://broker-vpsde.mltz.tech, the broker's own Access service token is read from
CRED_BROKER_CF_ACCESS_ID + CRED_BROKER_CF_ACCESS_SECRET (cloud agents), else from
CRED_BROKER_CF_ACCESS_FILE (default ~/.config/cred-broker/cf-access.json); it only admits
this machine to the broker. The relay decides the recipient; this script never sets one.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

RELAY = "https://mail-relay.mltz.tech"
# Cloudflare's Browser Integrity Check rejects default client agents (403, error 1010).
UA = "mltz-report-agent/1"


def broker_base():
    # Cloud sandboxes have no local broker: Access credentials in the env imply the remote one.
    default = ("https://broker-vpsde.mltz.tech" if os.environ.get("CRED_BROKER_CF_ACCESS_ID")
               else "http://127.0.0.1:18443")
    base = (os.environ.get("CRED_BROKER_BASE") or default).rstrip("/")
    if not (base.startswith("https://") or base.startswith(("http://127.0.0.1:", "http://localhost:"))):
        sys.exit("error: CRED_BROKER_BASE must be https:// or a loopback http:// URL")
    return base


def read_access_file(path):
    """(client_id, client_secret) from a JSON file {"client_id","client_secret"} or from
    KEY=value lines (CRED_BROKER_CF_ACCESS_ID=..., CRED_BROKER_CF_ACCESS_SECRET=...; also
    `export KEY=...` and PowerShell `$env:KEY = "..."`)."""
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    try:
        d = json.loads(text)
        return d["client_id"], d["client_secret"]
    except ValueError:
        pass
    kv = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for prefix in ("export ", "$env:"):
            if line.startswith(prefix):
                line = line[len(prefix):]
        k, sep, v = line.partition("=")
        if sep:
            kv[k.strip()] = v.strip().strip("\"'")
    return kv["CRED_BROKER_CF_ACCESS_ID"], kv["CRED_BROKER_CF_ACCESS_SECRET"]


def broker_headers(base):
    h = {"Content-Type": "application/json", "User-Agent": UA}
    if base.startswith("https://"):
        cid = os.environ.get("CRED_BROKER_CF_ACCESS_ID")
        csec = os.environ.get("CRED_BROKER_CF_ACCESS_SECRET")
        if cid and csec:  # cloud agents: set as environment secrets
            d = {"client_id": cid, "client_secret": csec}
        else:
            path = os.path.expanduser(os.environ.get(
                "CRED_BROKER_CF_ACCESS_FILE", "~/.config/cred-broker/cf-access.json"))
            try:
                cid, csec = read_access_file(path)
                d = {"client_id": cid, "client_secret": csec}
            except (OSError, ValueError, KeyError):
                sys.exit("error: remote broker needs CRED_BROKER_CF_ACCESS_ID/_SECRET or %s"
                         " (ask the user)" % path)
        h["CF-Access-Client-Id"] = d["client_id"].strip()
        h["CF-Access-Client-Secret"] = d["client_secret"].strip()
    return h


def via_broker(method, path, body=None):
    """Returns (upstream_status, upstream_body). Exits on a broker-side failure."""
    base = broker_base()
    upstream_headers = {
        "Authorization": "Bearer {{bws:mail_relay_token}}",
        "CF-Access-Client-Id": "{{bws:mail_relay_cf_id}}",
        "CF-Access-Client-Secret": "{{bws:mail_relay_cf_secret}}",
        "User-Agent": UA,
        "Accept": "application/json",
    }
    if body is not None:
        upstream_headers["Content-Type"] = "application/json"
    envelope = {"method": method, "url": RELAY + path, "headers": upstream_headers,
                "body": None if body is None else json.dumps(body)}
    req = urllib.request.Request(base + "/proxy", data=json.dumps(envelope).encode(),
                                 headers=broker_headers(base), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            resp = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        try:
            detail = json.loads(detail).get("error", detail)
        except ValueError:
            if "Cloudflare Access" in detail:
                detail = "Cloudflare Access refused the broker service token (wrong or expired)"
        sys.exit("failed: broker refused (HTTP %d): %s" % (e.code, detail))
    except urllib.error.URLError as e:
        sys.exit("failed: broker unreachable at %s (%s)" % (base, e.reason))
    return resp["status"], resp["body"]


def main():
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to a legacy code page
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser()
    p.add_argument("--subject")
    p.add_argument("--text-file", help="plain-text body (default: stdin)")
    p.add_argument("--html-file", help="optional HTML version of the same content")
    p.add_argument("--check", action="store_true", help="GET /healthz only; send nothing")
    a = p.parse_args()

    if a.check:
        status, text = via_broker("GET", "/healthz")
        print("relay HTTP %d: %s" % (status, text.strip()))
        sys.exit(0 if status == 200 else 1)

    if not a.subject:
        p.error("--subject is required")
    if a.text_file:
        text = open(a.text_file, encoding="utf-8").read()
    else:  # bytes, so a Windows console code page cannot garble UTF-8 input
        text = sys.stdin.buffer.read().decode("utf-8", "replace")
    body = {"subject": a.subject, "text": text}
    if a.html_file:
        body["html"] = open(a.html_file, encoding="utf-8").read()

    status, text = via_broker("POST", "/send", body)
    if 200 <= status < 300:  # relay answers 202 Accepted
        print("sent:", text.strip())
    else:
        sys.exit("failed: HTTP %d %s" % (status, text.strip()[:300]))


if __name__ == "__main__":
    main()
