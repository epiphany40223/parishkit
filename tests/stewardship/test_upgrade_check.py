"""The upgrade no-op query covers every login and refuses unclear input (#162).

The query's behavior against a real database is proven in
test_database_provisioning_container; these tests pin its rendering and the
command's refusals without a database.
"""

import json
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from parishkit.stewardship import upgrade_check
from parishkit.stewardship.backup_sealing import parse_public_key
from parishkit.stewardship.cli import main
from parishkit.stewardship.deployment_documents import deployment_document
from parishkit.stewardship.runtime_identities import database_identities
from parishkit.stewardship.runtime_paths import RuntimeLayout

from .backup_keys import OLD_STORED_KEY, private_key, private_pem, public_pem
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


def test_no_look_alike_operator_and_no_runtime_create(tmp_path):
    """The upgrade refuses a foreign operator or a creating login (#2166).

    Every runtime login's CREATE checks appear once (the backup login's
    through its excess check); the migration login owns the schema and is
    left out.
    """
    from parishkit.stewardship.deployment import ServiceRole

    query = upgrade_check.upgrade_noop_query(configuration_at(tmp_path), uuid4())
    assert query.count(upgrade_check.no_foreign_operators()) == 1
    assert "e.extname='pg_trgm'" in upgrade_check.no_foreign_operators()
    for _, login, role, _ in database_identities():
        create = upgrade_check.no_create(login)
        assert "has_schema_privilege" in create and "has_database_privilege" in create
        expected = 0 if role is ServiceRole.MIGRATION else 1
        assert query.count(create) == expected, login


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


def run_check(tmp_path, capsys, *, installed=None, given=None):
    """Run upgrade-check with the installed and given keys; (code, out, err)."""
    configuration = configuration_at(tmp_path)
    if installed is not None:
        install_key(configuration, installed)
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps(deployment_document(configuration)))
    argv = ["upgrade-check", "--config", str(path), "--confirm-deployment"]
    argv.append(str(uuid4()))
    if given is not None:
        staged = tmp_path / "staged.pub"
        staged.write_text(given)
        argv += ["--backup-public-key", str(staged)]
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_switch_requires_an_admitted_key_installed_or_given(tmp_path, capsys):
    """No admitted key installed and none given: refused before rendering.

    An X25519 file (the format before the switch), a missing file and a
    private key are all "no admitted key" (#2548, the upgrade check's key
    guard).
    """
    for installed in (OLD_STORED_KEY + "\n", None, private_pem(private_key())):
        code, out, err = run_check(tmp_path, capsys, installed=installed)
        assert code == 2 and out == ""
        assert err.startswith("ERROR: upgrade refused: the installed backup_data")
        assert "switch steps" in err


def test_the_switch_admits_a_given_key_over_an_old_file(tmp_path, capsys):
    """The staged new key over the X25519 file renders the query."""
    code, out, _ = run_check(
        tmp_path,
        capsys,
        installed=OLD_STORED_KEY + "\n",
        given=public_pem(private_key()),
    )
    assert code == 0 and out.startswith("SELECT coalesce(")


def test_a_refused_new_key_prints_the_parsers_message(tmp_path, capsys):
    """A given key that is not admitted is refused with that list's words."""
    cases = {
        private_pem(private_key()): "This is a PRIVATE key.",
        OLD_STORED_KEY: "This is a key in the old format",
        rsa_public_pem(): "This is an RSA key.",
    }
    for given, words in cases.items():
        code, out, err = run_check(
            tmp_path, capsys, installed=OLD_STORED_KEY, given=given
        )
        assert code == 2 and out == ""
        assert "the new backup public key is refused: " + words in err


def test_an_upgrade_never_replaces_a_working_key(tmp_path, capsys):
    """Another admitted key over an admitted one is refused; the same passes."""
    installed = public_pem(private_key())
    code, out, err = run_check(
        tmp_path, capsys, installed=installed, given=public_pem(private_key(1))
    )
    assert code == 2 and out == "" and "never replaces a working key" in err
    # The same key again (a repeated run), in another admitted layout.
    code, out, _ = run_check(
        tmp_path, capsys, installed=installed, given=installed.replace("\n", "\r\n")
    )
    assert code == 0 and out.startswith("SELECT coalesce(")
    # No key given, an admitted one installed: as every later upgrade.
    code, out, _ = run_check(tmp_path, capsys, installed=installed)
    assert code == 0 and out.startswith("SELECT coalesce(")


def test_an_installed_file_that_cannot_be_read_is_never_replaced(tmp_path):
    """Not readable is not "no admitted key": it may hold a working one."""
    configuration = configuration_at(tmp_path)
    given = tmp_path / "staged.pub"
    given.write_text(public_pem(private_key()))
    path = install_key(configuration, OLD_STORED_KEY)
    path.unlink()
    # A missing file holds nothing, so the new key may go in.
    assert upgrade_check.require_backup_key(configuration, given) is None
    # A folder cannot be read as a file by any user (a mode would not stop
    # a test that runs as root).
    path.mkdir()
    with pytest.raises(upgrade_check.BackupKeyRefused, match="may hold a working key"):
        upgrade_check.require_backup_key(configuration, given)
    with pytest.raises(upgrade_check.BackupKeyRefused, match="no usable backup"):
        upgrade_check.require_backup_key(configuration)


def test_a_file_that_cannot_be_shown_missing_counts_as_there(tmp_path):
    """Any failure to look but "not found" may hide a working key: refused.

    A path through a plain file raises NotADirectoryError for every user;
    a folder the image's user cannot enter (which a test that runs as root
    cannot make) takes the same branch with PermissionError.
    """
    configuration = configuration_at(tmp_path)
    given = tmp_path / "staged.pub"
    given.write_text(public_pem(private_key()))
    path = install_key(configuration, OLD_STORED_KEY)
    path.unlink()
    path.parent.rmdir()
    path.parent.write_text("not a folder")
    with pytest.raises(NotADirectoryError):
        path.lstat()
    with pytest.raises(upgrade_check.BackupKeyRefused, match="may hold a working key"):
        upgrade_check.require_backup_key(configuration, given)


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
    missing = tmp_path / "missing.pub"
    with pytest.raises(upgrade_check.BackupKeyRefused, match="cannot be read"):
        upgrade_check.require_backup_key(configuration, missing)
