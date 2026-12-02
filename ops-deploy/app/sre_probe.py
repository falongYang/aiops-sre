"""Submit one authenticated HTTP probe observation to the SRE pilot."""
import argparse
import http.cookiejar
import json
import os
import time
import uuid
from urllib.error import URLError
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen


def authenticated_client(base):
    opener = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def post(path, payload):
        request = Request(base.rstrip("/") + path, json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"})
        with opener.open(request, timeout=15) as response:
            return json.load(response)

    post("/api/login", {"username": os.environ.get("OPS_SRE_USER", "admin"),
                        "password": os.environ["OPS_SRE_PASSWORD"]})
    return post


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--latency-ms", type=float, default=500)
    args = parser.parse_args()
    post = authenticated_client(args.platform)
    start = time.monotonic()
    try:
        with urlopen(args.url, timeout=5) as response:
            good = 200 <= response.status < 300
    except (URLError, TimeoutError):
        good = False
    elapsed = (time.monotonic() - start) * 1000
    event = {"service": args.service, "source": "http-probe", "event_id": uuid.uuid4().hex,
             "ts": time.time(), "total": 1}
    for sli, passed in (("availability", good), ("latency", good and elapsed <= args.latency_ms)):
        post("/api/ext/sre/pilot/sample", dict(event, event_id=event["event_id"] + "-" + sli,
                                               sli=sli, good=int(passed)))
    print(json.dumps({"service": args.service, "passed": good, "elapsed_ms": round(elapsed, 2)}))


if __name__ == "__main__":
    main()
