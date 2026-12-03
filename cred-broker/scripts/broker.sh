#!/usr/bin/env bash
# Call external HTTPS APIs through the local cred-broker without holding any token.
#
#   broker.sh catalog
#   broker.sh call <METHOD> <URL> <POLICY_KEY> [options]
#
# Options for `call`:
#   --scheme <S>      Authorization scheme before the placeholder (default: Bearer; "" for raw)
#   --header <H>      Header the placeholder goes into (default: Authorization)
#   -H 'Name: value'  Extra non-secret header (repeatable)
#   --data <JSON>     Request body string (only if the policy allows the method)
#   --raw             Print the broker's full JSON envelope instead of the body
#
# Placeholders may also go in -H values, e.g. -H 'CF-Access-Client-Id: {{bws:mail_relay_cf_id}}'.
#
# Remote broker: CRED_BROKER_BASE=https://broker-vpsde.mltz.tech. The Cloudflare Access service
# token comes from CRED_BROKER_CF_ACCESS_ID + CRED_BROKER_CF_ACCESS_SECRET (cloud agents), else
# from CRED_BROKER_CF_ACCESS_FILE (default ~/.config/cred-broker/cf-access.json,
# {"client_id","client_secret"}). It is passed to curl through a config on a file descriptor,
# never in argv. That token only admits you to the broker; upstream secrets stay on the broker.
#
# Output: upstream body on stdout; "upstream <status>" on stderr.
# Exit:   0 upstream 2xx/3xx, 3 upstream 4xx/5xx, 4 broker refused (400/403/502), 1 other.
#
# Needs: curl, python3. Never needs bws, pass or any token.
set -euo pipefail

# Cloud sandboxes have no local broker: Access credentials in the env imply the remote one.
if [ -n "${CRED_BROKER_CF_ACCESS_ID:-}" ]; then _default=https://broker-vpsde.mltz.tech; else _default=http://127.0.0.1:18443; fi
BROKER="${CRED_BROKER_BASE:-$_default}"
BROKER="${BROKER%/}"
ACCESS_FILE="${CRED_BROKER_CF_ACCESS_FILE:-$HOME/.config/cred-broker/cf-access.json}"

# curl to the broker; for an https broker, add the Access service-token headers.
bcurl() {
  case "$BROKER" in
    https://*)
      if [ -z "${CRED_BROKER_CF_ACCESS_ID:-}" ] || [ -z "${CRED_BROKER_CF_ACCESS_SECRET:-}" ]; then
        [ -r "$ACCESS_FILE" ] || { echo "remote broker needs CRED_BROKER_CF_ACCESS_ID/_SECRET or $ACCESS_FILE (ask the human)" >&2; exit 1; }
      fi
      curl -K <(python3 - "$ACCESS_FILE" <<'PY'
import json, os, sys
i, s = os.environ.get("CRED_BROKER_CF_ACCESS_ID"), os.environ.get("CRED_BROKER_CF_ACCESS_SECRET")
d = {"client_id": i, "client_secret": s} if i and s else json.load(open(sys.argv[1]))
q = lambda v: '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'
print("header = " + q("CF-Access-Client-Id: " + d["client_id"]))
print("header = " + q("CF-Access-Client-Secret: " + d["client_secret"]))
PY
) -A cred-broker-agent/1 "$@" ;;
    http://127.0.0.1:*|http://localhost:*) curl "$@" ;;
    *) echo "CRED_BROKER_BASE must be https:// or a loopback http:// URL" >&2; exit 1 ;;
  esac
}

usage() { sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

cmd="${1:-}"; [ -n "$cmd" ] || usage 1; shift

case "$cmd" in
  -h|--help) usage 0 ;;
  catalog)
    bcurl -sS -m 20 "$BROKER/catalog" | python3 -c '
import json, sys
try:
    doc = json.load(sys.stdin)
except ValueError:
    print("broker did not answer with JSON (Access refused? broker down?)", file=sys.stderr); sys.exit(1)
if "error" in doc:
    print("broker refused: %s" % doc["error"], file=sys.stderr); sys.exit(4)
secrets = doc.get("secrets", [])
if not secrets:
    print("catalog is empty: ask the human to add an allowlist entry and run `cred-broker init`", file=sys.stderr)
    sys.exit(4)
for s in secrets:
    print("{policy_key:<20} {methods:<12} hosts={hosts} paths={paths} headers={hdrs}".format(
        policy_key=s["policy_key"], methods=",".join(s["allowed_methods"]),
        hosts=",".join(s["allowed_hosts"]), paths=",".join(s["allowed_path_prefixes"]),
        hdrs=",".join(s["inject_headers"])))
'
    ;;
  call)
    [ $# -ge 3 ] || usage 1
    method="$1" url="$2" key="$3"; shift 3
    scheme="Bearer" header="Authorization" data="" raw=0
    extra=()
    while [ $# -gt 0 ]; do
      case "$1" in
        --scheme) scheme="$2"; shift 2 ;;
        --header) header="$2"; shift 2 ;;
        -H) extra+=("$2"); shift 2 ;;
        --data) data="$2"; shift 2 ;;
        --raw) raw=1; shift ;;
        *) echo "unknown option: $1" >&2; usage 1 ;;
      esac
    done
    payload=$(METHOD="$method" URL="$url" KEY="$key" SCHEME="$scheme" HEADER="$header" \
      DATA="$data" python3 -c '
import json, os, sys
e = os.environ
value = "{{bws:%s}}" % e["KEY"]
if e["SCHEME"]:
    value = e["SCHEME"] + " " + value
headers = {e["HEADER"]: value, "Accept": "application/json"}
for h in sys.argv[1:]:
    name, _, v = h.partition(":")
    headers[name.strip()] = v.strip()
body = e["DATA"] or None
if body is not None:
    headers.setdefault("Content-Type", "application/json")
print(json.dumps({"method": e["METHOD"], "url": e["URL"], "headers": headers, "body": body}))
' "${extra[@]+"${extra[@]}"}")
    resp=$(bcurl -sS -m 60 -X POST "$BROKER/proxy" -H 'Content-Type: application/json' \
      -d "$payload" -w '\n%{http_code}')
    RAW="$raw" python3 -c '
import json, os, sys
text, _, code = sys.stdin.read().rstrip("\n").rpartition("\n")
try:
    r = json.loads(text)
except ValueError:
    print(f"broker HTTP {code}: {text[:300]}", file=sys.stderr); sys.exit(1)
if "error" in r:
    print("broker refused (%s): %s" % (code, r["error"]), file=sys.stderr); sys.exit(4)
if os.environ["RAW"] == "1":
    print(json.dumps(r, ensure_ascii=False, indent=2))
else:
    print(r["body"])
print("upstream %s" % r["status"], file=sys.stderr)
sys.exit(0 if r["status"] < 400 else 3)
' <<<"$resp"
    ;;
  *) usage 1 ;;
esac
