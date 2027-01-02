"""In a container of its own, before the portal starts: an empty Sync that is set
up and signed in, with the jobs of one scenario in line. So nothing of this is in
what is measured."""

import os
import sys
import time
from pathlib import Path

from parishkit.sync import runtime

JOBS = {
    "idle": [],
    "one": ["first"],
    "two": ["first", "second"],
    "three": ["first", "second", "third"],
    "greedy": ["greedy"],
}

scenario = sys.argv[1]
os.environ["DJANGO_SETTINGS_MODULE"] = "parishkit.sync.settings.production"
runtime.install(runtime.load())

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.test import Client  # noqa: E402
from django.utils import timezone  # noqa: E402

from parishkit.sync import logbook  # noqa: E402
from parishkit.sync.accounts.models import (  # noqa: E402
    AllowlistEntry,
    IdentityProvider,
)
from parishkit.sync.core.models import CoreSettings  # noqa: E402
from parishkit.sync.jobs import queue  # noqa: E402
from parishkit.sync.jobs.graph import JobKey  # noqa: E402
from parishkit.sync.modules import registry  # noqa: E402
from parishkit.sync.modules.models import ModuleState  # noqa: E402

ME = "admin@example.org"
IdentityProvider.configure("google", "measure.apps.googleusercontent.com")
core = CoreSettings.load()
core.timezone = "America/New_York"
core.concurrent_runs = max(1, min(3, len(JOBS[scenario])))
core.save()
core.finish_setup()

user = get_user_model().objects.create(username="measure")
AllowlistEntry.objects.create(
    address=ME, issuer="https://accounts.google.com", subject="measure", user=user
)
client = Client()
client.force_login(user, backend="parishkit.sync.accounts.backends.AllowlistBackend")
session = client.session
session["sync_signed_in_at"] = session["sync_active_at"] = time.time()
session.save()
# Of an installation that exists for some minutes, without a network.
Path("/parishkit/sync/measure-session").write_text(session.session_key)

# Only these, so that no other job falls due by itself meanwhile.
used = {f"measure-{name}" for name in ["download", *JOBS[scenario]]}
for manifest in registry.all():
    ModuleState.objects.update_or_create(
        module=manifest.name, defaults={"enabled": manifest.name in used}
    )
for name in JOBS[scenario]:
    queue.run_now(JobKey(f"measure-{name}", "sync"), ME, timezone.now())
logbook.flush()
print(f"prepared {scenario}: {len(JOBS[scenario])} in line")
