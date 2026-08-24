#!/usr/bin/env python3
"""
Register npmHound's custom node icons with a BloodHound instance.

Optional convenience script. You can do the same thing with no code at all
via BloodHound's built-in API Explorer, which is already authenticated by
your browser session - see the README.

No credentials are stored in this file. Pass the token at runtime.

Usage:
    python3 upload_icons.py --token "<JWT>"
    python3 upload_icons.py --token "<JWT>" --url http://127.0.0.1:8080
    python3 upload_icons.py --token "<JWT>" --update     # if icons already exist

Get a bearer token from the browser devtools Network tab while logged in to
BloodHound: any /api/v2/ request carries an "Authorization: Bearer ..." header.
Treat it like a password. It expires on its own.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8080"
ICON_FILE = "npm-customnodes.json"


def send(url, token, payload, method):
    request = urllib.request.Request(
        f"{url.rstrip('/')}/api/v2/custom-nodes",
        data=json.dumps(payload).encode("utf-8"),
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Prefer": "wait=30",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        print(f"Could not reach {url}: {exc.reason}", file=sys.stderr)
        print("Is BloodHound running, and is the URL right?", file=sys.stderr)
        return None, None


def main():
    parser = argparse.ArgumentParser(
        description="Register npmHound custom node icons with BloodHound")
    parser.add_argument("--token", required=True,
                        help="BloodHound JWT bearer token")
    parser.add_argument("--url", default=DEFAULT_URL,
                        help=f"BloodHound base URL (default: {DEFAULT_URL})")
    parser.add_argument("--file", default=ICON_FILE,
                        help=f"icon definition file (default: {ICON_FILE})")
    parser.add_argument("--update", action="store_true",
                        help="use PUT to overwrite icons that already exist")
    args = parser.parse_args()

    if not os.path.exists(args.file):
        print(f"Icon file not found: {args.file}", file=sys.stderr)
        return 1

    with open(args.file, "r", encoding="utf-8") as handle:
        payload = json.load(handle)

    kinds = ", ".join(sorted(payload.get("custom_types", {})))
    print(f"Registering icons for: {kinds}")

    method = "PUT" if args.update else "POST"
    status, body = send(args.url, args.token, payload, method)
    if status is None:
        return 1

    print(f"HTTP {status}")
    if status in (200, 201):
        print("Done. Reload the Explore view to see the new icons.")
        return 0
    if status == 409:
        print("These node kinds already have icons. Re-run with --update.")
        return 1
    if status in (401, 403):
        print("Token rejected or expired. Grab a fresh one and try again.")
        return 1
    print(body[:500])
    return 1


if __name__ == "__main__":
    sys.exit(main())
