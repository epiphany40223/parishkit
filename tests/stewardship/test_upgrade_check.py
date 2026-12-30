"""The upgrade no-op query covers every login and refuses unclear input (#162).

The query's behavior against a real database is proven in
test_database_provisioning_container; these tests pin its rendering and the
command's refusals without a database.
"""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from parishkit.stewardship import upgrade_check
from parishkit.stewardship.backup_sealing import parse_public_key
from parishkit.stewardship.cli import main
from parishkit.stewardship.deployment import load_deployment
from parishkit.stewardship.deployment_documents import deployment_document
from parishkit.stewardship.runtime_identities import database_identities
from parishkit.stewardship.runtime_paths import RuntimeLayout

from .backup_keys import OLD_STORED_KEY, private_key, private_pem, public_pem
from .rights_only_release import (
    ADDED,
    FUNCTION,
    FUNCTION_ADDED,
    FUNCTION_HELD,
    FUNCTION_LOGIN,
    FUNCTION_REVOKE,
    REVOKE,
)
from .test_runtime_topology import configuration_at


def rsa_public_pem():
    """A throwaway RSA public key, which the unreleased design admitted."""
    return (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )


def install_key(configuration, text):
    """Write ``text`` as the deployment's backup_data file (#2548)."""
    path = RuntimeLayout(configuration).credential("backup_data")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_literals_are_quoted_and_empty_arrays_stay_typed():
    """Code-owned names still pass through SQL quoting."""
    assert upgrade_check.literal("a'b") == "'a''b'"
    assert upgrade_check.text_array([]) == "ARRAY[]::text[]"
    assert upgrade_check.text_array(["x", "y"]) == "ARRAY['x','y']::text[]"


def test_the_runbook_takes_back_the_rights_that_the_database_test_does():
    """The runbook's SQL for the operator is the tested one, for a column
    (#4342) and, once its form is filled in, for a function (#4403). The form
    is that of the recorded rights' lines."""
    runbook = (
        Path(__file__).resolve().parents[2]
        / "docs/guides/stewardship-deployment-runbook.md"
    ).read_text()
    section = runbook.split("\n### When a release added only rights\n")[1]
    section = section.split("\n### ")[0]

    def form(text):
        """``text`` about the tested function as the runbook gives it."""
        return text.replace(FUNCTION, "NAME(TYPES)").replace(FUNCTION_LOGIN, "LOGIN")

    given = [line.split(' -c "')[1] for line in section.splitlines() if ' -c "' in line]
    expected = (REVOKE, form(FUNCTION_REVOKE), form(FUNCTION_HELD))
    assert given == [f'{sql}"' for sql in expected]
    assert f"\n     +{ADDED}\n     +{form(FUNCTION_ADDED)}\n" in section
    recorded = Path(__file__).with_name("fixtures") / "runtime-grants.txt"
    assert {ADDED, FUNCTION_ADDED} <= set(recorded.read_text().splitlines())


def test_the_query_names_every_login_and_migration(tmp_path):
    """No foundation login or shipped migration is left out of the proof."""
    deployment = uuid4()
    query = upgrade_check.upgrade_noop_query(configuration_at(tmp_path), deployment)
    assert query.startswith("SELECT coalesce(")
    assert f"'parishkit-stewardship:{deployment}'" in query
    for _, login, _, _ in database_identities():
        assert f"r.rolname='{login}'" in query, login
    for app, name in upgrade_check.disk_migrations():
        assert f"'{name}'" in query and f"'{app}'" in query
    # The writer guard is compared by this release's function body digest.
    assert upgrade_check._writer_guard_digest() in query


def test_every_runtime_login_must_show_no_isolation_drift(tmp_path):
    """The upgrade refuses what every service's admission would (#389 L7).

    The migration login, which owns the schema, is exempt from the ownership
    check only: a member of the schema owner is still refused.
    """
    from parishkit.stewardship.database_provisioning import (
        ISOLATION_DRIFT,
        OWNERSHIP,
    )

    query = upgrade_check.upgrade_noop_query(configuration_at(tmp_path), uuid4())
    logins = len(database_identities())
    for name, check in ISOLATION_DRIFT.items():
        assert f"AND NOT {check} " in upgrade_check.role_matches(
            "pk_stewardship_web", "m", 1, reader=False
        )
        owner = upgrade_check.role_matches(
            "pk_stewardship_migration", "m", 1, reader=False, exempt={OWNERSHIP}
        )
        assert (check in owner) is (name != OWNERSHIP)
        expected = logins - 1 if name == OWNERSHIP else logins
        assert query.count(f"AND NOT {check} ") == expected, name


