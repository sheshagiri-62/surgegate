"""Warm the demo load-test token issuer before a k6 run (Day 11).

API Gateway fetches the issuer's JWKS from many authorizer hosts at once at the join burst;
cold issuer Lambdas (~160 ms init + SSM) were too slow and ~3% of joins got 401 "JWKS
communication error" (30 Nov, 1 Dec). Real Cognito has no such path. N parallel GETs leave N
warm instances for the next ~5-15 minutes.

    python tests/dr/prewarm_issuer.py [N]
"""

import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

out = json.loads((Path(__file__).resolve().parents[1] / "load" / ".demo-out.json").read_text())
url = out["loadtest_issuer"]["value"] + "/.well-known/jwks.json"
n = int(sys.argv[1]) if len(sys.argv) > 1 else 400


def get(_):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:  # noqa: S310 - our own issuer URL
            return r.status
    except Exception as exc:  # noqa: BLE001
        return type(exc).__name__


with ThreadPoolExecutor(max_workers=n) as pool:
    results = list(pool.map(get, range(n)))
print({k: results.count(k) for k in set(results)})
