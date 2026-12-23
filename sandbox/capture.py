"""Capture real HTTP/DB probe results from the isolated local lab. No fault injection occurs here."""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def now():
    return datetime.now(timezone.utc).isoformat()


def probe(path):
    start = time.perf_counter()
    ts = now()
    try:
        with urlopen("http://127.0.0.1:8081" + path, timeout=4) as response:
            status = response.status
            body = json.load(response)
    except HTTPError as error:
        status = error.code
        try:
            body = json.loads(error.read())
        except (ValueError, OSError):
            body = {}
    except (URLError, TimeoutError, ValueError):
        # Do not infer database failure from inability to contact the checkout API itself.
        return ts, None, time.perf_counter() - start, {}
    return ts, status, time.perf_counter() - start, body


def capture(samples, interval):
    window_start = now()
    db, errors, logs = [], [], []
    for i in range(samples):
        ts, status, _, body = probe("/db-health")
        if status == 200 and body.get("ok") is True:
            db.append({"ts": ts, "value": 1})
        elif status == 503 and str(body.get("message", "")).startswith("orders-db unavailable"):
            db.append({"ts": ts, "value": 0})
        ts, status, _, body = probe("/checkout")
        if status is not None:
            errors.append({"ts": ts, "value": int(status >= 500)})
            if status >= 500:
                logs.append({"ts": ts, "service": "checkout-service", "level": "ERROR",
                             "message": str(body.get("message", f"HTTP {status}"))[:300]})
        print(f"Sample {i + 1}/{samples} | checkout HTTP {status} | DB {db[-1]['value'] if db else 'unknown'}", flush=True)
        if i == 19:
            print("Baseline collected. You may now stop ONLY the lab's postgres service in your other terminal.", flush=True)
        if i + 1 < samples:
            time.sleep(interval)
    if min(len(db), len(errors)) < 18:
        raise RuntimeError("Insufficient observations: keep the checkout API running throughout the capture")
    return {"window_start": window_start, "reported_at": now(),
            "metrics": [{"service": "checkout-service", "name": "http.error_rate", "unit": "ratio", "points": errors},
                        {"service": "orders-db", "name": "db.available", "unit": "ratio", "points": db}],
            "logs": logs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=40)
    parser.add_argument("--interval", type=float, default=2)
    parser.add_argument("--output", type=Path, default=Path("sandbox-capture.json"))
    args = parser.parse_args()
    if not 24 <= args.samples <= 2000 or not 0 < args.interval <= 30:
        parser.error("use 24–2000 samples and interval > 0 and <= 30 seconds")
    args.output.write_text(json.dumps(capture(args.samples, args.interval), indent=2))
    print(f"Wrote {args.output}. Upload it in Environments.")


if __name__ == "__main__":
    main()