def test_the_backup_login_must_hold_no_excess_authority(tmp_path):
    """The upgrade refuses what the backup admission's excess check refuses.

    Rendered for the backup login's name, with no allowed definer routine
    and the backup's sequence privileges, and for that login alone.
    """
    from parishkit.stewardship.database_provisioning import (
        BACKUP_SEQUENCES,
        excess_authority_checks,
    )

    login = "pk_stewardship_backup_worker"
    checks = excess_authority_checks(
        f"'{login}'", "ARRAY[]::text[]", f"'{BACKUP_SEQUENCES}'"
    )
    reader = upgrade_check.no_excess(login, {}, {}, reader=True)
    writer = upgrade_check.no_excess("pk_stewardship_web", {}, {}, reader=False)
    query = upgrade_check.upgrade_noop_query(configuration_at(tmp_path), uuid4())
    assert "has_function_privilege" not in writer
    for name, check in checks.items():
        assert f"AND NOT {check}" in reader, name
        assert query.count(f"AND NOT {check}") == 1, name


def test_every_login_is_asked_for_what_its_start_demands(tmp_path):
    """#4345: a function too many or too few, a sequence, CREATE or TEMP.

    The backup login gets no function, and its excess check already refuses
    all but TEMP; the migration login owns the schema and is left out.
    """
    from parishkit.stewardship.database_provisioning import (
        SEQUENCES,
        excess_authority_checks,
        temporary_authority,
    )
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.runtime_grants import runtime_functions

    query = upgrade_check.upgrade_noop_query(configuration_at(tmp_path), uuid4())
    assert not runtime_functions(ServiceRole.BACKUP_WORKER)
    left_out = {ServiceRole.MIGRATION, ServiceRole.BACKUP_WORKER}
    for _, login, role, target in database_identities():
        functions = runtime_functions(role, target=target)
        check = upgrade_check.authority_exact(login, functions)
        assert f"={len(functions)} AND NOT EXISTS(" in check
        # Once to count what is held, once to admit no other.
        for function in functions:
            assert check.count(f"'{function}'") == 2, function
        excess = excess_authority_checks(
            f"'{login}'",
            upgrade_check.text_array(sorted(functions)),
            f"'{SEQUENCES}'",
        )
        for name, refused in excess.items():
            assert f" AND NOT {refused}" in check, name
        assert query.count(check) == (role not in left_out), login
        temporary = f"(NOT {temporary_authority(f"'{login}'")})"
        assert query.count(temporary) == (role is not ServiceRole.MIGRATION), login


def test_no_look_alike_operator(tmp_path):
    """The upgrade refuses a foreign operator (#2166)."""
    query = upgrade_check.upgrade_noop_query(configuration_at(tmp_path), uuid4())
    assert query.count(upgrade_check.no_foreign_operators()) == 1
    assert "e.extname='pg_trgm'" in upgrade_check.no_foreign_operators()


def test_an_owning_inspection_login_answers_its_cause_first(tmp_path):
    """The cause (#2291) is coalesce's first argument, so it wins over t/f.

    The proof is one CASE answering the text t or f, which psql prints as
    it printed the boolean. Its behavior is proven in
    test_database_provisioning_container.
    """
    from parishkit.stewardship import inspect_login

    configuration = configuration_at(tmp_path)
    query = upgrade_check.upgrade_noop_query(configuration, uuid4())
    cause = inspect_login.ownership_cause()
    capacity = upgrade_check.capacity_cause(configuration)
    assert query.startswith(f"SELECT coalesce({cause},\n{capacity},\nCASE WHEN (")
    assert query.endswith(") THEN 't' ELSE 'f' END);\n")
    assert query.count(cause) == 1


