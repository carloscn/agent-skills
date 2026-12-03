#!/usr/bin/env python3
"""Call external HTTPS APIs through cred-broker without holding any token.

  broker.py catalog
  broker.py call <METHOD> <URL> <POLICY_KEY> [options]

Options for `call`:
  --scheme <S>      Authorization scheme before the placeholder (default: Bearer; "" for raw)
  --header <H>      Header the placeholder goes into (default: Authorization)
  -H 'Name: value'  Extra header (repeatable); values may hold placeholders,
                    e.g. -H 'CF-Access-Client-Id: {{bws:mail_relay_cf_id}}'
  --data <JSON>     Request body string (only if the policy allows the method)
  --raw             Print the broker's full JSON envelope instead of the body

Broker: CRED_BROKER_BASE, default http://127.0.0.1:18443, or https://broker-vpsde.mltz.tech
when CRED_BROKER_CF_ACCESS_ID is set (cloud sandboxes have no local broker). For an https
broker the Cloudflare Access service token comes from CRED_BROKER_CF_ACCESS_ID +
CRED_BROKER_CF_ACCESS_SECRET, else from CRED_BROKER_CF_ACCESS_FILE (default
~/.config/cred-broker/cf-access.json; JSON {"client_id","client_secret"} or the two variables as
KEY=value lines). It only admits you to the broker; upstream secrets stay
on the broker. Nothing secret is put in argv or printed.

Output: upstream body on stdout; "upstream <status>" on stderr.
Exit:   0 upstream 2xx/3xx, 3 upstream 4xx/5xx, 4 broker refused (400/401/403/502), 1 other.

Needs only Python 3.8+ (standard library); works on Linux, macOS and Windows.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

UA = "cred-broker-agent/1"  # Cloudflare's Browser Integrity Check rejects default agents.
REMOTE = "https://broker-vpsde.mltz.tech"
LOCAL = "http://127.0.0.1:18443"


def die(msg, code=1):
    print(msg, file=sys.stderr)
    sys.exit(code)


def broker_base():
    default = REMOTE if os.environ.get("CRED_BROKER_CF_ACCESS_ID") else LOCAL
    base = (os.environ.get("CRED_BROKER_BASE") or default).rstrip("/")
    if not (base.startswith("https://")
            or base.startswith(("http://127.0.0.1:", "http://localhost:"))):
        die("CRED_BROKER_BASE must be https:// or a loopback http:// URL")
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
    h = {"User-Agent": UA, "Accept": "application/json"}
    if base.startswith("https://"):
        cid = os.environ.get("CRED_BROKER_CF_ACCESS_ID")
        csec = os.environ.get("CRED_BROKER_CF_ACCESS_SECRET")
        if not (cid and csec):
            path = os.path.expanduser(os.environ.get(
                "CRED_BROKER_CF_ACCESS_FILE",
                os.path.join("~", ".config", "cred-broker", "cf-access.json")))
            try:
                cid, csec = read_access_file(path)
            except (OSError, ValueError, KeyError):
                die("remote broker needs CRED_BROKER_CF_ACCESS_ID/_SECRET or %s (ask the human)"
                    % path)
        h["CF-Access-Client-Id"] = cid.strip()
        h["CF-Access-Client-Secret"] = csec.strip()
    return h


def request(path, payload=None, timeout=60):
    """Returns (http_status, parsed_json_or_None, raw_text)."""
    base = broker_base()
    headers = broker_headers(base)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, text = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        die("broker unreachable at %s (%s)" % (base, e.reason))
    except OSError as e:  # timeouts, resets
        die("broker unreachable at %s (%s)" % (base, e))
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    # The broker's own refusals carry {"error": ...}. Anything else that is 4xx/5xx came from
    # Cloudflare in front of it (Access answers JSON with "aud"/"ray_id", or an HTML page).
    if status >= 400 and not (isinstance(doc, dict) and "error" in doc):
        if status in (401, 403) and (
                "Cloudflare Access" in text or (isinstance(doc, dict) and "aud" in doc)):
            die("broker refused (%d): Cloudflare Access rejected the service token "
                "(missing, wrong or expired)" % status, 4)
        die("broker HTTP %d (not from the broker; tunnel or broker down?): %s"
            % (status, text[:200]), 4 if status in (401, 403, 502) else 1)
    return status, doc, text


def cmd_catalog():
    status, doc, text = request("/catalog", timeout=20)
    if doc is None:
        die("broker did not answer with JSON (HTTP %d): %s" % (status, text[:200]))
    if "error" in doc:
        die("broker refused (%d): %s" % (status, doc["error"]), 4)
    secrets = doc.get("secrets", [])
    if not secrets:
        die("catalog is empty: ask the human to add an allowlist entry and run "
            "`cred-broker init`", 4)
    for s in secrets:
        print("{:<20} {:<12} hosts={} paths={} headers={}".format(
            s["policy_key"], ",".join(s["allowed_methods"]), ",".join(s["allowed_hosts"]),
            ",".join(s["allowed_path_prefixes"]), ",".join(s["inject_headers"])))


def cmd_call(a):
    value = "{{bws:%s}}" % a.key
    if a.scheme:
        value = a.scheme + " " + value
    headers = {a.header: value, "Accept": "application/json"}
    for h in a.extra or []:
        name, sep, v = h.partition(":")
        if not sep or not name.strip():
            die("-H needs 'Name: value', got %r" % h)
        headers[name.strip()] = v.strip()
    if a.data is not None:
        headers.setdefault("Content-Type", "application/json")
    envelope = {"method": a.method.upper(), "url": a.url, "headers": headers, "body": a.data}
    status, r, text = request("/proxy", envelope)
    if r is None:
        die("broker HTTP %d: %s" % (status, text[:300]))
    if "error" in r:
        die("broker refused (%d): %s" % (status, r["error"]), 4)
    if a.raw:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(r["body"])
    print("upstream %s" % r["status"], file=sys.stderr)
    sys.exit(0 if r["status"] < 400 else 3)


def main():
    # Windows consoles default to a legacy code page; API bodies are UTF-8.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="broker.py", description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=__doc__.split("\n\n", 1)[1])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("catalog", help="list allowed policy keys")
    c = sub.add_parser("call", help="call an upstream API through the broker")
    c.add_argument("method")
    c.add_argument("url")
    c.add_argument("key", metavar="POLICY_KEY")
    c.add_argument("--scheme", default="Bearer")
    c.add_argument("--header", default="Authorization")
    c.add_argument("-H", dest="extra", action="append", metavar="'Name: value'")
    c.add_argument("--data")
    c.add_argument("--raw", action="store_true")
    a = p.parse_args()
    if a.cmd == "catalog":
        cmd_catalog()
    else:
        cmd_call(a)


if __name__ == "__main__":
    main()
