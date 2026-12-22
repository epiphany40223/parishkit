"""The deployment YAML that Stewardship's installer writes, read by the
site's own parser and by provisioning (#3668).

The host tools' tests may not load that code, since it loads the database's
driver, and nothing here may load the host tools. So the two meet in the
fixture: ``host/test_install_setup.py`` holds it to what the installer
writes, for names and a root that YAML could read as something else.
"""

import json
from pathlib import Path

import pytest

from parishkit.stewardship.deployment import DeploymentProfile, load_deployment
from parishkit.stewardship.deployment_documents import deployment_document
from parishkit.stewardship.runtime_paths import PROVISIONING_RECORD
from parishkit.stewardship.runtime_provisioning import provision_runtime

YAMLS = Path(__file__).parent / "fixtures/installer-deployment-yaml.json"
CASES = json.loads(YAMLS.read_text(encoding="utf-8"))
SITE = "stewardship.example.org"
IMAGE = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "a" * 64


@pytest.mark.parametrize("name", CASES)
def test_the_sites_parser_reads_the_answers_back(tmp_path, name):
    path = tmp_path / "deployment.yaml"
    path.write_text(CASES[name], encoding="utf-8")
    found = load_deployment(path, environ={})
    root = "/opt/parishkit" if name == SITE else "/srv/0x1f/1e3/-.a_b"
    assert found.profile is DeploymentProfile.PRODUCTION
    assert found.public_origin == f"https://{name}"
    assert str(found.paths.root) == root
    # Everything else is as the site has it when nobody says otherwise.
    least = {"profile": "production", "public_origin": f"https://{name}"}
    least = {"deployment": {**least, "paths": {"root": root}}}
    expected = load_deployment(document=least, environ={})
    assert deployment_document(found) == deployment_document(expected)


def test_provisioning_takes_it_and_records_what_the_installer_reads(tmp_path):
    root = tmp_path.resolve() / "runtime"
    path = tmp_path / "deployment.yaml"
    path.write_text(CASES[SITE].replace("/opt/parishkit", str(root)), encoding="utf-8")
    provision_runtime(load_deployment(path, environ={}), image=IMAGE)
    record = json.loads((root / PROVISIONING_RECORD).read_bytes())
    site = record["deployment"]["deployment"]
    assert (site["public_origin"], site["paths"]["root"], record["image"]) == (
        f"https://{SITE}",
        str(root),
        IMAGE,
    )
    # The static tree is there and empty, so ``collect-static`` replaces it.
    assert list((root / "cache/static").iterdir()) == []