def test_the_command_prints_the_query(tmp_path, capsys):
    """The CLI renders the same query from a deployment document."""
    configuration = configuration_at(tmp_path)
    install_key(configuration, public_pem(private_key()))
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps(deployment_document(configuration)))
    deployment = str(uuid4())
    argv = ["upgrade-check", "--config", str(path), "--confirm-deployment"]
    assert main([*argv, deployment]) == 0
    assert capsys.readouterr().out.startswith("SELECT coalesce(")


def test_the_command_refuses_unclear_input(tmp_path, capsys):
    """A missing configuration or a non-canonical UUID prints no query."""
    configuration = configuration_at(tmp_path)
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps(deployment_document(configuration)))
    deployment = str(uuid4())
    for argv in (
        ["upgrade-check", "--confirm-deployment", deployment],
        ["upgrade-check", "--config", str(path)],
        ["upgrade-check", "--config", str(path), "--confirm-deployment", "x"],
        [
            "upgrade-check",
            "--config",
            str(path),
            "--confirm-deployment",
            deployment.upper(),
        ],
    ):
        assert main(argv) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "run migration and grants" in captured.err


def test_a_missing_login_answers_f_rather_than_an_error(tmp_path):
    """Every login's privilege checks wait behind its pg_roles lookup (#235).

    has_table_privilege and its kind raise for an unknown role name, and
    PostgreSQL may evaluate AND terms in any order, so a login a release
    adds (the off-site uploader) is looked up first inside a CASE, which
    evaluates lazily: the answer is f, and the upgrade runs as a schema
    change.
    """
    query = upgrade_check.upgrade_noop_query(configuration_at(tmp_path), uuid4())
    for _, login, _, _ in database_identities():
        guard = (
            "CASE WHEN EXISTS(SELECT 1 FROM pg_roles WHERE "
            f"rolname={upgrade_check.literal(login)}) THEN ("
        )
        assert query.count(guard) == 1, login
        start = query.index(guard)
        # Every privilege function naming the login comes after its guard.
        first = query.find(f"privilege({upgrade_check.literal(login)},")
        assert first == -1 or first > start, login
        branch = query[start : query.index(" ELSE false END", start)]
        assert f"r.rolname={upgrade_check.literal(login)}" in branch
    assert "pk_stewardship_backup_uploader" in query


def test_the_cluster_login_limits_must_fit(tmp_path):
    """#2333: a drifted or crowded cluster answers f, so database-grants runs.

    The check is database-grants' own capacity rule in SQL: no
    non-superuser login without a limit, and the limits fit the ordinary
    slots with the operator's connections to spare. Its real answers are in
    the Docker provisioning test.
    """
    configuration = configuration_at(tmp_path)
    query = upgrade_check.upgrade_noop_query(configuration, uuid4())
    capacity = upgrade_check.connection_capacity(8)
    assert query.count(capacity) == 1
    assert "rolconnlimit<0" in capacity
    assert "superuser_reserved_connections" in capacity
    assert "reserved_connections')::int " in capacity
    assert capacity.endswith("+8<=current_setting('max_connections')::int")


def test_limits_the_server_cannot_honour_answer_the_grants_refusal(tmp_path):
    """#2333: the capacity cause is database-grants' own sentence and code.

    The scripted upgrade refuses on it in step 1, before anything stops.
    This release's logins count at its limits (their sum, 92), any other
    login at its catalog limit. Its real answers are in the Docker
    provisioning test.
    """
    from parishkit.stewardship import database_provisioning as provisioning

    configuration = configuration_at(tmp_path)
    cause = upgrade_check.capacity_cause(configuration)
    assert f"THEN {upgrade_check.literal(provisioning.UNLIMITED_REFUSAL)} " in cause
    assert "SELECT 92+(SELECT coalesce(sum(rolconnlimit),0)" in cause
    assert "rolname<>ALL(ARRAY[" in cause
    assert "'pk_stewardship_inspect'" in cause
    for name in ("total", "maximum", "room", "reserved", "operator"):
        assert "{" + name + "}" not in cause
        assert f"'||c.{name}||'" in cause
    assert "(connection_budget_exceeded); raise max_connections" in cause
    assert " AS operator) t) c)" in cause and ",8 AS operator" in cause


