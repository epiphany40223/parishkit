"""In the portal's container: open its pages as Caddy would pass them on, some at
the same time. Without Django, so that it takes little memory itself."""

import http.client
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PAGES = ["/", "/runs/", "/logs/", "/audit/", "/credentials/", "/settings/jobs/"]
PAGES += ["/modules/measure-first/", "/modules/measure-first/?tab=schedule"]
SESSION = Path("/parishkit/sync/measure-session").read_text()
HEADERS = {
    "Host": "sync.example.org",
    "X-Forwarded-Proto": "https",
    "X-Forwarded-Host": "sync.example.org",
    "X-Forwarded-For": "192.0.2.10",
    "Cookie": f"pk_sync_session={SESSION}",
}


def opened(page: str) -> int:
    """Its status."""
    connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=30)
    connection.request("GET", page, headers=HEADERS)
    answer = connection.getresponse()
    answer.read()
    connection.close()
    return answer.status


def ready() -> bool:
    """Whether the portal answers, within two minutes."""
    for _ in range(120):
        try:
            opened("/health")
            return True
        except OSError:
            time.sleep(1)
    return False


if not ready():
    sys.exit("The portal doesn't answer.")
asked = PAGES * int(sys.argv[1])
with ThreadPoolExecutor(4) as pool:
    found = list(zip(asked, pool.map(opened, asked), strict=True))
bad = sorted({each for each in found if each[1] != 200})
if bad:
    sys.exit(f"Not well: {bad}")
print(f"{len(found)} pages, all well")
