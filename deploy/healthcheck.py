"""Container liveness check: retain the configured Host without using external DNS."""
import json
import os
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def main():
    base_url = os.environ["SITE_BASE_URL"]
    host = urlsplit(base_url).netloc
    if not host:
        raise SystemExit("SITE_BASE_URL has no hostname")
    request = Request("http://127.0.0.1:8767/api/health", headers={"Host": host})
    with urlopen(request, timeout=4) as response:
        result = json.load(response)
    if result.get("ok") is not True or result.get("app") != "zhiju-website":
        raise SystemExit("Website health response was not valid")


if __name__ == "__main__":
    main()