def run_check(tmp_path, capsys, *, installed=None):
    """Run upgrade-check with ``installed`` as the key file; (code, out, err)."""
    configuration = configuration_at(tmp_path)
    if installed is not None:
        install_key(configuration, installed)
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps(deployment_document(configuration)))
    argv = ["upgrade-check", "--config", str(path), "--confirm-deployment"]
    argv.append(str(uuid4()))
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_an_upgrade_requires_an_admitted_key_installed(tmp_path, capsys):
    """No admitted key installed: refused before rendering.

    An X25519 file (the format before #2548), a missing file, a private key
    and an RSA public key are all "no admitted key" (the upgrade check's key
    guard); an admitted one renders the query.
    """
    refused = (
        OLD_STORED_KEY + "\n",
        None,
        private_pem(private_key()),
        rsa_public_pem(),
    )
    for installed in refused:
        code, out, err = run_check(tmp_path, capsys, installed=installed)
        assert code == 2 and out == ""
        # Nothing is provisioned here, which is told after the error, since the
        # updater's reason keeps only the start, and refuses nothing.
        err, note = err.splitlines()
        assert note == upgrade_check.NOT_COMPARED and "paths.root" in note
        assert err.startswith("ERROR: upgrade refused: the installed backup_data")
        assert 'under "Installing the public key"' in err
    code, out, _ = run_check(tmp_path, capsys, installed=public_pem(private_key()))
    assert code == 0 and out.startswith("SELECT coalesce(")


def test_a_changed_deployment_yaml_is_refused_first_and_named(tmp_path, capsys):
    """#4181: the command names the changed fields and what to do, never a value,
    and before the backup key, which here is missing too. A record that isn't
    there (every other test here) is told and refuses nothing. Which changes
    refuse is test_runtime_retarget's table."""
    from parishkit.stewardship.runtime_provisioning import provision_runtime

    configuration = load_deployment(environ={"PARISHKIT_ROOT": str(tmp_path / "rt")})
    provision_runtime(configuration, image="parishkit-stewardship:development")
    path = tmp_path / "deployment.json"
    argv = ["upgrade-check", "--config", str(path), "--confirm-deployment"]
    argv.append(str(uuid4()))
    document = deployment_document(configuration)
    document["deployment"]["operational_alerts"]["suppression_seconds"] = 54321
    document["deployment"]["mail_consumers"] = 1
    path.write_text(json.dumps(document))
    assert main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(
        "ERROR: deployment YAML changed: mail_consumers, "
        "operational_alerts.suppression_seconds. "
    )
    assert ".stewardship-provisioned.json" in captured.err
    assert "54321" not in captured.err and captured.err.count("\n") == 1
    # The site's own YAML goes on to the key, and says nothing of the record.
    path.write_text(json.dumps(deployment_document(configuration)))
    assert main(argv) == 2
    assert capsys.readouterr().err.startswith("ERROR: upgrade refused: ")
    install_key(configuration, public_pem(private_key()))
    assert main(argv) == 0
    captured = capsys.readouterr()
    assert captured.err == "" and captured.out.startswith("SELECT coalesce(")
    (configuration.paths.root / ".stewardship-provisioned.json").unlink()
    assert main(argv) == 0
    captured = capsys.readouterr()
    assert captured.err == upgrade_check.NOT_COMPARED + "\n"
    assert captured.out.startswith("SELECT coalesce(")


def test_an_installed_file_that_cannot_be_read_is_refused(tmp_path):
    """A key file that cannot be read is no usable key either."""
    configuration = configuration_at(tmp_path)
    path = install_key(configuration, public_pem(private_key()))
    path.unlink()
    # A folder cannot be read as a file by any user (a mode would not stop
    # a test that runs as root).
    path.mkdir()
    with pytest.raises(upgrade_check.BackupKeyRefused, match="no usable backup"):
        upgrade_check.require_backup_key(configuration)


def test_require_backup_key_reads_the_deployments_own_path(tmp_path):
    """The installed file is the one RuntimeLayout names, override or not."""
    configuration = configuration_at(tmp_path)
    with pytest.raises(upgrade_check.BackupKeyRefused):
        upgrade_check.require_backup_key(configuration)
    install_key(configuration, public_pem(private_key()))
    recipient = upgrade_check.require_backup_key(configuration)
    assert (
        recipient.fingerprint == parse_public_key(public_pem(private_key())).fingerprint
    )
