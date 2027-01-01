"""Sign-in reads only users once the swap migration ran (#952 slice 4).

Migration 0052 replaces the Admin session admission, export authorization,
Ministry scope, role-derived leader scope and policy activation so that none
reads hosted-domain rules. Its DO block refuses an unconverted configuration,
so the offline upgrade converts first (``upgrade-users``) on the schema
``migrate --users-upgrade-base`` leaves, and Admin-access recovery must work
in every state of that upgrade (D2). The test database is a fresh install,
so the swap is already applied; a pending swap is made for the length of one
test by removing its ``django_migrations`` row and reinstalling the real
pre-swap bodies of the functions it replaces (``swap_pending``).
"""

import json
import re
import shutil
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from psycopg import sql as psycopg_sql

from parishkit.config import ConfigError
from parishkit.stewardship import operator_commands, runtime_database
from parishkit.stewardship.accounts import users_upgrade as upgrade
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.users_schema import SCHEMA
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_database import USERS_SWAP
from parishkit.stewardship.runtime_grants import (
    CLOSURE_TABLES,
    PUBLICATION_WORKER_TABLES,
)
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED

from .campaign_builders import initialized
from .earlier_guards import (
    CONTEXT_BEFORE_0272,
    CONTEXT_PARTS,
    DERIVED_PARTS,
    SUBMISSION_BEFORE_0277,
    SUBMISSION_PARTS,
    definition_before,
    put_back_0250,
    put_back_0276,
)
from .task_logins import task_login
from .test_portal_identity_guards_postgresql import forge, refused
from .test_users_upgrade_postgresql import active_users, identity, rules
from .user_builders import ADMINS, _offline, arguments

pytestmark = pytest.mark.django_db(transaction=True)


MIGRATIONS = Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema"
SWAP = (MIGRATIONS / "migrations/0052_users_swap.sql").read_text(encoding="utf-8")
# The file's closing self-check, run on its own against chosen states.
CHECK = SWAP[SWAP.index("DO $check$") :]
# One limit for each whole migrate_steps run (every base target, or every
# closure step), not per migration: the run is one process (#2501).
MIGRATE_STEPS_TIMEOUT = 600


def scalar(sql, params=()):
    """One value from the test's own (superuser) connection."""
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone()[0]


def authorized(portal, admin_only=False):
    """What export authorization answers for one portal user."""
    return scalar(
        "SELECT stewardship_export_authorized_v1(%s, %s)", [portal.pk, admin_only]
    )


def ministry_scope(portal):
    """The Ministry report scope SQL derives for one portal user, or None."""
    return scalar("SELECT stewardship_ministry_scope_v1(%s)", [portal.pk])


LEADER_SCOPE = "public.stewardship_ministry_leader_scope_v1(uuid)"


def as_swap_left_it(cursor):
    """Put 0052's leader scope body back where 0179's stands (#2166).

    0179 has since replaced the body with its ``?|`` written
    ``OPERATOR(pg_catalog.?|)``, which 0052's check (matching 0052's text)
    refuses. Only that body is swapped back, keeping the function's current
    rights, so a test that made it SECURITY INVOKER or installed an older
    body still sees what it set up. Callers roll the change back.
    """
    cursor.execute(
        "SELECT prosecdef FROM pg_proc WHERE oid=to_regprocedure(%s) "
        "AND strpos(prosrc, 'OPERATOR(pg_catalog.?|)')>0",
        [LEADER_SCOPE],
    )
    row = cursor.fetchone()
    if row is not None:
        cursor.execute(_replaced(SWAP, "stewardship_ministry_leader_scope_v1"))
        if not row[0]:
            cursor.execute(f"ALTER FUNCTION {LEADER_SCOPE} SECURITY INVOKER")


def check_refuses(message):
    """Run the DO block in a savepoint, expecting it to refuse with ``message``."""
    with (
        pytest.raises(DatabaseError, match=message),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        as_swap_left_it(cursor)
        cursor.execute(CHECK)


def check_passes():
    """Run the DO block in a savepoint that is always rolled back."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            as_swap_left_it(cursor)
            cursor.execute(CHECK)
        transaction.set_rollback(True)


def test_sign_in_reads_only_users_and_every_administrator_keeps_access(tmp_path):
    """Every Administrator, and the domain colleague, keeps access through the swap.

    Before the conversion and during it (converted, swap still pending) the
    pre-swap SQL runs, as `migrate --users-upgrade-base` leaves it: the
    hosted-domain colleague who signed in is admitted through the domain
    rule, then as the Staff user the conversion makes. After the swap the
    new SQL admits that user too. Both Administrators are Administrators in
    every state. The new bodies alone, on an unconverted configuration (a
    state the swap's check never commits), grant nothing from a domain rule.
    """
    store, _, _ = initialized(tmp_path, rules())
    portals = {email: identity(email) for email in (*ADMINS, "signed@example.org")}
    colleague = portals["signed@example.org"]

    def admitted(*, staff_scope):
        """Admin session, export and Ministry scope for every portal user."""
        for email, portal in portals.items():
            assert forge(portal.pk).principal_id == portal.pk, email
            assert authorized(portal) is True, email
            assert authorized(portal, admin_only=True) is (email in ADMINS), email
        assert json.loads(ministry_scope(colleague)) == {
            "capability": "ministry_report",
            "operational": staff_scope,
            "ministries": [],
        }

    # The new bodies: the domain rule grants nothing in SQL.
    with refused():
        forge(colleague.pk)
    assert authorized(colleague) is False
    assert ministry_scope(colleague) is None
    with swap_pending():
        assert all(reads_domain_rules(name) for name in REPLACED)
        # Before the conversion, on the pre-swap SQL: the domain rule
        # (Ministry leader and Staff) admits the colleague.
        admitted(staff_scope=True)
        assert upgrade.upgrade_users(store, **arguments()).state == "applied"
        assert active_users(store)["signed@example.org"] == ("signed", "staff")
        # Converted, swap still pending: the same SQL reads the users.
        admitted(staff_scope=True)
    # After the swap: the new SQL admits every user the same way.
    assert not any(reads_domain_rules(name) for name in REPLACED)
    admitted(staff_scope=True)


def test_the_swap_refuses_an_unconverted_configuration(tmp_path):
    """The DO block passes on a fresh install, in setup and once converted."""
    # A fresh install, before bootstrap: no configuration to convert.
    assert not SystemConfiguration.objects.exists()
    check_passes()
    store, _, _ = initialized(tmp_path, rules())
    check_refuses("still holds sign-in rules; run upgrade-users first")
    runtime = SystemConfiguration.objects.get()
    # A deployment still in initial setup is exempt exactly as startup
    # exempts it; nothing past setup passes as one.
    for state, passes in (
        (dict(mode="testing", restore_review_required=False), True),
        (dict(mode="production", restore_review_required=False), False),
        (dict(mode="testing", restore_review_required=True), False),
    ):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL session_replication_role = replica")
                cursor.execute(
                    "UPDATE stewardship_configuration_version "
                    "SET validation_schema='bootstrap-policy-v1' WHERE id=%s",
                    [runtime.active_configuration_id],
                )
                cursor.execute(
                    "UPDATE stewardship_system_configuration SET mode=%s, "
                    "restore_review_required=%s, current_campaign_id=NULL",
                    [state["mode"], state["restore_review_required"]],
                )
                cursor.execute("SET LOCAL session_replication_role = origin")
            if passes:
                check_passes()
            else:
                check_refuses("still holds sign-in rules")
            transaction.set_rollback(True)
    assert upgrade.upgrade_users(store, **arguments()).state == "applied"
    assert SystemConfiguration.objects.get().active_configuration.validation_schema == (
        SCHEMA
    )
    check_passes()


# The three replaced functions whose earlier bodies are in no frozen
# migration, frozen as a test fixture from the baseline before the swap.
PRE_SWAP = Path(__file__).with_name("pre_users_swap_functions.sql")
REPLACED = (
    "stewardship_portal_session_admission_v1",
    "stewardship_export_authorized_v1",
    "stewardship_ministry_scope_v1",
    "stewardship_ministry_leader_scope_v1",
    "stewardship_policy_activation_v1",
)


def old_definitions():
    """Each replaced function's real definition before the swap, by name.

    The Ministry scope and the leader scope (SECURITY DEFINER in its own
    text) come from migration 0042, the latest frozen file before 0052 that
    defines them. The session guard, export authorization and policy
    activation come from the frozen fixture copied from the baseline before
    0052 replaced them; nothing between created or replaced any of the five.
    """
    sources = (
        MIGRATIONS / "migrations/0042_ministry_leaders_from_roles.sql"
    ).read_text(encoding="utf-8") + PRE_SWAP.read_text(encoding="utf-8")
    definitions = {}
    for name in REPLACED:
        match = re.search(
            rf"^CREATE (?:OR REPLACE )?FUNCTION public\.{name}\(.*?\$\$;$",
            sources,
            re.S | re.M,
        )
        definitions[name] = match.group(0).replace(
            "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1
        )
    return definitions


@pytest.mark.parametrize("name", REPLACED)
def test_the_swap_check_refuses_each_old_definition(tmp_path, name):
    """With any one function still reading hosted domains, the swap refuses.

    The leader scope is also refused once it stops being SECURITY DEFINER,
    which a CREATE OR REPLACE without the attribute would do.
    """
    store, _, _ = initialized(tmp_path, rules())
    assert upgrade.upgrade_users(store, **arguments()).state == "applied"
    check_passes()
    old = old_definitions()[name]
    assert "domain_rule" in old
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(old)
        check_refuses("a replaced function is not installed as declared")
        transaction.set_rollback(True)
    if name == "stewardship_ministry_leader_scope_v1":
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "ALTER FUNCTION public.stewardship_ministry_leader_scope_v1(uuid) "
                    "SECURITY INVOKER"
                )
            check_refuses("a replaced function is not installed as declared")
            transaction.set_rollback(True)
    check_passes()


# Objects a later closure migration's frozen file creates with plain CREATE,
# which a full migration would otherwise fail to create again: #970's 0056,
# #995's 0057, #1024's 0058, #1018's 0059, #528's 0060 and 0061, #530's
# 0062, #463's 0063, #558's 0064, #529's 0065, #794's 0066, #1018's 0067,
# #806's 0068, #932's 0069, #1034's 0070, #1018's 0071 and 0072 and
# #806's 0077 follow 0055 (#993), so they are in the swap's closure too.
# Each is dropped while the swap is pending (with the trigger that uses it)
# and, unless the test's full migration made it again, installed again
# afterwards from its migration's frozen file. The tables 0059 to 0063 and
# 0071 create (runtime_grants.CLOSURE_TABLES) are dropped and installed
# again with their guard functions, as the base lacks them too. 0063 also alters the
# export request (``before_timeline_exports``), which is put back first, and
# 0064 re-points the two report export capture triggers
# (``before_report_local_days``), which are put back on the v1 captures (the
# Ministry v1 capture, dropped by 0218, is made again for them).
# 0065 creates nothing; it adds a column and replaces the audit context
# check (``before_staff_entered``), so ``CLOSURE_ALTERED`` puts it back.
# 0066 creates nothing and only replaces a function in place. 0067 creates
# the two campaign comparison functions and alters no table. 0068 creates
# the Mail message page's per-address outcome read and alters no table.
# 0069 creates nothing and only replaces a function in place. 0070 creates
# the leader definition at given pointers and the change recorder, and
# re-points stewardship_ministry_leaders_v1 at the former
# (``before_leader_changes``), which is put back on 0042's body. 0071, like
# 0063, alters the export request (``before_comparison_exports``), which is
# put back as 0063 left it before 0063's own undo runs; its entries come
# after 0063's here so the frozen files install again in prefix order.
# 0072 creates nothing; it adds the daily digest ready row's comparison
# columns and replaces the audit context check and the two campaign
# comparison functions in place (``before_digest_comparison``), so
# ``CLOSURE_ALTERED`` puts it back, after 0067's file has made the two
# functions again. 0073 creates mail dispatch's one token read and alters
# no table; its column revokes are no-ops when run again.
# 0074 (#1062) creates nothing: it only replaces the ungranted branding
# asset insert guard in place, so a rerun of its file is harmless and
# nothing is registered for it. 0077
# creates the address follow-up table (in CLOSURE_TABLES) with its guard and
# position check and three definers, and adds a task type to the two task
# maps in place; the maps call nothing it creates, so they need no
# ``before_*``. 0078 (#530) creates the debug-off switch table (in
# CLOSURE_TABLES, since web sets and reads it) with its guard and two
# definers. Its widened operational event check is replaced again by a
# rerun, harmlessly. 0080 (#530) creates the large-change acceptance table
# (in CLOSURE_TABLES, which the worker reads) with its guard and its invoker
# lifetime function, and alters no table. 0081 (#806) creates the web-only
# bounce report definer, adds the refusal table's kind and evidence_note
# columns and replaces the refusal guard (``before_bounce_report``), so
# ``CLOSURE_ALTERED`` puts it back too. 0082 (#1062) creates nothing; it adds
# the branding bundle's mode column (``before_branding_bundle_mode``), so
# ``CLOSURE_ALTERED`` puts it back. 0083 (#477) creates nothing; it adds the
# daily digest ready row's funnel chart columns
# (``before_digest_funnel_charts``), which ``CLOSURE_ALTERED`` puts back.
# 0084 (#1018 part (a)) creates the campaign archive's answers read, and,
# like 0071, alters the export request (its kinds, guards and request
# authorization); the 0071 and 0063 undo statements already put all of that
# back as the base has it, so it needs no undo of its own.
# 0085 (#530) creates the example Families table (in CLOSURE_TABLES, which
# the worker writes and web reads) with its guard and its invoker
# visibility function, and alters no table.
# 0086 (#895) creates the worker-only snapshot statistics definer and alters
# nothing.
# 0087 (#528) creates the five
# publication tables (in CLOSURE_TABLES) with their guards and deferred
# checks and the worker's audit answer definer, and alters no table.
# 0088 (#1207) creates nothing: it replaces 0078's switch guard in place, which
# ``CLOSURE_REPLACED`` puts back after 0078's file has made the guard again.
# 0089 (#1201) creates nothing:
# it widens the operational event check and replaces the safe context and
# log writer functions in place. The reinstalled 0078 (CLOSURE_CREATED) and
# 0083 (CLOSURE_ALTERED) files bring back their older check and safe
# context, so ``CLOSURE_REPLACED`` runs 0089's file again afterwards (#1284).
# 0090 (#528) creates nothing: it replaces the derived guard (a base function)
# and two of 0087's guards in place, so once 0087's file installs again with its
# older guard bodies, 0090's file runs again too (``CLOSURE_RERUN``).
# 0091 (#1267) creates nothing:
# it drops the Ministry activity table and replaces, in place, functions
# that read it, two of which (0064's report and 0070's leader definition)
# are CLOSURE_CREATED and one (0057's leaders list) is in
# runtime_grants.CLOSURE_FUNCTIONS; their files bring back the older bodies,
# so ``CLOSURE_OLD_BODIES`` puts 0091's bodies back afterwards.
# 0092 (#1217) creates the two invoker functions for a Member's standing in
# ParishSoft and replaces the Ministry selections in place to call them;
# nothing reads the selections while the swap is pending, and its file
# installs them again.
# 0093 (#1219) creates nothing: it replaces those Ministry selections again,
# so once 0092's file installs again with its older bodies, 0093's file runs
# again too (``CLOSURE_RERUN``).
# 0094 (#1216) creates nothing: it replaces those selections once more, with
# the report selections 0056 and 0064 create, so once those files (and 0092's
# and 0093's) install again with their older bodies, ``CLOSURE_REPLACED``
# runs 0094's file again.
# 0095 (#1286) creates nothing: it replaces 0072's campaign comparison
# function in place, so once 0067's file (``CLOSURE_CREATED``) and 0072's
# (``CLOSURE_ALTERED``) install it again with the raw stored zone,
# ``CLOSURE_REPLACED`` runs 0095's file again.
# 0096 (#528) creates the review history table (in CLOSURE_TABLES) with its
# guard and deferred check, and replaces the derived guard again; since
# 0090's rerun puts 0090's derived guard back, ``CLOSURE_REPLACED_ONLY``
# then runs 0096's replacement statement alone (its table cannot be made
# twice).
# 0098 (#1229) drops 0078's count-only operator clear and creates its v2,
# which names the cleared switch. Its entry follows 0078's below, so once
# 0078's file installs again (making v1 again), 0098's file runs after it
# and drops v1 again.
# 0100 (#720) creates nothing: it replaces 0064's information selection in
# place again, after 0094, so once 0064's file (``CLOSURE_CREATED``) and
# 0094's (``CLOSURE_REPLACED``) install it again without the counts,
# ``CLOSURE_REPLACED`` runs 0100's file again.
# 0102 (#1353) creates nothing: it replaces the setup attempt's guards, the
# setup disposal check and the safe context in place. Only the safe context
# comes back older (0089's, through ``CLOSURE_REPLACED``), so
# ``CLOSURE_REPLACED_AGAIN`` runs 0102's file after it.
# 0106 (#1403) creates nothing a reinstall would make twice: it widens the
# event check and replaces the safe context and log writer in place again,
# after 0089 and 0104, and makes its partial index only when missing. The
# reruns above bring back 0089's event check and 0104's safe context, so
# ``CLOSURE_REPLACED_LAST`` runs 0106's file after them.
# 0108 (#528, ADM-09.03) adds the accepted base columns to 0096's review
# table (in CLOSURE_TABLES, so dropped whole while the swap is pending; no
# ``before_*`` undo is needed) and replaces the review guard, its effect
# check and the derived guard in place. Once 0096's and 0107's files make
# the table and guards again without them, ``CLOSURE_ALTERED`` runs 0108's
# file, after 0090's rerun has put 0090's derived guard back; its bodies
# keep the phrases ``CLOSURE_REPLACED`` (0107) and ``CLOSURE_REPLACED_ONLY``
# (0096) look for, so neither puts an older body back afterwards.
# 0112 (#528, ADM-09) creates nothing: it replaces the derived guard and
# 0087's confirmation guard in place, which 0087's (``CLOSURE_CREATED``),
# 0090's (``CLOSURE_RERUN``) and 0108's (``CLOSURE_ALTERED``) files bring back
# older, so ``CLOSURE_REPLACED`` runs 0112's file again afterwards. Its derived
# guard lacks 0118's phrase, so ``CLOSURE_REPLACED_ONLY`` then puts 0118's
# guard back last.
# 0103 (#1330) creates nothing: it replaces 0091's campaign pointer function
# in place. No closure file installs that function again, and 0091's
# ``CLOSURE_OLD_BODIES`` rerun touches only bodies still reading Ministry
# activity, which 0103's does not, so its body survives the swap and nothing
# is registered (the database conftest's schema guard checks this, #1489).
# 0109 (#1398) creates the discard table (in CLOSURE_TABLES) and the window,
# ended and discard functions, one of them granted to the scheduler
# (runtime_grants.CLOSURE_FUNCTIONS); ``closure_functions_absent`` makes it
# whole again once the table is gone. It also replaces the safe context, so
# ``CLOSURE_REPLACED_ONLY`` puts 0109's back after the reruns above.
# 0110 (#558) creates nothing: it replaces the baseline financial selection
# in place, which 0094's rerun (``CLOSURE_REPLACED``) brings back older, so
# ``CLOSURE_REPLACED`` runs 0110's file after it.
# 0113 (#1596) creates nothing: it replaces the derived guard in place (the
# corrected census handling, on 0112's body) and re-marks open rows. 0112's
# rerun (``CLOSURE_REPLACED``) puts 0112's guard back, so
# ``CLOSURE_REPLACED_ONLY``, which runs after it, runs the latest
# replacement statement alone (0118's, below); the one-time correction does
# not run again.
# 0115 (#530) creates three tables (in CLOSURE_TABLES) and their guards
# (``CLOSURE_CREATED``), and replaces nothing.
# 0116 (#1562) creates Sent mail's two recipient reads (in
# runtime_grants.CLOSURE_FUNCTIONS), which go, and an index on the outbox
# renderings, which stays: its file makes the index only when missing, so it
# installs whole again.
# 0117 (#765) creates only the pg_trgm extension and six indexes, each only
# when missing, and replaces nothing; the swap drops none of them, so
# nothing is registered.
# 0118 (#1603) creates nothing either: it replaces the derived guard in place
# (gender By hand, on 0113's body) and re-marks open gender rows. Its body
# keeps 0113's rules, so ``CLOSURE_REPLACED_ONLY`` runs 0118's replacement
# statement alone, in place of 0113's.
# 0119 (#1591) creates nothing: it replaces the baseline packet selection
# and 0064's report selection in place, which 0094's rerun
# (``CLOSURE_REPLACED``) brings back older, so ``CLOSURE_REPLACED`` runs
# 0119's file after it; since 0140 (#1718) replaced both again, 0140's.
# 0121 (#1658) creates nothing: it replaces the
# occurrence guard (0005's, before the closure), the digest slot check and
# the weekly page proof (both the baseline's) in place. No closure file
# installs any of them again, so their bodies survive the swap and nothing
# is registered.
# 0122 (#1620) creates nothing: it replaces the safe context in place again,
# after 0109, with the automatic view key, so ``CLOSURE_REPLACED_ONLY`` now
# names 0122's replacement, whose body keeps 0109's keys.
# 0123 (#1550) creates nothing: it drops 0013's fresh-principal check (before
# the closure, so no closure file makes it again; IF EXISTS lets the file run
# again) and replaces the baseline's portal session guard in place, which no
# closure file installs again, so nothing is registered.
# 0124 (#1762) creates nothing: it rewords guards in place. Four of them
# (0114's) and 0104's setup credential audit come back older from closure
# files, so ``CLOSURE_REPLACED_ONLY`` runs 0124's replacements of those;
# the rest (baseline guards no closure file installs again) survive.
# 0132 (#1689, provisional number) creates the refresh check and start
# tables (in CLOSURE_TABLES) with their two guards and replaces nothing; all
# go, so its file installs whole again.
# 0125 (#1763) adds a request column (IF NOT EXISTS, so its file runs again)
# and a definer check granted to web and three installers
# (runtime_grants.CLOSURE_FUNCTIONS, so ``closure_functions_absent`` drops it
# and installs the file whole again), drops 0114's ended-instant check (IF
# EXISTS; 0114 is no longer in CLOSURE_FUNCTIONS, so nothing makes it
# again) and replaces three bodies (0124's intake check, 0114's state guard,
# the baseline's request guard) that no closure file installs again, so
# nothing else is registered.
# 0133 (#1737, provisional number) creates nothing: it replaces 0060's
# resolution guard and 0132's refresh check guard, which their files bring
# back older (``CLOSURE_REPLACED`` runs 0133's file again), and the derived
# guard last (``CLOSURE_REPLACED_ONLY``).
# 0137 (#1738, provisional number) creates the census refresh source and
# replaces 0132's refresh check guard. The source goes, so its file installs
# whole again after 0132's, putting its guard body back over 0132's.
# 0138 (#1749, provisional number) creates the address key, widens 0132's
# outcome check, adds a column to 0060's resolution table and replaces the
# census refresh source and the resolution, refresh check and derived
# guards. The key goes and both tables are made again, so its file installs
# whole again after 0060's, 0132's and 0137's, putting its bodies back over
# theirs; the derived guard's later reruns are undone by
# ``CLOSURE_REPLACED_ONLY``.
# 0142 (#1557) creates the participation Summary capture table (in
# CLOSURE_TABLES) with its guard and the request table's deferred check
# (``CLOSURE_CREATED``), and replaces 0109's discard in place, which 0109's
# file brings back older, so ``CLOSURE_OLD_BODIES`` puts 0142's back.
# 0143 (#1705, provisional number) creates nothing: it adds what a Family
# form showed (``reviewed_view``, ``shown_items`` and the check pairing
# them) to the form baseline and the Submission. While the swap is pending
# ``before_reviewed_form_shown_items`` drops the four columns (their checks
# go with them), and ``CLOSURE_ALTERED`` runs the file again afterwards.
# 0146 (#1840) creates nothing: it replaces 0139's
# resolution guard, 0060's resolution effect check and 0138's derived guard
# in place, which the reruns of 0060's, 0133's and 0138's files bring back
# older, so ``CLOSURE_REPLACED`` runs its file again after theirs and
# ``CLOSURE_REPLACED_ONLY`` puts its derived guard back last.
# 0147 (#1840) creates nothing: it alters 0129's
# resolution table (in CLOSURE_TABLES, so made again by 0129's file) and
# replaces 0129's three guards in place; every statement can run again, so
# ``CLOSURE_REPLACED`` runs its file again after 0129's.
# 0148 (#1840) creates nothing: it replaces 0061's
# roster entry guard and 0131's request and revision guards in place, so
# ``CLOSURE_REPLACED`` runs its file again after theirs.
# 0149 (#1840) creates nothing: it widens 0127's pledge
# review state check and replaces 0135's pledge review guard in place, which
# the reruns of 0127's and 0135's files bring back older, so
# ``CLOSURE_REPLACED`` runs its file again after theirs.
# 0150 and 0151 (#1840) create nothing: each replaces
# one of 0126's guards in place (the information revision guard and the
# limitation review guard), which 0126's rerun brings back older, so
# ``CLOSURE_REPLACED`` runs each file again after it.
# 0152 (#1866) creates only the audit actor index, only when missing, and
# replaces nothing; the swap drops none of it, so nothing is registered.
# 0157 (#1867) creates the two person identity reads (in
# runtime_grants.CLOSURE_FUNCTIONS), which go, and replaces nothing, so its
# file installs whole again.
# 0158 (#1889) creates nothing: it replaces six guards in place on 0130's,
# 0146's, 0148's, 0149's, 0150's and 0151's bodies, which the reruns of
# those files (``CLOSURE_REPLACED``) bring back older, so
# ``CLOSURE_REPLACED_LAST`` runs its file again after them.
# 0159 (#1890, provisional number) creates nothing: it replaces seven
# functions in place (0158's resolution guard, 0153's derived guard, 0124's
# publication confirmation guard, 0154's Ministry request guard, 0138's
# refresh check guard, 0136's pledge stage selection and 0135's pledge
# refresh check guard), each copied whole from that latest body, which the
# reruns above bring back; so ``CLOSURE_REPLACED_ONLY`` puts each 0159 body
# back last, by its replacement statement alone.
# 0160 (#1895, provisional number) creates nothing: it replaces 0159's
# derived guard and 0153's submission effects check in place, so
# ``CLOSURE_REPLACED_ONLY`` puts each 0160 body back last, after 0159's.
# 0163 (#1909) creates nothing: it replaces 0160's derived guard in place,
# so ``CLOSURE_REPLACED_ONLY`` puts its body back last, after 0160's.
# 0166 (#1569) creates nothing: it replaces 0103's campaign pointer function
# in place, as 0103 did 0091's. No closure file installs that function
# again, so its body survives the swap and nothing is registered.
# 0169 (#1594) creates one definer, granted to web
# (runtime_grants.CLOSURE_FUNCTIONS), and replaces nothing.
# 0170 (#2008) creates nothing: it replaces 0160's submission effects check
# and 0163's derived guard in place, so ``CLOSURE_REPLACED_ONLY`` puts each
# body back last, after 0160's and 0163's.
# 0172 (#1932) creates one definer, granted to the general worker
# (runtime_grants.CLOSURE_FUNCTIONS), and replaces nothing.
# 0175 (#1393) creates nothing: it replaces 0166's campaign pointer function
# in place, as 0166 did 0103's, and the baseline's source window function;
# no closure file installs either again, so their bodies survive the swap.
# It also replaces 0110's financial and 0094's and 0100's information
# selections, which those files' reruns bring back older, so
# ``CLOSURE_REPLACED_ONLY`` puts 0175's bodies back last.
# 0176 (#269) creates one definer, granted to the Google Workspace installer
# (runtime_grants.CLOSURE_FUNCTIONS), and drops and adds the access check's
# failure kind CHECK again; its file installs whole again (the CHECK is
# still there, so dropping and adding it again is harmless).
# 0177 (#2163) creates nothing: it replaces 0174's setup load organization
# check in place as SECURITY DEFINER, which 0174's whole rerun brings back
# as its caller's, so ``CLOSURE_REPLACED_ONLY`` puts 0177's body back last.
# 0179 (#2166) creates nothing: it replaces fourteen definer functions in
# place with their latest bodies, operators qualified, which the reruns and
# restores above bring back older; ``CLOSURE_REPLACED_ONLY`` puts each 0179
# body back last (with its SECURITY DEFINER alter), 0177's among them.
# 0181 (#2177) adds the reviewer's share methods to 0127's pledge reviews
# and replaces 0158's pledge review guard and 0155's pledge item selection
# in place; the swap drops the table (runtime_grants.CLOSURE_TABLES), and
# 0127's reinstall makes it again without the column and with older bodies.
# Its file must run whole again only after 0149's rerun (which also widens
# 0127's state check) and 0158's, both triggered by the guard's phrases,
# which 0181's body holds too: so ``CLOSURE_REPLACED_LAST`` runs it, keyed
# by the item selection (0127's reinstall puts back a body without its
# rule), after 0158's entry.
# 0182 (#2196) creates nothing: it replaces 0175's financial selection in
# place, which 0110's rerun and 0175's restore bring back older, so its
# ``CLOSURE_REPLACED_ONLY`` entry takes the place of 0175's and restores
# 0182's body instead.
# 0183 (#2201) creates the setup parish data check table (in CLOSURE_TABLES)
# with its three functions (below), adds the readiness record's check column
# (runtime_grants.CLOSURE_COLUMNS; ``before_setup_source_check`` drops it
# and restores the staged load's NOT NULL while the swap is pending) and
# replaces the readiness and attempt guards and the installers' readiness
# check in place. Its file, whole, puts all of it back, last.
# 0184 (#2202) creates one definer, granted to the web and general worker
# logins (runtime_grants.CLOSURE_FUNCTIONS); it replaces nothing.
# 0185 (#2202, part 2) creates two granted definers
# (runtime_grants.CLOSURE_FUNCTIONS) and the trigger that records a fact
# generation's pledge Edits, adds columns its file adds again only if
# missing (so it may run whole again), and replaces in place functions
# that 0095's, 0156's and 0161's reinstalled files bring back older, so
# ``CLOSURE_REPLACED_ONLY`` restores 0185's bodies last.
# 0187 (#2228) creates nothing: it widens 0106's event check in place,
# which 0106's rerun (``CLOSURE_REPLACED_LAST``) brings back older, so
# ``CLOSURE_CONSTRAINTS`` runs 0187's file again after it.
# 0189 (#2293) creates two plain reads (``CLOSURE_CREATED``: neither is
# granted nor a definer, but the full migration creates them again) and
# replaces 0159's refresh check guard in place, which the reruns above
# bring back older, so ``CLOSURE_REPLACED_ONLY`` restores 0189's guard
# instead of 0159's.
# 0190 (#2295) and 0191 (#2300) create nothing: each replaces 0173's
# delivery resolution guard in place, so ``CLOSURE_REPLACED_ONLY`` puts
# 0191's body back last.
# 0192 (#2298) creates nothing: it replaces the baseline's fact set guard,
# which no closure file installs again, the latest-data export request's guard,
# which 0271 drops, and the report email preparation guard, which 0185's (and
# 0156's and 0161's) reruns bring back older, so its ``CLOSURE_REPLACED_ONLY``
# entry restores 0192's body instead, in 0185's entry's place.
# 0193 (#235) creates nothing: it replaces 0176's backup destination
# definer and the operational log writer in place, which 0176's whole rerun
# (``CLOSURE_CREATED``) and 0106's (``CLOSURE_REPLACED_LAST``) bring back
# without the uploader's login, so ``CLOSURE_REPLACED_ONLY`` puts 0193's
# bodies back last.
# 0195 (#235, contract) creates and replaces nothing and alters no table:
# it only revokes the backup login's two table INSERTs (tolerated on the
# base through runtime_grants.CLOSURE_TABLE_REVOKES), and its revokes are
# no-ops when run again, so nothing is registered for it.
# 0196 (#2331) creates one plain read (``CLOSURE_CREATED``: neither granted
# nor a definer; its file, whole, puts it back) and replaces in place the
# report snapshot guard and the fact runtime binding, which 0185's entries
# restore older, and the source pin guard, which 0161's rerun brings back
# older, so its ``CLOSURE_REPLACED_ONLY`` entries restore 0196's bodies,
# the first two in 0185's entries' places.
# 0197 (#2335) creates nothing: it replaces 0194's Financial and both
# Additional information selections in place, so its ``CLOSURE_REPLACED_ONLY``
# entries restore 0197's bodies instead, in the place of those 0175 began.
# 0198 (#2331) creates nothing: it replaces the follow-up, packet and
# Ministry report selections in place, which 0131's and 0141's entries
# (and the earlier files' reruns) bring back older, so its
# ``CLOSURE_REPLACED_ONLY`` entries restore 0198's bodies in their place.
# 0199 (#2362) creates two definers, granted to the general worker
# (runtime_grants.CLOSURE_FUNCTIONS); it replaces nothing.
# 0200 (#2343) created the verified-address match table, its guards and
# the in-use definer and added the portal user's and the security event's
# match columns; 0203 widened 0174's safe context in place; 0204 created
# the grant match trigger. 0206 (#2387) drops all of it again, so none is
# registered: every database in the closure's tests has none of them. A
# full migration in a test runs 0200, 0203 and 0204 again (each still
# installs on a database without their objects) and then 0206.
# 0205 (#2506) creates Load again's plain predicate (``CLOSURE_CREATED``:
# not granted and no definer) and replaces 0173's task-type creator map and
# the baseline's task login guard in place. 0173's rerun brings the map back
# without web for setup_finalize, so 0205's entry comes after 0173's and its
# file, whole, puts all three back.
# 0206 (#2387) drops what 0200, 0203 and 0204 made (see the note on 0200)
# and replaces in place the portal user guards and the security content
# compiler, which no closure file installs again, and 0203's safe context,
# so its ``CLOSURE_REPLACED_ONLY`` entry takes the place of 0203's and
# restores 0206's body instead.
# 0207 (#2418) creates one definer, granted to web
# (runtime_grants.CLOSURE_FUNCTIONS), and replaces nothing.
# 0209 (#2541) creates nothing: it replaces 0076's daily resume definer in
# place with the relay's Family limit. 0076's file (``CLOSURE_CREATED`` and
# runtime_grants.CLOSURE_FUNCTIONS) brings it back with the 1,600 limit, so
# ``CLOSURE_OLD_BODIES`` puts 0209's body back, with its SECURITY DEFINER
# alter.
# 0210 (#531) creates nothing: it widens the outbox pause-hold check and
# replaces in place the delivery-control inventory view and guard, effect
# and new-message hold (0161's and 0179's), the outbox state guard (0120's)
# and two baseline guards no closure file installs again. 0120's and 0161's
# whole reruns bring the older bodies and view back, and every statement of
# 0210's file can run again, so ``CLOSURE_REPLACED_LAST`` runs it whole
# after them; 0179's ``CLOSURE_REPLACED_ONLY`` entry then finds 0210's guard
# (its operators are qualified too) and leaves it.
# 0211 (#2563) creates nothing: it replaces 0208's resume plan view, which
# 0208's rerun (``CLOSURE_CREATED``) brings back older; 0294 (#4145) replaces
# it again, so only that file runs again.
# 0212 (#205) creates one definer, granted to the worker
# (runtime_grants.CLOSURE_FUNCTIONS), alters the confirmation table with
# statements that can run again, and replaces in place guards and effects of
# which only 0161's token activation guard comes back older (0161's whole
# rerun), so ``CLOSURE_REPLACED_ONLY`` puts 0212's body of that one back.
# 0213 (#2548) creates nothing: it widens the operational event check again
# (after 0187), which 0106's rerun (``CLOSURE_REPLACED_LAST``) brings back
# older, so its ``CLOSURE_CONSTRAINTS`` entry takes the place of 0187's and
# its file, whole, runs again after it. It also replaces in place the
# operational log writer, which 0106's rerun brings back without the backup
# worker's clause, so its ``CLOSURE_REPLACED_ONLY`` entry restores 0213's
# body last, in the place of 0193's entry.
# 0216 (#2553) creates the stop carry, a definer trigger function granted to
# no login (``CLOSURE_CREATED``), and replaces 0208's stop guard in place.
# 0208's file (``CLOSURE_CREATED``, before it) brings the guard back older,
# and 0216's file runs again whole after it (its trigger is dropped first if
# present), which puts 0216's guard back too.
# 0217 (#2399) creates nothing: it replaces 0109's Ministry export capture
# in place without the removed Follow-up packet. 0064's rerun
# (``CLOSURE_CREATED``) brings back an older body, so its
# ``CLOSURE_REPLACED_ONLY`` entry takes the place of 0109's and restores
# 0217's body instead.
# 0223 (#2922) creates the two unattributed giving tables (in CLOSURE_TABLES)
# with the shared source guards and no function of its own, and replaces in
# place three baseline functions (the membership guard, the corpus evidence
# and the setup payload disposal), which no closure file installs again. Its
# file makes its tables only if missing and can run again whole, so
# ``CLOSURE_TABLE_FILES`` runs it once its tables are gone.
# 0224 (#2922) creates nothing: it widens 0142's participation capture guard
# in place, which 0142's whole rerun brings back older, so
# ``CLOSURE_REPLACED`` runs 0224's file again after it.
# 0227 (#2996) creates nothing: it replaces the directory selection (v2) and
# the safe context in place, which earlier files' reruns bring back older,
# so its ``CLOSURE_REPLACED_ONLY`` entries take the place of 0194's and
# 0225's and restore 0227's bodies.
# 0233 (#3151) creates five plain reads, the answers-scoped twins of the
# follow-up, Ministry report and packet selections (``SCOPED_MINISTRY_READS``),
# and replaces nothing. Its closing check runs them, so they need 0131's
# request columns, which ``CLOSURE_ALTERED`` puts back after the created
# objects: like 0228, ``swap_pending`` drops them itself and runs its file
# again whole last.
# 0234 (#3151) creates two more, the twins of the Financial stewardship and
# Limitations selections (``SCOPED_PLEDGE_READS``), and is handled the same
# way, after 0233.
# 0235 (#3151) creates the two functions that say which answers may be
# reviewed now (``OPEN_ANSWERS``) and replaces ten review guards, which
# earlier files' reruns bring back older: handled the same way, after 0234.
# 0238 (#3151) creates the scoped pledge and Additional information
# selections (``SCOPED_STREAM_READS``) and replaces the live ones and the
# guards of those streams: handled the same way, after 0237.
# 0239 (#3173) creates the scoped twins of the pledge Edits' two definers
# (``SCOPED_PLEDGE_EDITS``), which read 0238's selection: handled the same
# way, after 0238.
# 0240 (#3258) only replaces the submission guard, which 0231's rerun brings
# back older: it runs again whole, after 0239.
# 0242 (#3257) creates the one reading of ParishSoft's primary address
# (``HOME_ADDRESS_READS``) and replaces the refresh checks' census source and
# the completeness check, which 0137's, 0138's and 0238's reruns bring back
# older: handled the same way, after 0240.
# 0243 (#3273) only replaces the household source, which 0242's rerun brings
# back older: it runs again whole, after 0242.
# 0244 (#3281) creates the one reading of an entered value taken back
# (``TAKEN_BACK_READS``) and replaces the census guard, which 0238's rerun
# brings back older: handled as 0242 is, after 0243.
# 0245 (#3292) does the same for reports about a Member
# (``REPORT_BACK_READS``), and replaces 0244's census guard and 0242's
# completeness check: handled the same way, after 0244.
# 0246 (#3300) creates the household order rule (``HOUSEHOLD_ORDER``) and
# replaces every selection of a Family's name, whose older bodies the entries
# and reruns above bring back: it is handled as 0242 is, after 0245.
# 0247 (#3319) creates nothing: it adds ``card_answers`` and its check to the
# Submission, handled as 0143's columns are (``before_card_answers``,
# ``CLOSURE_ALTERED``).
# 0248 (#3317) creates the current submit failures' definer
# (``SUBMIT_FAILURE_READS``), granted to web and the worker, and widens the
# operational event check, the safe context and the log writer, whose older
# forms the entries and reruns above bring back: it is handled as 0246 is,
# after it.
# 0249 (#3293) creates the refresh checks' reading of a value
# (``VALUE_KEY_READS``) and replaces their guard, which 0235's rerun brings
# back older, and (#3295) 0245's census guard and 0244's reading: handled the
# same way, after 0248.
# 0250 (#3307) creates the reading of a Ministry request that stands
# (``STANDS_READS``), drops the Ministry completeness check and two functions,
# which the files above install again and read, and replaces the guards and lists
# they put back older. ``before_ministry_submit_rule`` gives back what it dropped,
# and it runs again whole, after 0249.
# 0251 (#3307) creates the reading of a request set aside with its ignored New
# Member (``SET_ASIDE_READS``) and replaces 0250's lists and the two guards of a
# follow-up decision, which 0235's rerun brings back older: handled the same way,
# after 0250.
# 0252 (#3327) creates nothing and replaces 0250's completeness check and census
# guard: it runs again whole, last of all.
SUBMIT_FAILURE_READS = ("public.stewardship_current_submit_failures_v1(integer)",)
HOUSEHOLD_ORDER = ("public.stewardship_household_order_v1(jsonb,bigint)",)
HOME_ADDRESS_READS = ("public.stewardship_response_source_address_v1(jsonb)",)
TAKEN_BACK_READS = (
    "public.stewardship_census_entry_taken_back_v1(uuid,text,text,text)",
)
REPORT_BACK_READS = (
    "public.stewardship_census_report_taken_back_v1(uuid,text,text,text)",
)
VALUE_KEY_READS = ("public.stewardship_refresh_value_key_v1(text,jsonb)",)
STANDS_READS = ("public.stewardship_ministry_request_stands_v1(text,text,boolean)",)
SET_ASIDE_READS = ("public.stewardship_ministry_request_set_aside_v1(uuid)",)
# 0253 (#3369) creates the rule of the Ministry roles that count, which the
# reads and lists it replaces call: handled the same way, after 0252.
ACTIVE_ROLE_READS = (
    "public.stewardship_ministry_role_counts_v1(jsonb,jsonb)",
    "public.stewardship_ministry_role_key_v1(jsonb)",
)
# 0254 (#3373) creates nothing: it sets jit=off on the leader definition,
# which ``before_leader_changes`` and 0070's rerun each replace without it.
# It only alters the function, so it runs again whole, after 0253.
# 0255 (#3455) creates nothing: it replaces the operational alert content,
# which 0248's and 0251's reruns bring back older, so it runs again whole,
# after 0254.
# 0256 (#3472) creates nothing: it replaces the submission guard, which 0231's
# and 0240's reruns bring back older, so it runs again whole, after 0255.
# 0257 (#3490) creates nothing: it replaces the Ministry packet and By Ministry
# reports, which 0251's and 0253's reruns bring back older, so it runs again
# whole, after 0256.
# 0258 (#3495) creates nothing: it replaces whether a limitation decision holds,
# which 0238's rerun brings back older, so it runs again whole, after 0257.
# 0259 (#3497) creates the rule of which limitation answers count, which the list and
# the guard it replaces ask: handled the same way, after 0258.
LIMITATIONS_GIVEN = ("public.stewardship_limitations_given_v1(uuid)",)
# 0260 (#3553) creates nothing: it replaces the incident kinds check, the safe
# context and the alert content, which 0248's, 0251's and 0255's reruns bring
# back older, so it runs again whole, after 0259.
# 0261 (#3590) creates the update notice table (in CLOSURE_TABLES) and its
# guard (``CLOSURE_CREATED``), and replaces nothing.
# 0262 (#3713) creates nothing: it replaces the census resolution guard, which
# 0235's rerun brings back older, so it runs again whole, after 0260.
# 0263 (#3720) creates nothing: it replaces the recovery request guard, which
# nothing here puts back older, so it need not run again.
# 0264 (#3791) creates nothing: it replaces the alert content, which 0260's
# rerun brings back older, so it runs again whole, after 0262.
# 0265 (#3768) creates nothing: it replaces 0260's incident kinds and safe
# context and 0264's alert content, so it runs again whole, after 0264.
# 0266 (#3724) creates nothing: it replaces 0265's incident kinds and alert
# content, so it runs again whole, after 0265.
# 0267 (#3783) creates nothing: it replaces 0161's view of the report emails a
# resume sends, which 0161's rerun (``CLOSURE_CREATED``) brings back older;
# ``CLOSURE_REPLACED_VIEWS`` runs its file again after it.
# 0268 (#3717) creates nothing: it replaces 0249's reading of a value and its
# reading of a value taken back, so it runs again whole, last of all.
# 0269 (#3012) adds only a check to the configurations
# (``before_configuration_palette``), and runs again unless it is there.
# 0270 (#3868) creates one trigger function (``CLOSURE_CREATED``) on 0077's
# table, and replaces nothing.
# 0271 (#3902) creates nothing: it drops the latest-data export's tables and
# functions and takes its part out of thirteen functions. While the swap is
# pending the base has them (``before_exact_exports``); afterwards its file, or
# its replacements alone, run again last of all (``restore_exact_exports``).
# 0272 (#3904) splits the audit check: it creates five functions
# (``AUDIT_CHECK_PARTS``) and replaces the safe context, which the reruns above
# bring back older and whole: it runs again whole, last of all, after its
# functions are dropped.
# 0273 (#3947) creates nothing: it replaces the two contact selections and the
# answers-scoped By Ministry report, which 0257's rerun brings back older, so it
# runs again whole, after 0268.
# 0274 (#1063) creates one function and replaces the campaign pointer and content
# guards, which 0253's and 0161's reruns bring back older, so it runs again whole,
# after its function is dropped.
# 0275 (#3938) creates nothing: it replaces 0266's alert content, so it runs again
# whole, after 0266.
# 0276 (#3903) creates nothing: it drops the live-only report functions and replaces
# their four callers. While the swap is pending the base has them
# (``put_back_0276``); its file runs again whole, after 0274.
# 0277 (#3904) creates two functions (``ANSWER_GUARD_PARTS``) and replaces the
# submission guard, which 0231's, 0240's and 0256's reruns bring back whole: it
# runs again whole, after its functions are dropped.
# 0278 (#1063) creates two functions (``BOX_FUNCTIONS``) and replaces two that
# 0274's and 0277's reruns bring back older: it runs again whole, after its
# functions are dropped.
# 0279 (#1063) creates five functions (``QUESTION_FUNCTIONS``) and replaces two that
# 0278's rerun brings back older: it runs again whole, last of all, after its
# functions are dropped.
# 0280 (#1063) creates one definer (``CLOSURE_CREATED`` and
# runtime_grants.CLOSURE_FUNCTIONS), and replaces nothing.
# 0281 (#527) creates one table (runtime_grants.CLOSURE_TABLES) with its guard
# (``CLOSURE_CREATED``), and replaces nothing.
# 0282 (#3714) creates one function (``NEW_MEMBER_READS``) and replaces the refresh
# check guard, which 0249's rerun brings back older: it runs again whole, last of
# all, after its function is dropped.
# 0283 (#3766) creates nothing: it replaces 0275's alert content and the incident
# functions that 0248's rerun brings back older, with the kinds 0266's does, so it
# runs again whole, after them.
# 0284 (#3214) creates nothing: it replaces the action kind's part of the audit
# check, which 0272's rerun brings back older, so it runs again whole, after it.
# 0285 (#4026) creates nothing: it replaces the confirmation guard, which 0215's
# rerun brings back older, so it runs again whole, last of all.
# 0286 (#4045) creates two functions (``FAMILY_SEARCH``) and replaces the directory
# selection, which 0246's rerun brings back older: it runs again whole, after its
# functions are dropped.
FAMILY_SEARCH = (
    "public.stewardship_family_search_v1(text)",
    "public.stewardship_search_fold_v1(text)",
)
# 0287 (#3214) replaces 0284's function again, so it runs again after it.
# 0288 (#4052) creates nothing: it replaces the kinds, notice level and functions of
# 0283, whose rerun knows no lost Families, so it runs again whole, after it.
# 0289 (#4056) creates nothing: it replaces the occurrence guard's recovery rule and
# 0017's list of the emails that a Restore review holds, so it runs again last.
# 0290 (#4074) creates nothing: it replaces 0271's task-type creator map and 0205's
# task login guard, which the reruns above bring back older, so it runs again last.
# 0291 (#4098) creates nothing: it replaces the settings change's checkpoint guard,
# which 0161's rerun brings back older, so it runs again last.
# 0292 (#4106) creates nothing: it replaces six row guards, of which 0231's rerun
# brings the form guard back older, so it runs again last.
# 0293 (#4128) creates nothing: it replaces 0164's comparison of a report send with the
# earlier ones, which 0164's rerun brings back older, so it runs again last.
# 0294 (#4145) creates nothing: it replaces 0211's resume plan, which 0208's rerun
# brings back older; ``CLOSURE_REPLACED_VIEWS`` runs its file again after it.
# 0295 (#4141) creates nothing: it replaces 0288's kinds and words, whose rerun
# knows no clock that was set back, so it runs again whole, after it.
# 0296 (#4168) creates nothing: it replaces 0210's guard of Start go-live, whose rerun
# knows only the sample test, so it runs again last.
# 0297 (#4195) creates nothing: it replaces 0295's alert words and 0043's comparison of
# an alert with them, whose reruns bring both back older, so it runs again last.
# 0298 (#4243) creates nothing: it replaces 0251's guard of a Ministry decision and
# 0286's directory selection, whose reruns bring both back older, so it runs again
# last.
# 0299 (#4257) creates nothing: it replaces 0297's alert words and comparison, and
# 0206's and 0043's of a security notice, whose reruns bring all four back older, so
# it runs again last.
# 0300 (#4321) creates nothing: it replaces the requests' selection, which 0246's
# rerun brings back older, so it runs again last.
# 0301 (#4361) creates three functions (``ADDRESS_PLACE``) and replaces the refresh
# check guard, which 0282's rerun brings back older: it runs again whole, last of
# all, after its functions are dropped.
# 0302 (#4371) creates nothing: it replaces the two pledge selections, which 0238's
# rerun brings back older, so it runs again last.
# 0303 (#4379) creates nothing: it replaces 0286's reader of a search and 0298's
# directory selection, whose reruns bring both back older, so it runs again last.
# 0304 (#4424) creates only an index on the source roster, only when missing, and
# replaces nothing; the swap drops no such index, so nothing is registered.
# 0305 (#4433) creates nothing: it replaces 0299's alert words and comparison, whose
# rerun brings both back older, so it runs again last.
# 0306 (#4453, #4457) creates nothing: it replaces 0305's alert words and
# comparison, whose rerun brings both back older, and a baseline guard, so it runs
# again last.
# 0307 (#4434) creates nothing: it replaces a baseline guard of an alert's email, which
# no other file replaces; it runs again last all the same.
# 0308 (#3904) creates five functions (``CHANGE_GUARD_PARTS``) and replaces the
# guard of what a response makes, which the reruns from 0060's to 0252's bring
# back whole: it runs again whole, last of all, after its functions are dropped.
# 0309 (#4488) creates nothing: it replaces 0306's alert words and comparison, whose
# rerun brings both back older, so it runs again last.
# 0310 (#4493) creates nothing: it replaces 0309's alert words and comparison, whose
# rerun brings both back older, so it runs again last.
CHANGE_GUARD_PARTS = tuple(
    f"public.{name}({types})" for name, types in DERIVED_PARTS.items()
)
ADDRESS_PLACE = (
    "public.stewardship_refresh_address_holds_v1(jsonb,jsonb,boolean,jsonb)",
    "public.stewardship_refresh_address_place_v1(jsonb)",
    "public.stewardship_refresh_address_words_v1(text)",
)
NEW_MEMBER_READS = ("public.stewardship_new_member_ministry_held_v1(uuid,uuid)",)
QUESTION_FUNCTIONS = (
    "public.stewardship_family_words_v1(jsonb,integer,boolean)",
    "public.stewardship_family_ids_v1(jsonb,jsonb,jsonb,jsonb)",
    "public.stewardship_family_questions_change_v1(jsonb,jsonb)",
    "public.stewardship_family_page_shown_v1(jsonb,text)",
    "public.stewardship_question_answers_guard_v1(public.stewardship_submission,"
    "public.stewardship_campaign_configuration)",
)
BOX_FUNCTIONS = (
    "public.stewardship_family_design_v1(jsonb,jsonb)",
    "public.stewardship_box_answers_guard_v1(public.stewardship_submission,"
    "public.stewardship_campaign_configuration)",
)
ANSWER_GUARD_PARTS = tuple(
    f"public.{name}(public.stewardship_submission,"
    "public.stewardship_campaign_configuration,uuid)"
    for name in SUBMISSION_PARTS
)
FAMILY_PAGES_CHANGE = "public.stewardship_family_pages_change_v1(jsonb,jsonb)"
AUDIT_CHECK_PARTS = tuple(
    f"public.{name}({'text,jsonb' if name.endswith('_value_v1') else 'jsonb'})"
    for name in CONTEXT_PARTS
)
# The columns 0185 (#2202) adds, by table; its column on the latest-data
# export's request came and goes with the table.
SERIES_IN_FORCE_COLUMNS = (
    ("stewardship_daily_fact_set", "pledge_edits"),
    ("stewardship_daily_fact_set", "review_watermark"),
    ("stewardship_fact_demand", "requested_review_watermark"),
    ("stewardship_report_email_preparation", "review_watermark"),
)
CLOSURE_CREATED = {
    "public.stewardship_limitations_report_v1(uuid,jsonb)": (
        "stewardship_reports",
        "0013_retire_talents",
    ),
    "public.stewardship_admin_session_key_v1(text)": (
        "stewardship_accounts",
        "0017_admin_session_key_digests",
    ),
    "public.stewardship_portal_session_key_digest_v1()": (
        "stewardship_accounts",
        "0017_admin_session_key_digests",
    ),
    "public.stewardship_delivery_recipients_v1(uuid,uuid)": (
        "stewardship_jobs",
        "0022_mail_message_recipients",
    ),
    "public.stewardship_campaign_archive_guard_v1()": (
        "stewardship_reports",
        "0014_campaign_archives",
    ),
    "public.stewardship_campaign_archive_child_guard_v1()": (
        "stewardship_reports",
        "0014_campaign_archives",
    ),
    "public.stewardship_campaign_archive_child_insert_v1()": (
        "stewardship_reports",
        "0014_campaign_archives",
    ),
    "public.stewardship_proposal_resolution_guard_v1()": (
        "stewardship_responses",
        "0002_proposal_resolution",
    ),
    "public.stewardship_proposal_resolution_effect_v1()": (
        "stewardship_responses",
        "0002_proposal_resolution",
    ),
    "public.stewardship_ministry_roster_entry_guard_v1()": (
        "stewardship_workflows",
        "0002_roster_entries",
    ),
    "public.stewardship_ministry_roster_entry_effect_v1()": (
        "stewardship_workflows",
        "0002_roster_entries",
    ),
    "public.stewardship_backup_request_guard_v1()": (
        "stewardship_jobs",
        "0023_backup_request",
    ),
    "public.stewardship_timeline_export_capture_v1()": (
        "stewardship_reports",
        "0015_timeline_exports",
    ),
    "public.stewardship_timeline_export_binding_v1()": (
        "stewardship_reports",
        "0015_timeline_exports",
    ),
    **dict.fromkeys(
        (
            "public.stewardship_browser_day_start_v1(date,text)",
            "public.stewardship_information_report_v2(uuid,jsonb,integer,uuid,integer)",
            "public.stewardship_ministry_report_v3"
            "(uuid,jsonb,boolean,bigint[],integer,text,integer,integer)",
            "public.stewardship_ministry_report_v4"
            "(uuid,jsonb,uuid,integer,text,integer,integer)",
            "public.stewardship_information_export_capture_v2()",
            "public.stewardship_ministry_export_capture_v2()",
        ),
        ("stewardship_reports", "0016_report_local_days"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_campaign_comparison_v1(uuid,date,numeric[],uuid)",
            "public.stewardship_campaign_archive_renewal_v1(uuid,uuid,integer)",
        ),
        ("stewardship_reports", "0018_campaign_comparison"),
    ),
    "public.stewardship_delivery_recipient_outcomes_v1(uuid,uuid)": (
        "stewardship_jobs",
        "0024_mail_message_address_outcomes",
    ),
    **dict.fromkeys(
        (
            "public.stewardship_ministry_leaders_at_v1(uuid,uuid,uuid)",
            "public.stewardship_ministry_leader_changes_v1"
            "(uuid,uuid,uuid,uuid,uuid,uuid,uuid)",
        ),
        ("stewardship_accounts", "0018_leader_changes"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_comparison_export_capture_v1()",
            "public.stewardship_comparison_export_binding_v1()",
        ),
        ("stewardship_reports", "0020_comparison_exports"),
    ),
    "public.stewardship_dispatch_family_token_v1(uuid,uuid,uuid,bigint,uuid)": (
        "stewardship_jobs",
        "0025_dispatch_token_access",
    ),
    "public.stewardship_family_daily_resume_v1()": (
        "stewardship_jobs",
        "0026_daily_send_resume",
    ),
    **dict.fromkeys(
        (
            "public.stewardship_address_positions_v1(jsonb,integer)",
            "public.stewardship_address_retry_guard_v1()",
            "public.stewardship_address_retry_open_v1"
            "(uuid,uuid,bigint,uuid,text,text,integer)",
            "public.stewardship_address_retry_token_v1(uuid,uuid,uuid,bigint,uuid)",
            "public.stewardship_delivery_address_retries_v1(uuid,uuid)",
        ),
        ("stewardship_jobs", "0027_address_retry"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_debug_off_switch_guard_v1()",
            "public.stewardship_debug_logging_off_v1()",
        ),
        ("stewardship_jobs", "0028_debug_off_switch"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_source_drop_acceptance_guard_v1()",
            "public.stewardship_source_drop_acceptance_active_v1()",
        ),
        ("stewardship_source", "0008_drop_acceptance"),
    ),
    "public.stewardship_report_recipient_bounce_v1(uuid,uuid,text,uuid,text)": (
        "stewardship_jobs",
        "0030_bounce_report",
    ),
    # The campaign archive's answers read (0084, #1018). Its file also
    # re-adds export_report_known and replaces the export guards and the
    # request authorization; ``before_comparison_exports`` and
    # ``before_timeline_exports`` put those back as the base has them, and
    # this file, run again last, installs them as released.
    "public.stewardship_campaign_archive_answers_v1(uuid,timestamp with time zone)": (
        "stewardship_reports",
        "0023_campaign_archive_exports",
    ),
    **dict.fromkeys(
        (
            "public.stewardship_source_drop_example_guard_v1()",
            "public.stewardship_source_drop_example_attempt_v1()",
        ),
        ("stewardship_source", "0009_drop_examples"),
    ),
    "public.stewardship_source_snapshot_analyze_v1(uuid)": (
        "stewardship_source",
        "0010_snapshot_statistics",
    ),
    **dict.fromkeys(
        (
            "public.stewardship_publication_audited_v1(text,uuid,uuid,jsonb)",
            *(
                f"public.stewardship_publication_{name}_v1()"
                for name in (
                    "plan_guard",
                    "plan_effect",
                    "entity_guard",
                    "entity_effect",
                    "field_guard",
                    "confirmation_guard",
                    "confirmation_effect",
                    "outcome_guard",
                    "outcome_effect",
                )
            ),
        ),
        ("stewardship_responses", "0004_publication_plans"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_member_source_status_v1(uuid,text,bigint)",
            "public.stewardship_ministry_request_member_status_v1(uuid)",
        ),
        ("stewardship_reports", "0024_hide_gone_members"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_proposal_review_guard_v1()",
            "public.stewardship_proposal_review_effect_v1()",
        ),
        ("stewardship_responses", "0006_proposal_review"),
    ),
    "public.stewardship_debug_off_clear_v2()": (
        "stewardship_jobs",
        "0032_debug_off_clear_subject",
    ),
    # 0105 (#1404) creates the Campaign setup review table (in
    # CLOSURE_TABLES) with its guard and deferred audit check.
    **dict.fromkeys(
        (
            "public.stewardship_campaign_setup_review_guard_v1()",
            "public.stewardship_campaign_setup_review_effect_v1()",
        ),
        ("stewardship_accounts", "0025_campaign_setup_review"),
    ),
    # 0107 (#528, ADM-09.04) creates the edit guard on census changes; its
    # file also replaces 0096's review guard (CLOSURE_REPLACED below).
    "public.stewardship_proposal_edit_guard_v1()": (
        "stewardship_responses",
        "0008_proposal_review_edit",
    ),
    # 0109 (#1398) creates the discard table (in CLOSURE_TABLES) and these
    # functions; all of them go, so its file installs whole again. (Its two
    # for the latest-data export 0271 drops.)
    **dict.fromkeys(
        (
            "public.stewardship_export_window_v1()",
            "public.stewardship_export_ended_v1(uuid)",
            "public.stewardship_export_capture_cleared_v1(oid,jsonb,jsonb)",
            "public.stewardship_export_discard_v1(uuid,boolean)",
            "public.stewardship_export_discard_batch_v1(integer,boolean)",
            "public.stewardship_export_discard_due_v1(integer)",
        ),
        ("stewardship_reports", "0029_point_in_time_exports"),
    ),
    # 0115 (#530) creates the mail halt, clear signal and mailbox check
    # tables (in CLOSURE_TABLES) with their three guards; all go, so its
    # file installs whole again.
    **dict.fromkeys(
        (
            "public.stewardship_mail_halt_guard_v1()",
            "public.stewardship_mail_halt_clear_guard_v1()",
            "public.stewardship_mailbox_check_guard_v1()",
        ),
        ("stewardship_jobs", "0033_mail_halt_clear"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_delivery_ids_for_address_v1(text,uuid)",
            "public.stewardship_delivery_page_recipients_v1(uuid[],uuid)",
        ),
        ("stewardship_jobs", "0034_sent_mail_recipients"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_address_people_v1(text,uuid)",
            "public.stewardship_family_users_v1(bigint,uuid)",
        ),
        ("stewardship_accounts", "0031_person_identity_reads"),
    ),
    # 0120 (#1592) creates the Ministry leader email tables (in
    # CLOSURE_TABLES) and these functions, and replaces the four outbox
    # guards and the two task-type maps in place with bodies that keep every
    # earlier rule, so its file installs whole again, after 0077's file has
    # put the older task maps back.
    **dict.fromkeys(
        (
            "public.stewardship_leader_email_facts_v1(jsonb)",
            "public.stewardship_leader_emails_v1(text,uuid)",
            "public.stewardship_leader_email_request_guard_v1()",
            "public.stewardship_leader_email_cohort_immutable_v1()",
            "public.stewardship_leader_email_recipient_immutable_v1()",
            "public.stewardship_leader_email_cohort_binding_v1()",
            "public.stewardship_leader_email_render_v1(jsonb,uuid,uuid,text,jsonb)",
            "public.stewardship_leader_email_recipient_binding_v1()",
            "public.stewardship_leader_email_prepare_write_v1(text,jsonb)",
            "public.stewardship_leader_email_prepare_receipt_v1()",
            "public.stewardship_leader_email_dispatch_live_v1(uuid)",
            "public.stewardship_leader_email_dispatch_write_v1(text,jsonb,jsonb)",
        ),
        ("stewardship_jobs", "0035_leader_emails"),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_refresh_check_guard_v1()",
            "public.stewardship_refresh_check_start_guard_v1()",
        ),
        ("stewardship_workflows", "0004_refresh_checks"),
    ),
    # 0126 (#1685, provisional number) creates the Limitations review table
    # (in CLOSURE_TABLES) with its guard, deferred audit check, answer and
    # in-force reads and the report's v2 selection; all of them go, and the
    # column it adds to the information revisions goes too
    # (``before_information_limitation_review``), so its file installs whole
    # again, the revision guard's replacement included.
    **dict.fromkeys(
        (
            "public.stewardship_limitation_review_guard_v1()",
            "public.stewardship_limitation_review_effect_v1()",
            "public.stewardship_limitation_answer_v1(jsonb,text,text)",
            "public.stewardship_limitation_stated_v1(jsonb,text,text)",
            "public.stewardship_limitation_in_force_v1(uuid)",
            "public.stewardship_limitations_report_v2(uuid,jsonb)",
        ),
        ("stewardship_responses", "0013_information_limitation_review"),
    ),
    # 0127 (#1686, provisional number) creates the pledge review table (in
    # CLOSURE_TABLES) with these functions; all go, so its file installs
    # whole again.
    **dict.fromkeys(
        (
            "public.stewardship_pledge_answer_v1(jsonb,numeric)",
            "public.stewardship_pledge_review_states_v1(uuid,uuid)",
            "public.stewardship_pledge_review_guard_v1()",
            "public.stewardship_pledge_review_effect_v1()",
        ),
        ("stewardship_reports", "0032_pledge_review"),
    ),
    # 0129 (#1710) creates the census addition tables (in CLOSURE_TABLES)
    # with their guards and deferred audit checks, and replaces nothing, so
    # its file installs whole again.
    **dict.fromkeys(
        (
            "public.stewardship_census_addition_guard_v1()",
            "public.stewardship_census_addition_effect_v1()",
            "public.stewardship_census_addition_resolution_guard_v1()",
            "public.stewardship_census_addition_resolution_effect_v1()",
        ),
        ("stewardship_responses", "0015_census_additions"),
    ),
    # 0134 (#1704, provisional number) creates the pledge refresh check table
    # (in CLOSURE_TABLES) with its guard and the upcoming pledge selection,
    # and replaces 0127's pledge review guard, which 0127's own reinstall
    # puts back first; all go, so its file installs whole again after 0127's.
    **dict.fromkeys(
        (
            "public.stewardship_pledge_upcoming_v1(uuid,uuid,bigint)",
            "public.stewardship_pledge_refresh_items_v1(uuid,uuid)",
            "public.stewardship_pledge_refresh_check_guard_v1()",
        ),
        ("stewardship_reports", "0033_pledge_refresh_checks"),
    ),
    # 0135 (#1747, provisional number) creates the pledge open check table
    # (in CLOSURE_TABLES) with its guard, the stage selection and the
    # worker's v2 selection; it alters 0134's check outcomes and 0127's
    # review table (both made again first, being closure tables) and
    # replaces both earlier guards, which their own reinstalls put back
    # first; all go, so its file installs whole again after 0134's.
    **dict.fromkeys(
        (
            "public.stewardship_pledge_stages_v1(uuid,uuid)",
            "public.stewardship_pledge_refresh_items_v2(uuid,uuid,uuid)",
            "public.stewardship_pledge_open_check_guard_v1()",
        ),
        ("stewardship_reports", "0034_pledge_conflicts"),
    ),
    "public.stewardship_refresh_census_source_v1(uuid,uuid,text,text,text)": (
        "stewardship_workflows",
        "0005_census_refresh_sources",
    ),
    "public.stewardship_refresh_address_key_v1(jsonb)": (
        "stewardship_responses",
        "0019_published_refresh_conflicts",
    ),
    # 0141 (#1670, provisional number) creates the added Member link table
    # (in CLOSURE_TABLES), its guard and the definer candidates function;
    # all go, so its file installs whole again (and replaces the two
    # Ministry selections; see CLOSURE_REPLACED_ONLY).
    **dict.fromkeys(
        (
            "public.stewardship_added_member_candidates_v1(uuid,uuid)",
            "public.stewardship_added_member_link_guard_v1()",
        ),
        ("stewardship_responses", "0021_added_member_links"),
    ),
    # 0142 (#1557) creates the participation Summary capture table (in
    # CLOSURE_TABLES) with its guard and the request table's deferred check;
    # all go, so its file installs whole again, after 0109's, whose discard
    # it replaces (``CLOSURE_OLD_BODIES`` puts it back after 0109's file
    # runs again on its own).
    **dict.fromkeys(
        (
            "public.stewardship_participation_export_capture_v1()",
            "public.stewardship_participation_export_summary_v1()",
        ),
        ("stewardship_reports", "0036_participation_summary"),
    ),
    # 0145 (#1562) creates only Sent mail's Member-name read.
    "public.stewardship_delivery_page_member_names_v1(uuid[],uuid)": (
        "stewardship_jobs",
        "0036_page_member_names",
    ),
    # 0156 (#1786) creates the report email tables (in
    # CLOSURE_TABLES) and these functions, and replaces the two task-type
    # maps with 0120's bodies plus report_email_prepare, so its file installs
    # whole again after 0120's.
    **dict.fromkeys(
        (
            "public.stewardship_report_next_send_v1(jsonb,date,date,date)",
            "public.stewardship_report_slot_due_v1(jsonb,date,date,text,text)",
            "public.stewardship_report_due_v1(uuid,text)",
            "public.stewardship_report_email_scope_v1(uuid,uuid,uuid,text,uuid)",
            "public.stewardship_report_email_live_v1(uuid,uuid,bigint,uuid)",
            "public.stewardship_report_email_page_v1(jsonb,jsonb)",
            "public.stewardship_report_email_predecessors_v1(uuid,text,uuid)",
            "public.stewardship_report_email_replacement_v1(jsonb)",
            "public.stewardship_report_email_slots_v1(uuid,text)",
            "public.stewardship_report_email_inputs_v1("
            "jsonb,jsonb,timestamp with time zone,date,date,text)",
            "public.stewardship_report_email_cohort_v1(jsonb,uuid)",
            "public.stewardship_report_email_current_v1(uuid,text,text,text)",
            "public.stewardship_report_email_label_v1(text,text,text)",
            "public.stewardship_report_email_skipped_v1(uuid)",
            "public.stewardship_report_email_requests_v1("
            "uuid,uuid,timestamp with time zone)",
            "public.stewardship_report_email_preparation_guard_v1()",
            "public.stewardship_report_email_source_commit_v1()",
            "public.stewardship_report_email_snapshot_guard_v1()",
            "public.stewardship_report_email_snapshot_commit_v1()",
            "public.stewardship_report_email_recipient_guard_v1()",
            "public.stewardship_report_email_render_v1(jsonb,uuid,text,text,text)",
            "public.stewardship_report_email_write_admitted_v1(text,jsonb,jsonb)",
            "public.stewardship_report_email_mail_write_v1(uuid,text,jsonb,jsonb)",
            "public.stewardship_report_email_mail_commit_v1()",
            "public.stewardship_report_email_reason_v1(text)",
            "public.stewardship_report_email_completion_v1(jsonb)",
            "public.stewardship_report_email_settle_v1()",
            "public.stewardship_report_email_dispatch_live_v1(uuid,boolean)",
            "public.stewardship_report_email_seed_v1(uuid,uuid)",
            "public.stewardship_report_email_dispatch_write_v1(text,jsonb,jsonb)",
            "public.stewardship_report_email_manual_guard_v1()",
            "public.stewardship_report_email_manual_allocate_v1()",
            "public.stewardship_report_email_immutable_v1()",
            "public.stewardship_report_email_pin_retained_v1()",
        ),
        ("stewardship_reports", "0040_report_pipeline"),
    ),
    # 0161 (#1786) creates these two and replaces many base
    # and closure functions and views in place (``before_report_conversion``
    # puts those back while the swap is pending), so its file installs
    # whole again after 0156's.
    **dict.fromkeys(
        (
            "public.stewardship_digest_work_open_v1()",
            "public.stewardship_report_slots_v1(uuid,timestamp with time zone)",
        ),
        ("stewardship_reports", "0041_report_conversion"),
    ),
    # 0162 (#1835) creates the coverage comparison, adds a
    # column to 0156's recipient table (in CLOSURE_TABLES) and replaces
    # 0156's recipient guard and 0161's completion view. All three files'
    # objects are dropped, so 0156's file runs again first, then 0161's
    # (their entries are above, in that order), and then 0162's, whole,
    # puts back the column, guard, view and function.
    "public.stewardship_report_email_prior_v1(uuid,text)": (
        "stewardship_reports",
        "0042_report_recovery_coverage",
    ),
    # 0164 (#1872) creates the coverage decision table (in
    # CLOSURE_TABLES) with its guard and replaces 0162's comparison; after
    # 0171's file runs again (its entry is above), 0164's, whole, puts back
    # the table, guard and its comparison. 0165's waiting read is in
    # runtime_grants.CLOSURE_FUNCTIONS, which installs it again on its own.
    "public.stewardship_report_email_coverage_decision_guard_v1()": (
        "stewardship_reports",
        "0043_report_coverage_decisions",
    ),
    # 0167 (#1925) creates only this Administrator-only read and replaces
    # nothing, so its file installs whole again.
    "public.stewardship_address_leader_scope_v1(text,uuid)": (
        "stewardship_accounts",
        "0033_address_leader_scope",
    ),
    # 0169 (#1594): the Ministry requests Leaders column's definer.
    "public.stewardship_ministry_leader_coverage_v1(text,uuid)": (
        "stewardship_reports",
        "0045_ministry_leader_coverage",
    ),
    # 0172 (#1932): the Family campaign statistics definer.
    "public.stewardship_family_campaign_analyze_v1(uuid)": (
        "stewardship_campaigns",
        "0018_family_statistics",
    ),
    # 0173 (#2036) creates the report email test table (in CLOSURE_TABLES)
    # with these functions, its triggers on the outbox and task tables, and
    # replaces six of 0161's functions in place. After 0161's file runs again
    # (its entry is above), 0173's, whole, puts all of it back.
    **dict.fromkeys(
        (
            "public.stewardship_report_email_test_mutable_v1()",
            "public.stewardship_report_email_test_settled_v1(uuid)",
            "public.stewardship_report_email_test_guard_v1()",
            "public.stewardship_report_email_test_settle_v1()",
            "public.stewardship_report_email_test_live_v1(uuid)",
            "public.stewardship_report_email_test_render_v1(jsonb,uuid)",
            "public.stewardship_report_email_test_write_v1(text,jsonb)",
            "public.stewardship_report_email_test_dispatch_live_v1(uuid)",
            "public.stewardship_report_email_test_dispatch_write_v1(text,jsonb,jsonb)",
        ),
        ("stewardship_reports", "0047_report_email_test"),
    ),
    # 0174 (#1554) creates the setup organization lookup table (in
    # CLOSURE_TABLES) with these functions and two triggers on the setup
    # attempt, and replaces the setup credential guard and the safe context
    # in place (see their CLOSURE_REPLACED_ONLY entries). Its file, whole,
    # puts all of it back.
    **dict.fromkeys(
        (
            "public.stewardship_setup_parishsoft_lookup_mutable_v1()",
            "public.stewardship_setup_lookup_list_valid_v1(jsonb)",
            "public.stewardship_setup_owner_live_v1(uuid)",
            "public.stewardship_setup_parishsoft_lookup_guard_v1()",
            "public.stewardship_setup_scrub_lookups_v1()",
            "public.stewardship_setup_load_organization_v1()",
        ),
        ("stewardship_accounts", "0035_parishsoft_organization_choice"),
    ),
    # 0176 (#269): the Test access re-check's backup destination definer.
    "public.stewardship_backup_destination_v1()": (
        "stewardship_jobs",
        "0038_probe_settings_changed",
    ),
    # 0178 (#2123) creates the review wizard's run table (in CLOSURE_TABLES)
    # and its invoker-rights guard; its file, whole, puts both back.
    "public.stewardship_review_run_guard_v1()": (
        "stewardship_reports",
        "0048_review_run",
    ),
    # 0183 (#2201): the setup parish data check's guards, its end-of-setup
    # discard and the setup attempt's freeze check.
    **dict.fromkeys(
        (
            "public.stewardship_setup_source_check_mutable_v1()",
            "public.stewardship_setup_source_check_guard_v1()",
            "public.stewardship_setup_discard_checks_v1()",
            "public.stewardship_setup_freeze_check_v1()",
        ),
        ("stewardship_accounts", "0038_setup_source_check"),
    ),
    # 0184 (#2202): the statistics capture's pledge Edits in force.
    "public.stewardship_pledge_edits_in_force_v1(uuid)": (
        "stewardship_reports",
        "0051_statistics_in_force",
    ),
    # 0185 (#2202): the fact generations' pledge review watermark and
    # Edits, and the trigger that records the Edits.
    **dict.fromkeys(
        (
            "public.stewardship_pledge_review_watermark_v1(uuid)",
            "public.stewardship_fact_pledge_edits_v1(uuid)",
            "public.stewardship_fact_pledge_edits_record_v1()",
        ),
        ("stewardship_reports", "0052_series_in_force"),
    ),
    # 0189 (#2293): the Ministry roster date and the roster read as of a
    # date; its file, whole, puts both back with its refresh check guard.
    **dict.fromkeys(
        (
            "public.stewardship_ministry_roster_date_v1(uuid,uuid)",
            "public.stewardship_response_ministry_held_v1(uuid,uuid,text,integer,date)",
        ),
        ("stewardship_responses", "0033_commitment_roster_date"),
    ),
    # 0194 (#2320) creates the name series, last name and two-surname
    # name helpers; its file's other statements replace in place, so
    # running it whole again is safe. It comes last: it replaces the
    # Additional information selection v2, which 0064's file (above)
    # makes again, and records the grants of what it replaces first.
    **dict.fromkeys(
        (
            "public.stewardship_name_series_v1(text[])",
            "public.stewardship_family_last_name_v1(jsonb)",
            "public.stewardship_family_heads_name_v2(text,boolean,text[])",
        ),
        ("stewardship_reports", "0054_mixed_surname_names"),
    ),
    # 0196 (#2331): the report email's open requests without the Ignored
    # ones, each with its stage; its file, whole, puts it back with its
    # replaced guards.
    "public.stewardship_report_email_requests_v2(uuid,uuid,timestamp with time zone)": (
        "stewardship_reports",
        "0055_report_email_population",
    ),
    # 0199 (#2362): the maintenance task's Family and anonymous session
    # purges.
    **dict.fromkeys(
        (
            "public.stewardship_family_session_purge_v1(uuid[])",
            "public.stewardship_anonymous_session_purge_v1(integer)",
        ),
        ("stewardship_accounts", "0040_family_session_purge"),
    ),
    # 0205 (#2506): Load again's predicate; see the note above.
    "public.stewardship_setup_final_retry_v1(uuid,uuid,bigint,uuid)": (
        "stewardship_accounts",
        "0044_setup_final_load_again",
    ),
    # 0207 (#2418): the Ministries page's Leaders tabs' definer.
    "public.stewardship_ministry_leader_list_v1(text,uuid)": (
        "stewardship_accounts",
        "0046_ministry_leader_list",
    ),
    # 0208 (#531): the Family send stop's readers, guard, effect and
    # occurrence trigger. Its table is in CLOSURE_TABLES; the predicate the
    # resume plan reads (stewardship_family_send_stopped_v1) is in the
    # baseline too and stays, so the plan's views are not dropped.
    **dict.fromkeys(
        (
            "public.stewardship_family_send_stop_rows_v1(uuid,uuid,text,bigint)",
            "public.stewardship_family_send_stop_impact_v1(uuid,uuid,text,bigint)",
            "public.stewardship_family_send_stop_guard_v1()",
            "public.stewardship_family_send_stop_effect_v1()",
            "public.stewardship_family_send_stop_occurrence_v1()",
        ),
        ("stewardship_campaigns", "0022_family_send_stop"),
    ),
    # 0212 (#205): the Testing draft's links definer.
    "public.stewardship_draft_links_v1("
    "uuid,text,text,uuid[],uuid[],text[],text[],uuid)": (
        "stewardship_campaigns",
        "0023_draft_links",
    ),
    # 0216 (#2553): the stop carry; see the note above. After 0208's entries,
    # so its file runs after 0208's and keeps 0216's guard.
    "public.stewardship_family_send_stop_carry_v1()": (
        "stewardship_campaigns",
        "0025_carry_send_stop",
    ),
    # 0261 (#3590): the update notice's guard. Its table is in CLOSURE_TABLES.
    "public.stewardship_update_notice_guard_v1()": (
        "stewardship_jobs",
        "0053_update_notice",
    ),
    # 0270 (#3868): the log entry of a follow-up's halt. Its trigger goes with
    # 0077's table, whose file runs before this one.
    "public.stewardship_follow_up_halt_log_v1()": (
        "stewardship_jobs",
        "0057_follow_up_halt_log",
    ),
    # 0280 (#1063): the archive's answers to the parish's own questions.
    "public.stewardship_campaign_archive_questions_v1(uuid,timestamp with time zone)": (
        "stewardship_reports",
        "0071_archive_parish_answers",
    ),
    # 0281 (#527): the starting file's guard. Its table is in CLOSURE_TABLES.
    "public.stewardship_campaign_setup_file_guard_v1()": (
        "stewardship_accounts",
        "0051_campaign_setup_file",
    ),
}
# 0233's five functions (#3151); see the note above CLOSURE_CREATED.
SCOPED_MINISTRY_READS = (
    "public.stewardship_ministry_followup_v3("
    "uuid,jsonb,boolean,bigint[],uuid,text,uuid,uuid,integer,integer)",
    "public.stewardship_ministry_followup_v4("
    "uuid,jsonb,uuid,text,uuid,uuid,integer,integer)",
    "public.stewardship_ministry_report_v5("
    "uuid,jsonb,boolean,bigint[],text,uuid,integer,text,integer,integer)",
    "public.stewardship_ministry_report_v6("
    "uuid,jsonb,uuid,text,uuid,integer,text,integer,integer)",
    "public.stewardship_ministry_packet_v2("
    "uuid,bigint[],boolean,boolean,bigint[],text,uuid)",
)


# 0234's two functions (#3151); see the note above CLOSURE_CREATED.
SCOPED_PLEDGE_READS = (
    "public.stewardship_financial_report_v2(uuid,jsonb,text,uuid,integer,integer)",
    "public.stewardship_limitations_report_v3(uuid,jsonb,text,uuid)",
)


# 0235's two functions (#3151); see the note above CLOSURE_CREATED.
OPEN_ANSWERS = (
    "public.stewardship_answers_open_v1(uuid,uuid)",
    "public.stewardship_addition_rehearsal_v1(uuid,timestamptz)",
)


# 0236's functions (#3151), handled as 0234's are, after them: the Testing
# requests read, and the go-live refusal of a report email test, which is
# dropped with its trigger.
TESTING_REPORT_EMAILS = (
    "public.stewardship_report_email_requests_v3(uuid,uuid,timestamptz,uuid)",
    "public.stewardship_report_email_test_open_v1()",
)


# 0237's functions (#3151), handled the same way, after them: the Testing
# export marker's and the purge, which is dropped with its trigger.
TESTING_EXPORTS = (
    "public.stewardship_export_rehearsal_v1(jsonb)",
    "public.stewardship_export_rehearsal_open_v1(uuid,jsonb)",
    "public.stewardship_export_record_purged_v1(text,jsonb)",
    "public.stewardship_testing_export_purge_v1()",
)


# 0238's three functions (#3151); see the note above CLOSURE_CREATED.
SCOPED_STREAM_READS = (
    "public.stewardship_pledge_review_states_v2(uuid,text,uuid,uuid)",
    "public.stewardship_pledge_stages_v2(uuid,text,uuid,uuid)",
    "public.stewardship_information_report_v3("
    "uuid,jsonb,text,uuid,integer,uuid,integer)",
)
# 0239's two functions (#3173); see the note above CLOSURE_CREATED.
SCOPED_PLEDGE_EDITS = (
    "public.stewardship_pledge_edits_in_force_v2(uuid,text,uuid)",
    "public.stewardship_fact_pledge_edits_v2(uuid,text,uuid)",
)
# The live selections 0238 made read through those and 0234's.
WRAPPED_SELECTIONS = (
    "stewardship_pledge_review_states_v1",
    "stewardship_pledge_stages_v1",
    "stewardship_limitations_report_v2",
    "stewardship_information_report_v2",
)


# The CLOSURE_TABLES entries that are views: the report email completion
# proof (0156, #1786).
CLOSURE_VIEWS = {"stewardship_report_email_completion_ready"}


# CLOSURE_TABLES entries whose migration's frozen file creates no function
# for ``CLOSURE_CREATED`` to find missing, with that migration: when
# ``swap_pending`` has dropped the table, its file runs again whole. 0223's
# tables (#2922) use the shared source guards.
CLOSURE_TABLE_FILES = dict.fromkeys(
    ("stewardship_source_unattributed", "stewardship_snapshot_unattributed"),
    ("stewardship_source", "0011_unattributed_giving"),
)


# A closure migration whose frozen file only replaces functions another
# closure file creates, with that file's migration: when ``swap_pending``
# installs the creating file again, the replacing one runs again after it,
# so later tests keep the replaced bodies. Running it twice is harmless.
CLOSURE_RERUN = {
    ("stewardship_responses", "0005_publication_worker"): (
        "stewardship_responses",
        "0004_publication_plans",
    ),
    ("stewardship_reports", "0025_removed_ministry_gone_members"): (
        "stewardship_reports",
        "0024_hide_gone_members",
    ),
    # 0171 (#1834) drops the digest write functions and triggers that
    # ``before_retire_digests`` makes again and narrows the definition check
    # 0161's file widens, so it runs again after 0161's.
    ("stewardship_reports", "0046_retire_digests"): (
        "stewardship_reports",
        "0041_report_conversion",
    ),
}


# Columns a later closure migration's frozen file adds to an existing table,
# with the migration that adds them. ``swap_pending`` drops each (with the
# ``before_*`` statements) and, unless the test's full migration added it
# again, installs it again afterwards from its migration's frozen file.
CLOSURE_ALTERED = {
    # 0185 (#2202): the fact identity's pledge review watermark and Edits.
    **dict.fromkeys(
        SERIES_IN_FORCE_COLUMNS, ("stewardship_reports", "0052_series_in_force")
    ),
    ("stewardship_submission", "entered_by_id"): (
        "stewardship_responses",
        "0003_staff_entered",
    ),
    ("stewardship_daily_digest_ready", "comparison"): (
        "stewardship_reports",
        "0021_digest_comparison",
    ),
    ("stewardship_recipient_refusal", "kind"): (
        "stewardship_jobs",
        "0030_bounce_report",
    ),
    ("stewardship_branding_bundle", "mode"): (
        "stewardship_accounts",
        "0021_branding_bundle_mode",
    ),
    ("stewardship_daily_digest_ready", "funnel_chart"): (
        "stewardship_reports",
        "0022_digest_funnel_charts",
    ),
    ("stewardship_proposal_review", "accepted_base"): (
        "stewardship_responses",
        "0009_conflict_resolution",
    ),
    # 0131 (#1684, provisional number) adds five Ministry request and
    # revision columns; one entry, so its file runs once
    # (``before_ministry_review_pipeline`` drops them all).
    ("stewardship_ministry_request", "reviewed_ministry_duid"): (
        "stewardship_workflows",
        "0003_ministry_review_pipeline",
    ),
    # 0136 (#1753, provisional number) adds the responses' upcoming pledge
    # with its INSERT guard and replaces 0135's stage selection in place,
    # which 0135's reinstall (``CLOSURE_CREATED``) puts back first; its file
    # then runs whole again (``before_submission_upcoming_pledge`` drops the
    # column and the guard).
    ("stewardship_submission", "upcoming_pledge"): (
        "stewardship_responses",
        "0018_submission_upcoming_pledge",
    ),
    ("stewardship_family_form_baseline", "reviewed_view"): (
        "stewardship_responses",
        "0022_reviewed_form_shown_items",
    ),
    ("stewardship_submission", "card_answers"): (
        "stewardship_responses",
        "0041_card_answers",
    ),
}


# Functions a later closure migration's frozen file replaces in place after
# an earlier one in CLOSURE_CREATED or CLOSURE_ALTERED made or replaced
# them, with that migration and a phrase only its body has. Installing the
# earlier file again (above) puts the earlier body back, so
# ``swap_pending`` runs the later file again unless the body already has
# the phrase. 0088 (#1207) replaces 0078's
# debug-off switch guard with the Testing-only web clear. 0089 (#1201)
# replaces the safe context that 0083's file brings back (and the event
# check 0078's file brings back) with its own, which admits 'retry_refusal'.
# 0094 (#1216) replaces 0056's and 0064's report selections; its file also
# puts back the Ministry selections 0092's and 0093's files ran again
# (``CLOSURE_RERUN``) with older bodies, as it runs after them. 0095 (#1286)
# replaces the comparison function 0067's and 0072's files bring back.
# 0100 (#720) replaces the information selection 0094 also replaces, so its
# entry comes after 0094's: 0094's file, run again for the limitations
# report, puts that selection back without the counts first.
# 0101 (#528) replaces the task-type maps 0077's file brings back.
# 0107 (#528, ADM-09.04) replaced the review guard 0096's file brings back
# with the one that also admits an edited value, and 0108's file (run by
# ``CLOSURE_ALTERED``) with the accepted base; 0128 (#1683) replaces it last,
# for the review pipeline, and 0130 (#1719) after it, for an edited
# address; neither creates anything, so 0130's file (the latest body) runs
# again whenever the guard lacks its phrase.
# 0110 (#558) replaces the baseline financial selection that 0094's file,
# run again above for the limitations report, puts back without the
# browser-zone days, so its entry comes after 0094's.
# 0119 (#1591) replaces the packet and report selections that 0094's file
# puts back without the requesting Member's consent, so their entry comes
# after 0094's, whose rerun the limitations report alone now triggers.
# 0140 (#1718, provisional number) replaces both again, whole, listing a
# request under the Ministry its Edit carried forward, so its file (which
# holds 0119's consent too) is the one that runs.
CLOSURE_REPLACED = {
    "public.stewardship_debug_off_switch_guard_v1()": (
        ("stewardship_jobs", "0031_debug_allow"),
        "clears the debug-off switch in Production",
    ),
    "public.stewardship_safe_context_v1(text,jsonb)": (
        ("stewardship_audit", "0003_retry_refusal_log"),
        "'retry_refusal'",
    ),
    "public.stewardship_limitations_report_v1(uuid,jsonb)": (
        ("stewardship_reports", "0026_source_status_names"),
        NAME_NOT_RECORDED,
    ),
    "public.stewardship_campaign_comparison_v1(uuid,date,numeric[],uuid)": (
        ("stewardship_reports", "0027_canonical_timezone"),
        "stewardship_timezone_name_v1(selected.timezone)",
    ),
    "public.stewardship_information_report_v2(uuid,jsonb,integer,uuid,integer)": (
        ("stewardship_reports", "0028_information_status_counts"),
        "'counts',(SELECT jsonb_build_object(",
    ),
    "public.stewardship_financial_report_v1(uuid,jsonb,integer,integer)": (
        ("stewardship_reports", "0030_financial_local_days"),
        "CASE WHEN zoned THEN",
    ),
    **dict.fromkeys(
        (
            "public.stewardship_ministry_packet_v1"
            "(uuid,bigint[],boolean,boolean,bigint[])",
            "public.stewardship_ministry_report_v3"
            "(uuid,jsonb,boolean,bigint[],integer,text,integer,integer)",
        ),
        (
            ("stewardship_reports", "0035_edited_ministry_contacts"),
            "coalesce(r.reviewed_ministry_duid,r.ministry_duid) AS ministry_duid",
        ),
    ),
    **dict.fromkeys(
        (
            "public.stewardship_task_type_login_v1(text)",
            "public.stewardship_task_type_creators_v1(text)",
        ),
        (("stewardship_responses", "0007_publication_tasks"), "census_publication"),
    ),
    "public.stewardship_proposal_review_guard_v1()": (
        ("stewardship_responses", "0016_census_address_guard"),
        "PERFORM public.stewardship_response_address_guard_v1(NEW.admin_value);",
    ),
    "public.stewardship_response_derived_guard_v1()": (
        ("stewardship_responses", "0010_upstream_at_check"),
        "f.outcome='already_in_parishsoft'",
    ),
    "public.stewardship_publication_confirmation_guard_v1()": (
        ("stewardship_responses", "0010_upstream_at_check"),
        "p.version<>f.proposal_version+1",
    ),
    # 0133 (#1737) replaces 0060's resolution guard and 0132's refresh
    # check guard, which those files bring back; it creates nothing, so its
    # file runs again whole. 0139 (#1773, provisional number) replaced the
    # resolution guard on 0138's body (which keeps 0133's), and 0146 (#1840,
    # below) replaces it last on 0139's.
    "public.stewardship_refresh_check_guard_v1()": (
        ("stewardship_responses", "0017_entered_incorrectly_fixes"),
        "k.item_version=change.version-1",
    ),
    # 0146 (#1840) replaces the resolution guard (0139's
    # body), the resolution effect check (0060's) and the derived guard
    # (0138's). The reruns of 0060's and 0138's files (CLOSURE_CREATED) and
    # of 0133's (the entry above, which must come first) bring back older
    # bodies; 0146 creates nothing, so its file runs again whole, after
    # them. The derived guard's later reruns are undone by
    # ``CLOSURE_REPLACED_ONLY``.
    "public.stewardship_proposal_resolution_guard_v1()": (
        ("stewardship_responses", "0023_census_terminal_undo"),
        "undo:=NEW.action='reopened' AND NOT replaced",
    ),
    "public.stewardship_proposal_resolution_effect_v1()": (
        ("stewardship_responses", "0023_census_terminal_undo"),
        "AND NOT (proposal.decision='approved' AND proposal.execution='pending'))",
    ),
    # 0147 (#1840) alters 0129's resolution table and
    # replaces its three guards, which 0129's reinstall (CLOSURE_CREATED)
    # brings back without the undo; it creates nothing, and each statement
    # can run again, so its file runs again whole.
    "public.stewardship_census_addition_resolution_guard_v1()": (
        ("stewardship_responses", "0024_census_addition_undo"),
        "Census addition step does not follow its latest step",
    ),
    # 0148 (#1840) replaces 0061's roster entry guard
    # (CLOSURE_CREATED) and 0131's request and revision guards (its file
    # runs again through CLOSURE_ALTERED), which those reruns bring back
    # older; it creates nothing, so its file runs again whole.
    "public.stewardship_ministry_roster_entry_guard_v1()": (
        ("stewardship_workflows", "0007_ministry_terminal_undo"),
        "Clearing Entered in ParishSoft needs its Back to review with a note",
    ),
    "public.stewardship_ministry_revision_guard_v1()": (
        ("stewardship_workflows", "0007_ministry_terminal_undo"),
        "undo := reopen AND NEW.state='resolved';",
    ),
    "public.stewardship_ministry_request_guard_v1()": (
        ("stewardship_workflows", "0007_ministry_terminal_undo"),
        "NEW.resolution_source_id := NULL;",
    ),
    # 0149 (#1840) replaces 0135's pledge review guard
    # and widens 0127's state check, both of which 0127's and 0135's reruns
    # (CLOSURE_CREATED) bring back older; it creates nothing, so its file
    # runs again whole.
    "public.stewardship_pledge_review_guard_v1()": (
        ("stewardship_reports", "0038_pledge_terminal_undo"),
        "item.stage IN ('entered_by_hand','entered_incorrectly','confirmed')",
    ),
    # 0150 (#1840) replaces 0126's information revision
    # guard, which 0126's file (CLOSURE_CREATED) brings back; it creates
    # nothing, so its file runs again whole.
    "public.stewardship_information_revision_guard_v1()": (
        ("stewardship_responses", "0025_information_handled_undo"),
        "Undoing a handled request needs a note",
    ),
    # 0151 (#1840) replaces 0126's limitation review
    # guard, which 0126's file (CLOSURE_CREATED) makes again; it creates
    # nothing, so its file runs again whole.
    "public.stewardship_limitation_review_guard_v1()": (
        ("stewardship_responses", "0026_limitation_handled_undo"),
        "WHEN 'handled' THEN NEW.decision='accepted'",
    ),
    # 0224 (#2922) widens 0142's participation capture guard, which 0142's
    # file (CLOSURE_CREATED) makes again; it creates nothing, so its file
    # runs again whole.
    "public.stewardship_participation_export_capture_v1()": (
        ("stewardship_reports", "0060_participation_unattributed_row"),
        "NOT IN (2,4,5)",
    ),
}


# Functions a ``CLOSURE_REPLACED`` file brings back with an older body that a
# still later closure file replaces again, with that file and its phrase;
# run after ``CLOSURE_REPLACED`` the same way. 0102 (#1353) widens 0089's
# safe context, which 0089's rerun (for its event check) puts back, and
# 0104 (#1402) widens 0102's again with the setup sign-in age, so 0104's
# file, whose body holds both, is the one that runs.
CLOSURE_REPLACED_AGAIN = {
    "public.stewardship_safe_context_v1(text,jsonb)": (
        ("stewardship_accounts", "0024_setup_sign_in_hour"),
        "'sign_in_age_seconds']",
    ),
}


# Run after ``CLOSURE_REPLACED_AGAIN`` the same way: 0106 (#1403) widens
# 0104's safe context with the refusal schema, and its file also puts back
# the event check and log writer that 0089's rerun made older. 0111 (#1499)
# replaces 0104's setup credential guard, which 0104's rerun above brings
# back, so 0111's file runs again too (its index and constraint statements
# are idempotent).
CLOSURE_REPLACED_LAST = {
    "public.stewardship_safe_context_v1(text,jsonb)": (
        ("stewardship_audit", "0004_admin_input_refusal_log"),
        "WHEN 'refusal' THEN",
    ),
    "public.stewardship_setup_secret_guard_v1()": (
        ("stewardship_accounts", "0026_setup_slack_off"),
        "IF attempt.state='collecting' THEN",
    ),
    # 0158 (#1889) drops the Ignored-reopen note from six guards whose files
    # (0130, 0146, 0148 to 0151) ``CLOSURE_REPLACED`` reruns above; it
    # creates nothing, so its file runs again whole. Each new body names
    # the issue.
    **dict.fromkeys(
        (
            "public.stewardship_proposal_review_guard_v1()",
            "public.stewardship_proposal_resolution_guard_v1()",
            "public.stewardship_ministry_revision_guard_v1()",
            "public.stewardship_pledge_review_guard_v1()",
            "public.stewardship_information_revision_guard_v1()",
            "public.stewardship_limitation_review_guard_v1()",
        ),
        (("stewardship_responses", "0028_ignored_note_optional"), "(#1889)"),
    ),
    # 0181 (#2177), after 0158's reruns: see the note above CLOSURE_CREATED.
    "public.stewardship_pledge_review_states_v1(uuid,uuid)": (
        ("stewardship_reports", "0049_pledge_share_methods"),
        "coalesce(v.reviewed_shares,b.answer->'shares')",
    ),
    # 0210 (#531), after the reruns of 0120's and 0161's files: see the note
    # above CLOSURE_CREATED. Each key's phrase is only in 0210's body.
    "public.stewardship_delivery_control_effect_v1()": (
        ("stewardship_jobs", "0045_testing_pause"),
        "m.mode=current_mode",
    ),
    "public.stewardship_outbox_state_v1()": (
        ("stewardship_jobs", "0045_testing_pause"),
        "Testing delivery is paused",
    ),
}


# Run after ``CLOSURE_REPLACED_LAST``: closure migrations whose frozen
# files replace a check constraint in place, by (table, constraint), with
# the text that marks the later definition. 0187 (#2228) widened the
# operational event check that 0106's rerun above puts back older; 0213
# (#2548) widens it again, keeping 0187's names, so its entry takes 0187's
# place. 0213's file re-creates that check and replaces the log writer in
# place (with its latest body), so it runs again whole.
CLOSURE_CONSTRAINTS = {
    ("stewardship_operational_log", "operational_event_safe"): (
        ("stewardship_audit", "0009_backup_key_openssl"),
        "'backup_key_unusable'",
    ),
}


# Run after ``CLOSURE_CONSTRAINTS``: closure migrations whose frozen files
# replace a view in place, by view, with the text that marks the later
# definition. 0294 (#4145) replaces 0211's resume plan, itself 0208's, whose
# rerun above puts back the oldest; its file only replaces that view, so it runs
# again whole. So does 0267 (#3783), which replaces 0161's view.
CLOSURE_REPLACED_VIEWS = {
    "public.stewardship_delivery_family_recovery": (
        ("stewardship_campaigns", "0036_later_reminder"),
        "'later_reminder'",
    ),
    "public.stewardship_delivery_digest_recovery": (
        ("stewardship_campaigns", "0031_resume_paused_reports"),
        "'paused_ranges'",
    ),
}


# Closure migrations whose frozen files replace, in place, functions that a
# reinstalled earlier file (``CLOSURE_CREATED``, ``CLOSURE_ALTERED`` or
# runtime_grants.CLOSURE_FUNCTIONS) brings back with an older body, with
# the text that marks such an older body.
CLOSURE_OLD_BODIES = {
    ("stewardship_accounts", "0022_drop_ministry_activity"): (
        "stewardship_ministry_activity"
    ),
    # 0142 (#1557) replaces 0109's discard, which 0109's file (its routines
    # in CLOSURE_CREATED and runtime_grants.CLOSURE_FUNCTIONS) brings back
    # without the participation capture; only that older body goes straight
    # from the capture loop to the pins.
    ("stewardship_reports", "0036_participation_summary"): (
        "END LOOP;\n    DELETE FROM stewardship_fact_pin"
    ),
    # 0209 (#2541) replaces 0076's daily resume definer, which 0076's file
    # brings back with the Gmail-era Family limit.
    ("stewardship_jobs", "0044_relay_daily_resume"): "remaining<1600",
}


def rerun_old_bodies(cursor, migrations):
    """Replace again each older body a ``CLOSURE_OLD_BODIES`` file replaced.

    ``migrations`` is the loader's ``disk_migrations``. Only a function that
    exists and still holds the older body's marker is replaced, from its
    statement in the file (with the file's ``SECURITY DEFINER`` alter for
    it), so this also works while ``swap_pending`` has dropped some of them
    and ``closure_functions_absent`` puts its own back first.
    """
    for key, marker in CLOSURE_OLD_BODIES.items():
        module = sys.modules[migrations[key].__module__]
        text = Path(module.FROZEN_SQL).read_text(encoding="utf-8")
        names = re.findall(r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(", text, re.M)
        for name in names:
            cursor.execute(
                "SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname='public' AND p.proname=%s AND strpos(p.prosrc, %s)>0",
                [name, marker],
            )
            if cursor.fetchone() is None:
                continue
            start = text.index(f"CREATE OR REPLACE FUNCTION public.{name}(")
            quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
            end = text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1
            cursor.execute(text[start:end])
            for alter in re.findall(
                rf"^ALTER FUNCTION public\.{name}\([^)]*\) SECURITY DEFINER;$",
                text,
                re.M,
            ):
                cursor.execute(alter)


# Functions a later closure file replaces in place after a rerun above has
# put an earlier body back, when that file also creates tables and so cannot
# run whole twice: only its replacement statement runs again, unless the body
# already has the phrase. 0096 (#528) replaced the derived guard after 0090,
# 0113 (#1596), 0118 (#1603), 0133 (#1737) and 0138 (#1749) replace it last,
# after 0108's and 0112's reruns; 0138's body keeps 0096's, 0108's, 0112's,
# 0113's, 0118's and 0133's rules, so only the latest replacement runs.
CLOSURE_REPLACED_ONLY = {
    # 0241 (#3256) replaces 0161's campaign and schedule guard, which 0161's
    # rerun (CLOSURE_CREATED) puts back with the overlap rule.
    "stewardship_campaign_projection_v1": (
        ("stewardship_campaigns", "0030_commitment_overlap"),
        "campaign (#3256), so nothing compares their dates.",
    ),
    # 0141 (#1670) replaces both Ministry selections last, reading added
    # Member links; 0140's rerun (CLOSURE_REPLACED) can put 0140's bodies
    # back, and 0141 creates a table, so only its replacements run again.
    **dict.fromkeys(
        ("stewardship_ministry_packet_v1", "stewardship_ministry_report_v3"),
        (
            ("stewardship_responses", "0021_added_member_links"),
            "bool_or(v.cannot_serve) AS cannot_serve",
        ),
    ),
    # 0131 (#1684) replaces the follow-up selection last; 0094's rerun
    # (above) puts back its older body, and 0131 adds columns, so only its
    # replacement statement runs again.
    "stewardship_ministry_followup_v1": (
        ("stewardship_workflows", "0003_ministry_review_pipeline"),
        "AS reviewed_ministry_name",
    ),
    # 0138 (#1749) replaced it on 0133's body (0133 replaced 0118's for
    # Entered incorrectly's two fixes), for the published Conflict; 0146
    # (#1840) replaced it on 0138's body, for Back to review undoing a
    # terminal step; 0153 (#1705) replaces it last, on 0146's body, for
    # the reviewed Family form.
    "stewardship_response_derived_guard_v1": (
        ("stewardship_responses", "0027_reviewed_census_resubmission"),
        "carries_intent := FOUND AND NOT response.reviewed_view",
    ),
    # 0154 (#1705) replaces 0148's Ministry request guard and 0131's
    # Ministry completeness check, which the reruns of 0131's file
    # (CLOSURE_ALTERED) and 0148's (CLOSURE_REPLACED) put back; only its
    # replacements run again. 0180 (#2173) replaces the completeness check
    # last, on 0154's body, so its replacement is the one that runs.
    "stewardship_ministry_request_guard_v1": (
        ("stewardship_workflows", "0008_reviewed_ministry_resubmission"),
        "AND later.reviewed_view",
    ),
    # 0180 (#2173) also replaces 0158's Ministry revision guard, which the
    # reruns above (0131's, 0148's and 0158's files) put back older; it
    # creates nothing, and only its replacements run again.
    **dict.fromkeys(
        (
            "stewardship_ministry_submission_effects_v1",
            "stewardship_ministry_revision_guard_v1",
        ),
        (("stewardship_workflows", "0009_added_undo_to_review"), "(#2173)"),
    ),
    # 0155 (#1705) replaces 0127's pledge item selection, which 0127's
    # rerun puts back.
    "stewardship_pledge_review_states_v1": (
        ("stewardship_reports", "0039_reviewed_pledge_resubmission"),
        "AND NOT (x.reviewed_view AND EXISTS (",
    ),
    # 0138 (#1749) replaces the refresh check guard last, on 0137's body
    # (0133's with #1738's fields); the rerun of 0133's file
    # (CLOSURE_REPLACED, for its refresh check guard) puts 0133's body back over
    # it, and 0138 creates the address key, so only its replacement
    # statement runs again.
    "stewardship_refresh_check_guard_v1": (
        ("stewardship_responses", "0019_published_refresh_conflicts"),
        "change.field='new_member'",
    ),
    # 0109 (#1398) widens 0106's safe context with the export report and
    # format keys, and 0122 (#1620) widens 0109's with the automatic view
    # key; the reruns above bring back 0106's, so 0122's replacement, whose
    # body holds both, runs alone (0109's discard table cannot be made twice).
    # 0174 (#1554) widens 0122's with the organization choice's four keys,
    # and 0203 (#2343) widened 0174's with the verified-address check's two,
    # which 0206 (#2387) takes out again, and 0219 (#2671) widens 0206's
    # with the origin check's timeout names, and 0220 (#2892) widens 0219's
    # with a generic command's page, and 0221 (#2889) widens 0220's with
    # the backup dump's timeout name, and 0222 (#2911) widens 0221's with a
    # shifted read's check, collection and record, and 0225 (#2919) widens
    # 0222's with a cancelled change's author, and 0227 (#2996) widens
    # 0225's directory sorts with the envelope number, deliverable and
    # Responded, and 0229 (#3061) widens 0227's failure words with
    # report_facts, so 0229's replacement, whose body holds every other
    # earlier key, runs alone.
    "stewardship_safe_context_v1": (
        ("stewardship_audit", "0015_report_facts_failure"),
        "'retry_refusal','report_facts'",
    ),
    # 0109 also lets each capture trigger, the export history trigger and
    # the request guard admit the discard; the reruns of the files that made
    # them (0037, 0063, 0064, 0071, 0084) bring back their earlier bodies.
    **{
        name: (("stewardship_reports", "0029_point_in_time_exports"), phrase)
        for name, phrase in (
            *(
                (f"stewardship_{kind}_export_capture_v{version}", "capture_cleared")
                for kind, version in (
                    ("directory", 1),
                    ("financial", 1),
                    ("information", 2),
                    ("ministry", 2),
                    ("family_test_names", 1),
                    ("timeline", 1),
                    ("comparison", 1),
                )
            ),
            ("stewardship_export_immutable_v1", "stewardship_export_discard d"),
            (
                "stewardship_export_request_guard_v1",
                "snapshot.document,directory.document",
            ),
        )
    },
    # 0114 (#1547) drops the sign-in age from guards that closure files
    # (0062, 0078, 0080, 0087, 0088, 0090, 0104, and 0111/0112 once merged)
    # bring back older; its bodies all carry the issue number. It also
    # creates the ended-automation check, so it cannot run whole twice.
    # 0174 (#1554) replaces 0114's body again, admitting a ParishSoft key
    # staged with no organization; its body keeps 0114's rules.
    "stewardship_setup_secret_guard_v1": (
        ("stewardship_accounts", "0035_parishsoft_organization_choice"),
        "(#1554)",
    ),
    # 0177 (#2163) replaces 0174's setup load organization check with the
    # same checks as SECURITY DEFINER (named in its replacement statement,
    # so that statement alone restores the rights); 0174's whole rerun
    # brings back the caller's-rights body, which lacks 0177's comment.
    "stewardship_setup_load_organization_v1": (
        ("stewardship_accounts", "0036_setup_load_definer"),
        "SECURITY DEFINER (#2163)",
    ),
    # 0124 (#1762) rewords four of 0114's guards again, and 0104's setup
    # credential audit (which 0104's rerun above brings back); each body is
    # its latest earlier one with only the words changed, so its replacement
    # runs alone, last, when the body lacks its new words.
    **{
        name: (("stewardship_accounts", "0029_guard_wording"), phrase)
        for name, phrase in (
            (
                "stewardship_backup_request_guard_v1",
                "A backup request requires a live Administrator session",
            ),
            (
                "stewardship_debug_off_switch_guard_v1",
                "The debug-off switch requires a live Administrator session",
            ),
            (
                "stewardship_source_drop_acceptance_guard_v1",
                "Accepting a large ParishSoft change requires a live "
                "Administrator session",
            ),
            (
                "stewardship_publication_confirmation_guard_v1",
                "Publishing to ParishSoft requires a live Administrator session",
            ),
            (
                "stewardship_setup_secret_audit_v1",
                "(the instant never changes in place, #1550)",
            ),
        )
    },
    # 0144 (#1799) replaces 0109's timeline capture and request guard and
    # 0084's request authorization, which the reruns above bring back
    # (these keys' later values win, so 0109's capture and guard entries
    # above become 0144's); its bodies keep 0109's and 0084's rules.
    **{
        name: (("stewardship_reports", "0037_staff_timeline_export"), phrase)
        for name, phrase in (
            ("stewardship_timeline_export_capture_v1", "(#1799)"),
            ("stewardship_export_request_guard_v1", "since #1799"),
            ("stewardship_export_request_authorized_v1", "and Staff (#1799)"),
        )
    },
    # 0159 (#1890) replaces seven functions last, each on its latest body
    # (these keys' later values win over the 0153, 0154, 0138 and 0124
    # entries above), for strict phase order.
    **{
        name: (("stewardship_responses", "0029_strict_phase_order"), phrase)
        for name, phrase in (
            (
                "stewardship_proposal_resolution_guard_v1",
                "OR proposal.execution<>'pending'))",
            ),
            (
                "stewardship_response_derived_guard_v1",
                "OR (NEW.execution='resolved_upstream' AND OLD.execution<>'queued')",
            ),
            (
                "stewardship_publication_confirmation_guard_v1",
                "OR p.execution NOT IN ('published','resolved_upstream')",
            ),
            (
                "stewardship_ministry_request_guard_v1",
                "A refresh does not resolve a Ministry request",
            ),
            (
                "stewardship_refresh_check_guard_v1",
                "AND NOT coalesce((SELECT e.entered",
            ),
            (
                "stewardship_pledge_stages_v1",
                "CASE WHEN k.outcome='confirmed' AND i.stage='entered_by_hand'",
            ),
            (
                "stewardship_pledge_refresh_check_guard_v1",
                "IF item.review_id IS NULL AND EXISTS (SELECT 1",
            ),
        )
    },
    # 0160 (#1895) replaces two functions last, each on its latest body
    # (the derived guard's later value wins over the 0159 entry above),
    # so an unchanged resubmission keeps a change ParishSoft already holds.
    **{
        name: (("stewardship_responses", "0030_resubmission_phase_order"), phrase)
        for name, phrase in (
            (
                "stewardship_response_derived_guard_v1",
                "OR OLD.id=(SELECT newest.id FROM (",
            ),
            (
                "stewardship_submission_effects_v1",
                "IF NOT NEW.reviewed_view AND prior.entity_kind IN",
            ),
        )
    },
    # 0163 (#1909) replaces the derived guard last, on 0160's body (its
    # value wins over the 0160 entry above), so a response not drawn as the
    # reviewed form finds a change a reviewed form showed.
    **{
        "stewardship_response_derived_guard_v1": (
            ("stewardship_responses", "0031_edit_replacement"),
            "AND shown->>'stream'='census' AND shown->>'item'=candidate.id::text",
        )
    },
    # 0170 (#2008) replaces the submission effects check last, on 0160's
    # body, and the derived guard last, on 0163's (each value wins over the
    # entries above), so a reviewed form's change the parish added, left as
    # shown, makes no change, and edited back to ParishSoft's value makes
    # one.
    **{
        "stewardship_submission_effects_v1": (
            ("stewardship_responses", "0032_parish_added_shown"),
            "AND shown->>'stream'='census' AND shown->>'shown'='parish'",
        ),
        "stewardship_response_derived_guard_v1": (
            ("stewardship_responses", "0032_parish_added_shown"),
            "AND addition.family_id=response.family_id",
        ),
    },
    # 0175 (#1393) replaces the Financial and both Additional information
    # selections last, on 0110's, 0094's and 0100's bodies, so a rule-loaded
    # Family's badge follows the rule; those files' reruns put the older
    # bodies back, so only its replacement statements run again.
    **dict.fromkeys(
        (
            "stewardship_financial_report_v1",
            "stewardship_information_report_v1",
            "stewardship_information_report_v2",
        ),
        (
            ("stewardship_campaigns", "0019_campaign_families"),
            "WHEN p.canonical::jsonb ? 'campaign_families'",
        ),
    ),
    # 0179 (#2166) replaces fourteen definer functions last, each its latest
    # body with the jsonb and containment operators qualified (so 0177's
    # entry above is overridden by the setup load check's). Every 0179 body,
    # and no earlier one, names pg_catalog's operators.
    **dict.fromkeys(
        re.findall(
            r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(",
            (MIGRATIONS / "migrations/0179_definer_operators.sql").read_text(
                encoding="utf-8"
            ),
            re.M,
        ),
        (("stewardship_accounts", "0037_definer_operators"), "OPERATOR(pg_catalog."),
    ),
    # 0182 (#2196) replaces the Financial selection on 0175's body: this
    # key's value replaces the 0175 entry above (in that entry's place), so
    # the restore installs 0182's body and the report reads the values in
    # force.
    "stewardship_financial_report_v1": (
        ("stewardship_reports", "0050_financial_in_force"),
        "CROSS JOIN LATERAL stewardship_pledge_review_states_v1(x.id,NULL) k",
    ),
    # 0185 (#2202) replaces, with the pledge review watermark and the
    # generation's Edits, functions that 0095's, 0156's and 0161's files
    # (run again above) bring back older; only its replacements run again.
    **{
        name: (("stewardship_reports", "0052_series_in_force"), phrase)
        for name, phrase in (
            ("stewardship_fact_disposable", "newer.review_watermark"),
            ("stewardship_fact_runtime_binding_v1", "requested_review_watermark"),
            ("stewardship_report_email_preparation_guard_v1", "review_watermark"),
            ("stewardship_report_email_snapshot_guard_v1", "review_watermark"),
            ("stewardship_campaign_comparison_v1", "selected.pledge_edits"),
        )
    },
    # 0189 (#2293) replaces the refresh check guard last, on 0159's body
    # (this key's value replaces the 0159 entry above), so a Ministry check
    # reads the roster as of the Ministry roster date, after the reruns
    # that bring back older bodies.
    **{
        "stewardship_refresh_check_guard_v1": (
            ("stewardship_responses", "0033_commitment_roster_date"),
            "roster := stewardship_response_ministry_held_v1(NEW.snapshot_id,family,",
        )
    },
    # 0190 (#2295) and 0191 (#2300) create nothing: each replaces the
    # delivery resolution guard in place, which 0173's whole rerun
    # (CLOSURE_CREATED) brings back without the notices or the Ministry
    # leader emails, so only the latest replacement, 0191's (with its
    # SECURITY DEFINER alter), runs again: its body carries 0190's too.
    "stewardship_delivery_resolution_guard_v1": (
        ("stewardship_jobs", "0040_settle_leader_emails"),
        "A Ministry leader email (#2300)",
    ),
    # 0192 (#2298) replaces 0185's preparation guard: this key's value
    # replaces 0185's entry above (in its place), so the restore installs
    # 0192's body, held at the report end.
    "stewardship_report_email_preparation_guard_v1": (
        ("stewardship_reports", "0053_late_report_totals"),
        "s.campaign_sequence<=NEW.submission_watermark",
    ),
    # 0193 (#235) creates nothing: it replaces 0176's backup destination
    # definer and the operational log writer in place, which 0176's whole
    # rerun (CLOSURE_CREATED) and 0106's (CLOSURE_REPLACED_LAST) bring back
    # without the uploader's login, so only its replacements run again (the
    # definer's with its SECURITY DEFINER alter).
    "stewardship_backup_destination_v1": (
        ("stewardship_jobs", "0041_backup_uploader_preparation"),
        "pk_stewardship_backup_uploader",
    ),
    # 0213 (#2548) replaces the writer last, on 0193's body, adding the
    # backup worker's backup_key_unusable entry; this key's value takes the
    # place of 0193's entry, so the restore installs 0213's body.
    "stewardship_operational_log_writer_v1": (
        ("stewardship_audit", "0009_backup_key_openssl"),
        "('failure','backup_key_unusable','CRITICAL')",
    ),
    # 0194 (#2320) replaces both directory selections, on 0094's bodies, so
    # they build the shown Family name with the shared function; 0094's
    # rerun (CLOSURE_REPLACED) puts the inline name back, so only 0194's
    # replacements run again: v1's, its last, here. 0227 (#2996) replaces
    # v2 last, on 0194's body, adding the envelope number, deliverable and
    # Responded sorts, so v2's entry restores 0227's body instead. 0194
    # also replaces the Financial and both Additional information
    # selections last, on 0182's and 0175's bodies (these keys' values
    # replace those entries above, in their place), so they name a Family
    # with a blank lastName by its heads and search the Family surname. The
    # name functions it also replaces come from 0045, which no closure
    # reruns.
    "stewardship_directory_report_v1": (
        ("stewardship_reports", "0054_mixed_surname_names"),
        "stewardship_family_heads_name_v2(family_name,surname_recorded,n.parts)",
    ),
    "stewardship_directory_report_v2": (
        ("stewardship_reports", "0061_directory_column_sorts"),
        "'responded','responded_desc'",
    ),
    **dict.fromkeys(
        (
            "stewardship_financial_report_v1",
            "stewardship_information_report_v1",
            "stewardship_information_report_v2",
        ),
        (
            ("stewardship_reports", "0054_mixed_surname_names"),
            "stewardship_family_heads_name_v2(r.surname,r.surname_recorded,n.parts)",
        ),
    ),
    # 0196 (#2331) replaces 0185's snapshot guard and runtime binding (these
    # keys' values replace 0185's entries above, in their places) and
    # 0161's source pin guard, so the restore installs 0196's bodies: a
    # report email counts today's campaign Families.
    **{
        name: (("stewardship_reports", "0055_report_email_population"), phrase)
        for name, phrase in (
            ("stewardship_report_email_snapshot_guard_v1", "requests_v2("),
            (
                "stewardship_fact_runtime_binding_v1",
                "NEW.population_scope NOT IN ('current','historical')",
            ),
            (
                "stewardship_source_pin_guard",
                "WHERE t.task_type='report_email_prepare' AND p.phase='capture'",
            ),
        )
    },
    # 0197 (#2335) replaces the same three selections last, on 0194's
    # bodies (these keys' values replace 0194's entries, in their place), so
    # each Family's status reads its portal_eligible under every rule.
    **dict.fromkeys(
        (
            "stewardship_financial_report_v1",
            "stewardship_information_report_v1",
            "stewardship_information_report_v2",
        ),
        (
            ("stewardship_reports", "0056_financial_eligibility"),
            "THEN (p.canonical::jsonb->'portal_eligible')::boolean END AS active,",
        ),
    ),
    # 0198 (#2331) replaces the three Ministry selections last, on 0131's
    # and 0141's bodies, so an edited request belongs to its Ministry in
    # force alone: these keys' values replace the 0141 and 0131 entries
    # above (in their places), so the restore installs 0198's bodies.
    **dict.fromkeys(
        (
            "stewardship_ministry_followup_v1",
            "stewardship_ministry_packet_v1",
            "stewardship_ministry_report_v3",
        ),
        (
            ("stewardship_reports", "0057_ministry_edit_once"),
            "(VALUES (coalesce(r.reviewed_ministry_duid,r.ministry_duid))) d(duid)",
        ),
    ),
    # 0212 (#205) replaces the token activation guard last, on 0161's body,
    # which 0161's whole rerun puts back; only its replacement runs again.
    "stewardship_token_activation_v1": (
        ("stewardship_campaigns", "0023_draft_links"),
        "own links select a token generation",
    ),
    # 0217 (#2399) replaces 0109's Ministry export capture last, without the
    # removed packet: this key's value replaces 0109's entry above (in its
    # place), so the restore installs 0217's body.
    "stewardship_ministry_export_capture_v2": (
        ("stewardship_reports", "0058_drop_packet_capture"),
        "(#2399)",
    ),
    # 0230 (#3064) replaces 0196's runtime binding last, letting report_facts
    # adopt an exact owner's generation once none of its runs holds a live
    # lease: this key's value replaces 0196's entry above (in its place), so
    # the restore installs 0230's body, which keeps 0185's and 0196's rules.
    "stewardship_fact_runtime_binding_v1": (
        ("stewardship_reports", "0062_report_facts_takeover"),
        "active.lease_expires_at>clock_timestamp()",
    ),
}


def _replaced(text, name):
    """One ``CREATE OR REPLACE FUNCTION`` statement of a frozen file, whole.

    Its body ends at the dollar quote that opened it, plain ``$$`` or a
    tagged one such as the safe context's ``$_$``.
    """
    start = text.index(f"CREATE OR REPLACE FUNCTION public.{name}(")
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    return text[start : text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1]


def before_timeline_exports():
    """The statements that put the export request back as it was before 0063.

    Unlike the other closure files, #463's 0063 alters an existing table:
    it adds ``timeline_snapshot_id`` and a ``family_timeline`` arm to
    ``export_report_known``, and re-creates two guards and the request
    authorization with a timeline branch. Once its snapshot table is
    dropped (which drops the column's key), these restore 0049's check,
    drop the column and restore 0037's guards and the authorization
    without the branch, so the base matches production's and 0063's
    frozen file (or the full migration) installs again on it.
    """
    files = MIGRATIONS / "migrations"
    known = (files / "0049_family_test_names_formats.sql").read_text(encoding="utf-8")
    guards = (files / "0037_family_test_names.sql").read_text(encoding="utf-8")
    timeline = (files / "0063_timeline_exports.sql").read_text(encoding="utf-8")
    branch = (
        "        WHEN request.report='family_timeline' THEN\n"
        "            -- One Family's full timeline is the page's Administrator view\n"
        "            -- (migration 0063), for the requester as for anyone else.\n"
        "            stewardship_export_authorized_v1(user_uuid,true)\n"
    )
    authorized = _replaced(timeline, "stewardship_export_request_authorized_v1")
    assert authorized.count(branch) == 1
    return [
        *(
            line
            for line in known.splitlines()
            if line.startswith("ALTER TABLE public.stewardship_export_request")
        ),
        "ALTER TABLE public.stewardship_export_request "
        "DROP COLUMN timeline_snapshot_id",
        _replaced(guards, "stewardship_export_request_guard_v1"),
        _replaced(guards, "stewardship_export_publication_guard_v1"),
        authorized.replace(branch, ""),
    ]


def before_comparison_exports():
    """The statements that put the export request's check back as 0063 left it.

    #1018's 0071, like 0063, alters the export request: it adds
    ``comparison_snapshot_id`` and a ``campaign_comparison`` arm to
    ``export_report_known`` and re-creates the two guards with a comparison
    branch (the request authorization is unchanged). Once its snapshot
    table is dropped (which drops the column's key), these restore 0063's
    check and drop the column. The guards are left to
    ``before_timeline_exports``, which runs next and puts 0037's back: 0063's
    could not be compiled here, as the timeline table is already dropped.
    0071's frozen file (or the full migration) then installs again.
    """
    timeline = (MIGRATIONS / "migrations/0063_timeline_exports.sql").read_text(
        encoding="utf-8"
    )
    return [
        *(
            line
            for line in timeline.splitlines()
            if line.startswith("ALTER TABLE public.stewardship_export_request")
        ),
        "ALTER TABLE public.stewardship_export_request "
        "DROP COLUMN comparison_snapshot_id",
    ]


def before_bounce_report():
    """The statements that put the refusal table and its guard before 0081.

    #806's 0081 adds ``kind`` and ``evidence_note`` to
    ``stewardship_recipient_refusal`` (with the check over them, which goes
    with them) and replaces its guard with 0079's body plus the reported
    bounce branch. These drop the columns and put 0079's body back, as on
    production's base; its definer is dropped with the other
    ``CLOSURE_CREATED`` objects, and 0081's frozen file (or the full
    migration) installs all of it again.
    """
    text = (MIGRATIONS / "migrations/0079_retry_refusal.sql").read_text(
        encoding="utf-8"
    )
    return [
        *(
            "ALTER TABLE public.stewardship_recipient_refusal DROP COLUMN " + column
            for column in ("kind", "evidence_note")
        ),
        _replaced(text, "stewardship_recipient_refusal_guard_v1"),
    ]


def before_digest_comparison():
    """The statements that put the digest ready row back as 0071 left it.

    #1018's 0072 adds three comparison columns to
    ``stewardship_daily_digest_ready`` (with a check over them, which goes
    with them) and replaces ``stewardship_safe_context_v1`` with 0065's body
    plus the chart timeout words. These drop the columns and put 0065's body
    back. The two comparison functions it also replaces are dropped with the
    other ``CLOSURE_CREATED`` objects and made again from 0067's file, which
    0072's file (``CLOSURE_ALTERED``) then replaces again.
    """
    text = (MIGRATIONS / "migrations/0065_staff_entered.sql").read_text(
        encoding="utf-8"
    )
    start = text.index("CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1(")
    return [
        *(
            "ALTER TABLE public.stewardship_daily_digest_ready DROP COLUMN " + column
            for column in (
                "comparison",
                "comparison_families_chart",
                "comparison_pledges_chart",
            )
        ),
        text[start : text.index("$_$;", start) + len("$_$;")],
    ]


def before_digest_funnel_charts():
    """The statements that put the digest ready row back as 0075 left it.

    #477's 0083 adds the funnel and activity chart columns (with the check
    over them, which goes with them), and replaces 0072's comparison chart
    check and ``stewardship_safe_context_v1``. Those two need no undo here:
    ``before_digest_comparison``, which runs next, drops the comparison
    columns (and so any check over them) and puts 0065's body back.
    """
    return [
        "ALTER TABLE public.stewardship_daily_digest_ready DROP COLUMN " + column
        for column in ("funnel_chart", "activity_chart")
    ]


def before_report_local_days():
    """The statements that put the report captures back before 0064.

    #558's 0064 re-points the information and Ministry export snapshots'
    capture triggers at its v2 capture functions. Dropping those functions
    (``CLOSURE_CREATED``) drops the triggers with them, so both are created
    again on their v1 captures, as on production's base; 0064's frozen file
    (or the full migration) re-points them when it installs again. The
    Ministry v1 capture, which 0218 (#2584) dropped, is made again first
    from 0045's body: the trigger needs it, and so does 0064's closing
    check, which compares its v2 with it. The swap's cleanup drops it again
    once 0064's file has run.
    """
    text = (MIGRATIONS / "migrations/0064_report_local_days.sql").read_text(
        encoding="utf-8"
    )
    statements = [
        text[start : text.index(";", start) + 1]
        for start in (
            text.index(f"CREATE OR REPLACE TRIGGER {name}_export_capture ")
            for name in ("information", "ministry")
        )
    ]
    assert all(s.count("_export_capture_v2()") == 1 for s in statements)
    return [
        _replaced(
            (MIGRATIONS / "migrations/0045_report_duid_sorts.sql").read_text(
                encoding="utf-8"
            ),
            "stewardship_ministry_export_capture_v1",
        ),
        *(
            s.replace("_export_capture_v2()", "_export_capture_v1()")
            for s in statements
        ),
    ]


def before_staff_entered():
    """The statements that put submissions and the context check before 0065.

    #529's 0065 adds ``stewardship_submission.entered_by_id`` and replaces
    ``stewardship_safe_context_v1`` with 0059's body plus two sort tokens.
    These drop the column and put 0059's body back, as on production's
    base, so 0065's frozen file (or the full migration) installs again.
    """
    text = (MIGRATIONS / "migrations/0059_campaign_archives.sql").read_text(
        encoding="utf-8"
    )
    start = text.index("CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1(")
    return [
        "ALTER TABLE public.stewardship_submission DROP COLUMN entered_by_id",
        text[start : text.index("$_$;", start) + len("$_$;")],
    ]


def before_reviewed_form_shown_items():
    """The statements that put baselines and submissions back as before 0143.

    #1705's 0143 adds only ``reviewed_view`` and ``shown_items`` to both
    tables, with a check on each that goes with the columns, so dropping
    them is the production base; 0143's frozen file (or the full migration)
    adds them again.
    """
    return [
        f"ALTER TABLE public.{table} DROP COLUMN {column}"
        for table in ("stewardship_family_form_baseline", "stewardship_submission")
        for column in ("shown_items", "reviewed_view")
    ]


def before_card_answers():
    """The statement that puts submissions back as before 0247 (#3319).

    Its check goes with the column; the frozen file (or the full migration)
    adds both again.
    """
    return ["ALTER TABLE public.stewardship_submission DROP COLUMN card_answers"]


def before_configuration_palette():
    """The statement that puts configurations back as before 0269 (#3012),
    which adds only this check; its frozen file (or the full migration) adds
    it again."""
    return [
        "ALTER TABLE public.stewardship_configuration_version "
        "DROP CONSTRAINT configuration_palette"
    ]


def before_branding_bundle_mode():
    """The statement that puts branding bundles back as they were before 0082.

    #1062's 0082 adds only ``stewardship_branding_bundle.mode`` (and its
    check, which goes with the column), so dropping it is the production
    base; 0082's frozen file (or the full migration) adds it again.
    """
    return ["ALTER TABLE public.stewardship_branding_bundle DROP COLUMN mode"]


def before_leader_changes():
    """The statements that put the leader definition back as it was before 0070.

    #1034's 0070 turns ``stewardship_ministry_leaders_v1`` into a wrapper
    over its new ``stewardship_ministry_leaders_at_v1``. Dropping that
    (``CLOSURE_CREATED``) leaves the wrapper calling nothing, so this puts
    0042's body back, as on production's base; 0070's frozen file (or the
    full migration) records the leaders with it and replaces it again.
    """
    text = (MIGRATIONS / "migrations/0042_ministry_leaders_from_roles.sql").read_text(
        encoding="utf-8"
    )
    start = text.index("CREATE FUNCTION public.stewardship_ministry_leaders_v1()")
    body = text[start : text.index("END $$;", start) + len("END $$;")]
    return [body.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)]


def before_submission_upcoming_pledge():
    """The statements that put responses back as they were before 0136.

    #1753's 0136 adds ``stewardship_submission.upcoming_pledge`` with its
    INSERT guard and replaces 0135's stage selection, which ``swap_pending``
    already dropped (``CLOSURE_CREATED``); dropping the guard function drops
    its trigger. 0136's frozen file (or the full migration) installs all of
    it again.
    """
    return [
        "DROP FUNCTION public.stewardship_submission_pledge_guard_v1() CASCADE",
        "ALTER TABLE public.stewardship_submission DROP COLUMN upcoming_pledge",
    ]


PRE_SERIES_IN_FORCE = Path(__file__).with_name("pre_series_in_force_functions.sql")


def before_series_in_force():
    """The statements that put the fact identity back as it was before 0185.

    #2202's 0185 adds the pledge review watermark and Edits columns (its
    unique exact-input key and report email check go with them), and
    replaces base functions that read them; their earlier bodies come from
    ``PRE_SERIES_IN_FORCE``. Its routines are in ``CLOSURE_CREATED``, so
    ``swap_pending`` already dropped them (and the recording trigger); the
    functions of 0095's, 0156's and 0161's files are dropped or put back
    older there too. 0185's frozen file (or the full migration) installs
    all of it again.
    """
    return [
        *(
            # 0156's report email table is a closure table, dropped already.
            f"ALTER TABLE IF EXISTS public.{table} DROP COLUMN IF EXISTS {column}"
            for table, column in SERIES_IN_FORCE_COLUMNS
        ),
        "ALTER TABLE public.stewardship_daily_fact_set ADD CONSTRAINT "
        "daily_fact_exact_inputs UNIQUE (campaign_id, population_scope, "
        "source_generation, submission_watermark, timezone_configuration_id, "
        "through_date)",
        PRE_SERIES_IN_FORCE.read_text(encoding="utf-8"),
    ]


# 0161 (#1786) replaces, in place, functions and views of the
# base and of earlier closure files so that they read 0156's report email
# tables and functions, which ``swap_pending`` drops; 0156's table drops take
# many of those views with them. While the swap is pending each gets the
# definition it had before 0156, from the frozen copy ``PRE_CONVERSION``
# (``before_report_conversion``), as a database at the users upgrade's base
# has them, and every view a drop took is made again. Afterwards 0161's file
# runs whole again after 0156's (its two new functions are in
# ``CLOSURE_CREATED``), and any view still missing is made again from its
# current definition (``restore_views``).
REPORT_CONVERSION = MIGRATIONS / "migrations/0161_report_conversion.sql"
REPORT_PIPELINE = MIGRATIONS / "migrations/0156_report_pipeline.sql"
PRE_CONVERSION = Path(__file__).with_name("pre_report_conversion_definitions.sql")
# 0171 (#1834) drops the digest write functions and triggers, which the
# base's gate bodies (put back by ``before_report_conversion``) still call.
# While the swap is pending they are made again from their frozen baseline
# copy (``before_retire_digests``); 0171's file runs again afterwards
# (``CLOSURE_RERUN``).
PRE_RETIREMENT = Path(__file__).with_name("pre_retire_digests_definitions.sql")
# 0271 (#3902) drops the latest-data export's tables and functions, which the
# base has (``before_exact_exports``).
PRE_EXACT_EXPORTS = Path(__file__).with_name("pre_drop_exact_exports_definitions.sql")
# 0215 (#205) drops the three rehearsal credential tables and the trigger
# functions only they used, and replaces thirteen functions and two checks
# in place. While the swap is pending the base has them all as they were
# (``before_testing_credentials``); 0073's file names one of the tables, so it
# must exist when that file runs. Afterwards 0215's file runs whole again, or,
# when the test's full migration ran it, its replacements alone: the reruns
# above put some of those functions' older bodies back.
PRE_TESTING_CREDENTIALS = Path(__file__).with_name(
    "pre_testing_credentials_definitions.sql"
)


def schema_sources():
    """Each SQL text a fresh install applies, in order.

    The baseline's schema files (migration 0001) come first, then every
    frozen migration file in prefix order.
    """
    import importlib

    initial = importlib.import_module(
        "parishkit.stewardship.accounts.migrations.0001_initial_schema"
    )
    files = sorted((MIGRATIONS / "migrations").glob("*.sql"))
    return [("0001", initial.schema_sql())] + [
        (path.name, path.read_text(encoding="utf-8")) for path in files
    ]


def _statement(text, start, *, view):
    """The whole CREATE statement that begins at ``start``.

    A function ends at the first ``;`` after its dollar-quoted body (which
    a trailing LANGUAGE clause may follow); a view, which has no body
    quote, at the first ``;`` that ends a line.
    """
    if view:
        return text[start : re.compile(r";[ \t]*$", re.M).search(text, start).end()]
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    close = text.index(quote[1], quote.end()) + len(quote[1])
    return text[start : text.index(";", close) + 1]


def latest_definitions(names, sources):
    """Each named function or view's latest definition among ``sources``.

    ``names`` maps a name to ``FUNCTION`` or ``VIEW``; one no source
    defines (0156's own, which ``swap_pending`` drops and the file makes
    again) is left out. The result keeps the order in which the
    definitions appear, so a view comes after the views it reads. A
    baseline file may leave out the ``public.`` qualifier.
    """
    found = {}
    for name, kind in names.items():
        pattern = re.compile(
            rf"^CREATE (?:OR REPLACE )?{kind} (?:public\.)?{name}\b", re.M
        )
        hits = [
            (index, match.start(), text)
            for index, (label, text) in enumerate(sources)
            for match in pattern.finditer(text)
        ]
        if not hits:
            continue
        index, start, text = hits[-1]
        found[name] = (
            (index, start),
            kind,
            _statement(text, start, view=kind == "VIEW").replace(
                f"CREATE {kind}", f"CREATE OR REPLACE {kind}", 1
            ),
        )
    return {
        name: (kind, statement)
        for name, (_, kind, statement) in sorted(
            found.items(), key=lambda item: item[1][0]
        )
    }


def public_views(cursor):
    """The names of the views in the public schema."""
    cursor.execute("SELECT viewname FROM pg_views WHERE schemaname='public'")
    return {name for (name,) in cursor.fetchall()}


def create_views(cursor, definitions):
    """Create each view, retrying those whose inputs a later one makes.

    Each attempt runs in a savepoint; a pass that makes no view fails the
    test with the first refusal, rather than looping.
    """
    pending = dict(definitions)
    while pending:
        made, refusal = [], None
        for name, statement in pending.items():
            try:
                with transaction.atomic():
                    cursor.execute(statement)
                made.append(name)
            except DatabaseError as error:
                refusal = refusal or error
        if not made:
            raise refusal
        for name in made:
            del pending[name]


def before_report_conversion(cursor, views_before):
    """Put back what 0161 replaced as it was before 0156; remake lost views.

    Functions keep their grants (CREATE OR REPLACE) and their SECURITY
    DEFINER, which 0161's file repeats for the three the baseline alters.
    """
    text = REPORT_CONVERSION.read_text(encoding="utf-8")
    names = {
        name: kind
        for kind, name in re.findall(
            r"^CREATE OR REPLACE (FUNCTION|VIEW) public\.(\w+)\b", text, re.M
        )
    }
    definitions = latest_definitions(
        names, [("frozen", PRE_CONVERSION.read_text(encoding="utf-8"))]
    )
    cursor.execute(
        "SELECT proname FROM pg_proc WHERE pronamespace='public'::regnamespace "
        "AND prosecdef AND proname=ANY(%s)",
        [list(definitions)],
    )
    definers = {name for (name,) in cursor.fetchall()}
    views = {
        name: statement
        for name, (kind, statement) in definitions.items()
        if kind == "VIEW"
    }
    for name in views:
        cursor.execute(f"DROP VIEW IF EXISTS public.{name} CASCADE")
    create_views(cursor, views)
    # As a fresh install does: a body is checked when it runs, so a SQL
    # function may name what a later statement makes.
    cursor.execute("SET LOCAL check_function_bodies = false")
    for name, (kind, statement) in definitions.items():
        if kind == "FUNCTION":
            cursor.execute(statement)
            if name in definers:
                cursor.execute(f"ALTER FUNCTION public.{name} SECURITY DEFINER")
    cursor.execute("SET LOCAL check_function_bodies = true")
    # The views 0156 and 0161 create stay absent, as on the base.
    created = {
        name
        for path in (REPORT_CONVERSION, REPORT_PIPELINE)
        for name in re.findall(
            r"^CREATE VIEW public\.(\w+)\b", path.read_text(encoding="utf-8"), re.M
        )
    }
    restore_views(cursor, views_before - created, sources=schema_sources())


def before_retire_digests(cursor):
    """Make again the digest write functions and triggers 0171 drops.

    The copy is the baseline's own, run as a fresh install runs it: bodies
    are checked when they run, since the copy's functions call each other.
    """
    cursor.execute("SET LOCAL check_function_bodies = false")
    cursor.execute(PRE_RETIREMENT.read_text(encoding="utf-8"))
    cursor.execute("SET LOCAL check_function_bodies = true")


def before_testing_credentials(cursor):
    """Make again what 0215 drops, and put back each body and check it replaces."""
    cursor.execute("SET LOCAL check_function_bodies = false")
    cursor.execute(PRE_TESTING_CREDENTIALS.read_text(encoding="utf-8"))
    cursor.execute("SET LOCAL check_function_bodies = true")


def restore_testing_credentials(cursor, text):
    """Install 0215 (``text``) again: whole, or only its replaced functions."""
    cursor.execute("SELECT to_regclass('public.stewardship_rehearsal_credential')")
    if cursor.fetchone()[0] is not None:
        cursor.execute(text)
        return
    cursor.execute("SET LOCAL check_function_bodies = false")
    for name in re.findall(r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(", text, re.M):
        cursor.execute(_replaced(text, name))
    for alter in re.findall(r"^ALTER FUNCTION .* SECURITY DEFINER;$", text, re.M):
        cursor.execute(alter)


def before_exact_exports(cursor):
    """Make again the latest-data export's tables and functions, which 0271
    drops; the steps for 0185 then put its three functions back older."""
    cursor.execute("SET LOCAL check_function_bodies = false")
    cursor.execute(PRE_EXACT_EXPORTS.read_text(encoding="utf-8"))
    cursor.execute("SET LOCAL check_function_bodies = true")


def restore_exact_exports(cursor, text):
    """Install 0271 (``text``) again: whole, or, when the test's full
    migration dropped the tables, only its replaced functions."""
    cursor.execute("SELECT to_regclass('public.stewardship_exact_export_request')")
    if cursor.fetchone()[0] is not None:
        cursor.execute(text)
        return
    for name in re.findall(r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(", text, re.M):
        cursor.execute(_replaced(text, name))


def restore_views(cursor, views_before, *, sources):
    """Make again each view of ``views_before`` now missing, from ``sources``."""
    missing = views_before - public_views(cursor)
    definitions = latest_definitions(dict.fromkeys(missing, "VIEW"), sources)
    create_views(
        cursor, {name: statement for name, (_, statement) in definitions.items()}
    )


def before_ministry_review_pipeline():
    """The statements that put Ministry requests back as they were before 0131.

    #1684's 0131 adds the Edit's Ministry, the parish-added mark and the
    request an addition replaces to ``stewardship_ministry_request``, and
    the Edit's Ministry and the decision note to its revisions; dropping
    the columns drops their checks and foreign key with them. The guards and
    selection it replaced keep their 0131 bodies, which nothing on the
    users upgrade's base calls; 0131's file (or the full migration) adds
    the columns again.
    """
    return [
        'ALTER TABLE "stewardship_ministry_request" '
        'DROP COLUMN "reviewed_ministry_duid", DROP COLUMN "parish_added", '
        'DROP COLUMN "added_in_place_of_id"',
        'ALTER TABLE "stewardship_ministry_revision" '
        'DROP COLUMN "reviewed_ministry_duid", DROP COLUMN "decision_note"',
    ]


def before_information_limitation_review():
    """The statement that puts the information revisions back as before 0126.

    #1685's 0126 adds only ``stewardship_information_revision``'s review
    decision (and its check, which goes with the column) to a table the base
    has; its new table and functions are ``CLOSURE_TABLES`` and
    ``CLOSURE_CREATED``. The revision guard it replaced keeps its 0126 body,
    which nothing on the users upgrade's base calls; 0126's file (or the full
    migration) adds the column again.
    """
    return [
        'ALTER TABLE "stewardship_information_revision" DROP COLUMN "review_decision"'
    ]


def before_setup_source_check():
    """The statements that put the setup readiness record back before 0183.

    #2201's 0183 adds ``source_check_id`` (its foreign key goes with the
    check table, its check and index with the column) and lets
    ``source_result_id`` be null, as no readiness record made since binds a
    staged load. These drop the column and restore the NOT NULL, as on
    production's base, so 0183's frozen file (or the full migration) installs
    again; the functions it replaced keep their 0183 bodies, which its file
    replaces again.
    """
    return [
        "ALTER TABLE public.stewardship_setup_readiness_binding "
        "DROP COLUMN source_check_id",
        "ALTER TABLE public.stewardship_setup_readiness_binding "
        "ALTER COLUMN source_result_id SET NOT NULL",
    ]


def before_ministry_submit_rule(cursor):
    """Put the Ministry functions and check back as before 0250 (#3307), unless
    they are already."""
    for function in (*STANDS_READS, *SET_ASIDE_READS):
        cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
    cursor.execute(
        "SELECT 1 FROM pg_trigger "
        "WHERE tgname='stewardship_ministry_submission_effects'"
    )
    if cursor.fetchone() is None:
        put_back_0250(cursor)
        cursor.execute("SET LOCAL check_function_bodies = true")


@contextmanager
def swap_pending():
    """Put the database in the state `migrate --users-upgrade-base` leaves.

    The ``django_migrations`` rows of the swap and of every migration that
    depends on it are removed and the five functions
    it replaces get their real earlier bodies back (``old_definitions``),
    so sign-in, export authorization and recovery run on the SQL a
    production database has between the base migration and the full one.
    Afterwards the swap's own statements (everything before its closing
    check) and its row are put back: a transactional test's flush touches
    neither function bodies nor that table, so later tests would otherwise
    see this state. Each ``CLOSURE_CREATED`` object and ``CLOSURE_TABLES``
    table is dropped meanwhile, the export request is put back as it was
    before 0071 (``before_comparison_exports``) and then before 0063
    (``before_timeline_exports``), the report export capture
    triggers as they were before 0064 (``before_report_local_days``) and
    submissions and the context check as they were before 0065
    (``before_staff_entered``, each ``CLOSURE_ALTERED`` column) and the
    leader definition as it was before 0070 (``before_leader_changes``), the
    digest ready row as it was before 0072 (``before_digest_comparison``),
    and the refusal table and its guard as they were before 0081
    (``before_bounce_report``), and branding bundles as they were before 0082
    (``before_branding_bundle_mode``), and the digest ready row's funnel
    charts as they were before 0083 (``before_digest_funnel_charts``), and
    form baselines and submissions as they were before 0143
    (``before_reviewed_form_shown_items``) and before 0247
    (``before_card_answers``), and configurations as they were before 0269
    (``before_configuration_palette``), and the functions and views 0161
    replaced as they were before 0156 (``before_report_conversion``), and
    the digest write functions and triggers 0171 drops
    (``before_retire_digests``), and the retired rehearsal credential tables
    and every definition 0215 replaces as they were before it
    (``before_testing_credentials``), and the latest-data export's tables and
    functions 0271 drops (``before_exact_exports``), and the live-only report
    functions 0276 drops (``put_back_0276``).
    """
    from django.db.migrations.loader import MigrationLoader

    # The swap and every later migration that depends on it are pending
    # then (a later one, such as 0053's Name lookup, keeps its objects:
    # nothing here reads them).
    loader = MigrationLoader(connection)
    closure = sorted(runtime_database.users_swap_closure(loader.graph))
    assert set(CLOSURE_CREATED.values()) <= set(closure)
    assert set(CLOSURE_TABLE_FILES) <= set(CLOSURE_TABLES)
    assert set(CLOSURE_TABLE_FILES.values()) <= set(closure)
    assert set(CLOSURE_ALTERED.values()) <= set(closure)
    assert {key for key, _ in CLOSURE_REPLACED.values()} <= set(closure)
    assert {key for key, _ in CLOSURE_REPLACED_AGAIN.values()} <= set(closure)
    assert {key for key, _ in CLOSURE_REPLACED_LAST.values()} <= set(closure)
    assert {key for key, _ in CLOSURE_CONSTRAINTS.values()} <= set(closure)
    assert {key for key, _ in CLOSURE_REPLACED_VIEWS.values()} <= set(closure)
    assert set(CLOSURE_RERUN) | set(CLOSURE_RERUN.values()) <= set(closure)
    assert set(CLOSURE_OLD_BODIES) <= set(closure)
    assert {key for key, _ in CLOSURE_REPLACED_ONLY.values()} <= set(closure)
    removed = []
    with transaction.atomic(), connection.cursor() as cursor:
        views_before = public_views(cursor)
        # Latest first: the steps below then undo the files before 0215.
        put_back_0276(cursor)
        cursor.execute("SET LOCAL check_function_bodies = true")
        before_exact_exports(cursor)
        before_ministry_submit_rule(cursor)
        before_testing_credentials(cursor)
        for app, name in closure:
            cursor.execute(
                "DELETE FROM django_migrations WHERE app=%s AND name=%s "
                "RETURNING applied",
                [app, name],
            )
            removed.extend((app, name, applied) for (applied,) in cursor.fetchall())
        assert USERS_SWAP in {(app, name) for app, name, _ in removed}
        for definition in old_definitions().values():
            cursor.execute(definition)
        for table in CLOSURE_TABLES:
            # A view a dropped table's CASCADE took with it is gone already.
            if table in CLOSURE_VIEWS:
                cursor.execute(f"DROP VIEW IF EXISTS public.{table} CASCADE")
            else:
                cursor.execute(f"DROP TABLE public.{table} CASCADE")
        for function in CLOSURE_CREATED:
            cursor.execute(f"DROP FUNCTION {function} CASCADE")
        # 0228's function (#3018), which a full migration in the test creates
        # again; ``finally`` reinstalls the file last.
        cursor.execute("DROP FUNCTION public.stewardship_pledges_authorized_v1(uuid)")
        # 0232's (#3151) too, with the retention triggers that call it.
        cursor.execute(
            "DROP FUNCTION public.stewardship_review_record_retention_v1() CASCADE"
        )
        # 0233's, 0234's, 0235's, 0238's (#3151), 0239's (#3173), 0242's
        # (#3257), 0244's (#3281), 0245's (#3292), 0246's (#3300), 0248's
        # (#3317), 0249's (#3293), 0253's (#3369) and 0259's (#3497), which a full
        # migration in the test creates again too; ``finally`` runs their files again
        # last.
        for function in (
            *SCOPED_MINISTRY_READS,
            *SCOPED_PLEDGE_READS,
            *OPEN_ANSWERS,
            *SCOPED_STREAM_READS,
            *SCOPED_PLEDGE_EDITS,
            *HOME_ADDRESS_READS,
            *TAKEN_BACK_READS,
            *REPORT_BACK_READS,
            *HOUSEHOLD_ORDER,
            *SUBMIT_FAILURE_READS,
            *VALUE_KEY_READS,
            *ACTIVE_ROLE_READS,
            *LIMITATIONS_GIVEN,
        ):
            cursor.execute(f"DROP FUNCTION {function}")
        # 0272's (#3904) too; the safe context goes back older below.
        for function in AUDIT_CHECK_PARTS:
            cursor.execute(f"DROP FUNCTION {function}")
        # 0277's (#3904) with the submission guard that calls them.
        cursor.execute(SUBMISSION_BEFORE_0277)
        for function in ANSWER_GUARD_PARTS:
            cursor.execute(f"DROP FUNCTION {function}")
        # 0308's (#3904): the guard that calls them went back older with 0250's.
        for function in CHANGE_GUARD_PARTS:
            cursor.execute(f"DROP FUNCTION {function}")
        # 0274's (#1063) with the campaign pointer guard that calls it.
        cursor.execute(definition_before("0274", "stewardship_campaign_pointer_v1"))
        cursor.execute(f"DROP FUNCTION {FAMILY_PAGES_CHANGE}")
        # 0278's and 0279's (#1063): the two guards that call them went back older just
        # above.
        for function in (*BOX_FUNCTIONS, *QUESTION_FUNCTIONS):
            cursor.execute(f"DROP FUNCTION {function}")
        # 0282's (#3714) and 0301's (#4361): the guard that calls them went with
        # ``CLOSURE_CREATED``.
        # 0286's (#4045) too: the directory selection goes back older.
        for function in (*NEW_MEMBER_READS, *ADDRESS_PLACE, *FAMILY_SEARCH):
            cursor.execute(f"DROP FUNCTION {function}")
        # 0236's and 0237's (#3151), for the same reason.
        for function in (*TESTING_REPORT_EMAILS, *TESTING_EXPORTS):
            cursor.execute(f"DROP FUNCTION {function} CASCADE")
        for statement in (
            *before_bounce_report(),
            *before_digest_funnel_charts(),
            *before_digest_comparison(),
            *before_comparison_exports(),
            *before_timeline_exports(),
            *before_report_local_days(),
            *before_staff_entered(),
            *before_leader_changes(),
            *before_branding_bundle_mode(),
            *before_ministry_review_pipeline(),
            *before_information_limitation_review(),
            *before_submission_upcoming_pledge(),
            *before_reviewed_form_shown_items(),
            *before_card_answers(),
            *before_configuration_palette(),
            *before_setup_source_check(),
            *before_series_in_force(),
        ):
            cursor.execute(statement)
        before_report_conversion(cursor, views_before)
        before_retire_digests(cursor)
    try:
        yield
    finally:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            # A test that ran the full migration has none of the functions 0276
            # dropped, which the files run again below replace or compare.
            cursor.execute(
                "SELECT 1 FROM pg_proc WHERE proname='stewardship_financial_report_v1'"
            )
            if cursor.fetchone() is None:
                put_back_0276(cursor)
                cursor.execute("SET LOCAL check_function_bodies = true")
            cursor.execute(SWAP[: SWAP.index("DO $check$")])
            before_ministry_submit_rule(cursor)
            # A test that ran the full migration has 0238's live selections,
            # which hold none of the phrases looked for below: their earlier
            # bodies stand in until 0238 runs again last.
            cursor.execute("SET LOCAL check_function_bodies = false")
            for name in WRAPPED_SELECTIONS:
                cursor.execute(
                    "SELECT count(*) FROM pg_proc WHERE proname=%s "
                    "AND pronamespace='public'::regnamespace",
                    [name],
                )
                if cursor.fetchone()[0]:
                    cursor.execute(definition_before("0238", name))
            # The same for the safe context, which 0272 (#3904) split.
            cursor.execute("SELECT to_regprocedure(%s)", [AUDIT_CHECK_PARTS[0]])
            if cursor.fetchone()[0] is not None:
                cursor.execute(CONTEXT_BEFORE_0272)
            cursor.execute("SET LOCAL check_function_bodies = true")
            # A frozen file makes all its objects again, the tables with
            # their guard functions, so each runs at most once.
            installed = set()
            for function, key in CLOSURE_CREATED.items():
                cursor.execute("SELECT to_regprocedure(%s)", [function])
                if cursor.fetchone()[0] is None:
                    module = sys.modules[loader.disk_migrations[key].__module__]
                    cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
                    installed.add(key)
            for table, key in CLOSURE_TABLE_FILES.items():
                cursor.execute("SELECT to_regclass(%s)", [f"public.{table}"])
                if cursor.fetchone()[0] is None and key not in installed:
                    module = sys.modules[loader.disk_migrations[key].__module__]
                    cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
                    installed.add(key)
            for key, created_by in CLOSURE_RERUN.items():
                if created_by in installed:
                    module = sys.modules[loader.disk_migrations[key].__module__]
                    cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # After the created objects: a frozen file run again above (0059)
            # replaces the context check with its older body, which the
            # later file (0065) replaces again here.
            for (table, column), key in CLOSURE_ALTERED.items():
                cursor.execute(
                    "SELECT 1 FROM pg_attribute WHERE attrelid=%s::regclass "
                    "AND attname=%s AND NOT attisdropped",
                    [f"public.{table}", column],
                )
                if cursor.fetchone() is None:
                    module = sys.modules[loader.disk_migrations[key].__module__]
                    cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            cursor.execute(
                "SELECT 1 FROM pg_constraint WHERE conname='configuration_palette' "
                "AND conrelid='public.stewardship_configuration_version'::regclass"
            )
            if cursor.fetchone() is None:
                key = ("stewardship_accounts", "0050_configuration_palette")
                module = sys.modules[loader.disk_migrations[key].__module__]
                cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # After both: a created function's earlier body, made again
            # above, gets the later file's replacement back.
            for function, (key, phrase) in (
                *CLOSURE_REPLACED.items(),
                *CLOSURE_REPLACED_AGAIN.items(),
                *CLOSURE_REPLACED_LAST.items(),
            ):
                cursor.execute(
                    "SELECT prosrc LIKE %s FROM pg_proc WHERE oid=to_regprocedure(%s)",
                    [f"%{phrase}%", function],
                )
                if not cursor.fetchone()[0]:
                    module = sys.modules[loader.disk_migrations[key].__module__]
                    cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # After the function reruns, one of which (0106's) re-creates an
            # older check: the later file that widens it runs again.
            for (table, name), (key, phrase) in CLOSURE_CONSTRAINTS.items():
                cursor.execute(
                    "SELECT strpos(pg_get_constraintdef(oid), %s)>0 "
                    "FROM pg_constraint WHERE conrelid=%s::regclass AND conname=%s",
                    [phrase, f"public.{table}", name],
                )
                if not cursor.fetchone()[0]:
                    module = sys.modules[loader.disk_migrations[key].__module__]
                    cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # A view an earlier file's rerun (0208's) put back older.
            for view, (key, phrase) in CLOSURE_REPLACED_VIEWS.items():
                cursor.execute(
                    "SELECT strpos(pg_get_viewdef(%s::regclass), %s)>0", [view, phrase]
                )
                if not cursor.fetchone()[0]:
                    module = sys.modules[loader.disk_migrations[key].__module__]
                    cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            rerun_old_bodies(cursor, loader.disk_migrations)
            for function, (key, phrase) in CLOSURE_REPLACED_ONLY.items():
                cursor.execute(
                    "SELECT prosrc LIKE %s FROM pg_proc WHERE proname=%s",
                    [f"%{phrase}%", function],
                )
                if not cursor.fetchone()[0]:
                    module = sys.modules[loader.disk_migrations[key].__module__]
                    text = Path(module.FROZEN_SQL).read_text(encoding="utf-8")
                    cursor.execute(_replaced(text, function))
                    # A header without SECURITY DEFINER (0179's baseline
                    # guards) needs the file's alter again, as it ran it.
                    for alter in re.findall(
                        rf"^ALTER FUNCTION public\.{function}\([^)]*\) "
                        "SECURITY DEFINER;$",
                        text,
                        re.M,
                    ):
                        cursor.execute(alter)
            # 0064's file needed the Ministry v1 capture (see
            # ``before_report_local_days``); 0218 (#2584) dropped it.
            cursor.execute(
                "DROP FUNCTION IF EXISTS "
                "public.stewardship_ministry_export_capture_v1()"
            )
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0024_testing_credentials")
                ].__module__
            ]
            restore_testing_credentials(
                cursor, Path(module.FROZEN_SQL).read_text(encoding="utf-8")
            )
            # Near last: the reruns above (the swap's projection, 0109's captures,
            # 0144's request check, 0181's pledge guard and 0215's assisted
            # sign-in) put back bodies without the Family pledges designation
            # (#3018). 0228 runs again whole; its one created function is
            # dropped first, and each other statement can run again.
            cursor.execute(
                "DROP FUNCTION IF EXISTS public.stewardship_pledges_authorized_v1(uuid)"
            )
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_accounts", "0047_family_pledges")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0231 (#3143) replaces both Family sign-ins after those: the
            # credentials restore and 0228 put back bodies that refuse a
            # Testing draft before its start. It only replaces functions, so
            # it runs again whole.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0026_testing_before_start")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0232 (#3151) after everything: the reruns above put back the
            # review tables' guards with their DELETE and 0215's cleanup
            # functions without the review categories. Its one created
            # function is dropped first, with its triggers; each other
            # statement can run again.
            cursor.execute(
                "DROP FUNCTION IF EXISTS "
                "public.stewardship_review_record_retention_v1() CASCADE"
            )
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0027_testing_review_cleanup")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0233, 0234 and 0235 (#3151), after everything their closing
            # checks read is back, and the guards 0235 replaces.
            for function in (
                *SCOPED_MINISTRY_READS,
                *SCOPED_PLEDGE_READS,
                *OPEN_ANSWERS,
            ):
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            for key in (
                ("stewardship_reports", "0063_testing_ministry_reads"),
                ("stewardship_reports", "0064_testing_pledge_reads"),
                ("stewardship_responses", "0034_testing_review_actions"),
            ):
                module = sys.modules[loader.disk_migrations[key].__module__]
                cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0236 (#3151) after them: it calls 0233's selection, and 0232's
            # rerun put back the cleanup functions without its category.
            for function in TESTING_REPORT_EMAILS:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function} CASCADE")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0028_testing_report_emails")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0237 (#3151) after it: the reruns above put back the export
            # guards and the cleanup functions without their Testing branches.
            for function in TESTING_EXPORTS:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function} CASCADE")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0029_testing_exports")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0238 (#3151), after everything its closing check reads is
            # back, with the functions it replaces, then 0239 (#3173), whose
            # twins read 0238's selection, 0240 (#3258), whose submission
            # guard 0231's rerun put back older, 0242 (#3257), which
            # replaces 0238's completeness check, 0243 (#3273), which
            # replaces 0242's household source, 0244 (#3281), which replaces
            # 0238's census guard, 0245 (#3292), which replaces 0244's
            # census guard and 0242's completeness check, 0246 (#3300), which
            # replaces every selection of a Family's name, 0248 (#3317), which
            # widens the event check, safe context and log writer, 0249
            # (#3293, #3295), which replaces 0235's refresh check guard, 0245's
            # census guard and 0244's reading, 0250 (#3307), which replaces
            # what ``before_ministry_submit_rule`` put back, 0251 (#3307),
            # which replaces 0250's lists and 0235's follow-up guards, 0252
            # (#3327), which replaces 0250's two census checks, 0253
            # (#3369), which replaces 0251's By Ministry reports and the
            # roster read that 0189's rerun put back, 0254 (#3373), which
            # turns JIT off again on the leader definition 0070's rerun put
            # back, 0255 (#3455), which replaces 0251's alert content, 0256
            # (#3472), which replaces 0240's submission guard, 0257 (#3490),
            # which replaces 0251's packet and 0253's reports, 0258 (#3495),
            # which replaces 0238's rule of when a decision holds, 0259
            # (#3497), which replaces 0238's Limitations list and guard, 0260
            # (#3553), which replaces 0248's incident kinds, 0251's safe
            # context and 0255's alert content, 0262 (#3713), which
            # replaces 0235's census resolution guard, 0264 (#3791), which
            # replaces 0260's alert content, 0265 (#3768), which replaces
            # 0260's kinds and safe context and 0264's content, 0266
            # (#3724), which replaces 0265's kinds and content, 0275
            # (#3938), which replaces 0266's content, 0268
            # (#3717), which replaces two of 0249's functions, and 0273
            # (#3947) last, which replaces three of 0257's.
            for function in (
                *SCOPED_STREAM_READS,
                *SCOPED_PLEDGE_EDITS,
                *HOME_ADDRESS_READS,
                *TAKEN_BACK_READS,
                *REPORT_BACK_READS,
                *HOUSEHOLD_ORDER,
                *SUBMIT_FAILURE_READS,
                *VALUE_KEY_READS,
                *ACTIVE_ROLE_READS,
                *LIMITATIONS_GIVEN,
            ):
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            for key in (
                ("stewardship_responses", "0035_testing_review_streams"),
                ("stewardship_reports", "0065_testing_pledge_edits"),
                ("stewardship_responses", "0036_optional_language"),
                ("stewardship_responses", "0037_home_address_prefill"),
                ("stewardship_responses", "0038_email_opt_out_prefill"),
                ("stewardship_responses", "0039_census_taken_back"),
                ("stewardship_responses", "0040_census_reports_taken_back"),
                ("stewardship_reports", "0066_household_order_names"),
                ("stewardship_jobs", "0050_family_submit_failure"),
                ("stewardship_responses", "0042_census_check_and_undo"),
                ("stewardship_responses", "0043_ministry_submit_rule"),
                ("stewardship_responses", "0044_ignored_member_requests"),
                ("stewardship_responses", "0045_removed_value_conflict"),
                ("stewardship_responses", "0046_active_ministry_roles"),
                ("stewardship_accounts", "0048_leaders_no_jit"),
                ("stewardship_jobs", "0051_signin_alert_titles"),
                ("stewardship_responses", "0047_nameless_new_member"),
                ("stewardship_reports", "0067_unseen_member_answer"),
                ("stewardship_responses", "0048_keep_limitation_decision"),
                ("stewardship_responses", "0049_limitation_answers_kept"),
                ("stewardship_jobs", "0052_update_alerts"),
                ("stewardship_responses", "0050_automatic_by_hand"),
                ("stewardship_jobs", "0054_mail_alert_words"),
                ("stewardship_jobs", "0055_disk_alert"),
                ("stewardship_jobs", "0056_send_alerts"),
                ("stewardship_jobs", "0058_bulk_alert_words"),
                ("stewardship_responses", "0051_gender_as_word"),
                ("stewardship_reports", "0069_ministry_contacts_speed"),
            ):
                module = sys.modules[loader.disk_migrations[key].__module__]
                cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0271 (#3902) after them: the reruns above put back bodies that
            # name the latest-data export.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_reports", "0068_drop_exact_exports")
                ].__module__
            ]
            restore_exact_exports(
                cursor, Path(module.FROZEN_SQL).read_text(encoding="utf-8")
            )
            # 0272 (#3904) after it: the reruns above put back the whole safe
            # context.
            for function in AUDIT_CHECK_PARTS:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_audit", "0016_split_audit_check")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0274 (#1063), after 0253's and 0161's reruns, which put back the
            # campaign pointer and content guards that know no own page.
            cursor.execute(f"DROP FUNCTION IF EXISTS {FAMILY_PAGES_CHANGE}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0032_own_family_pages")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0276 (#3903) after it: the reruns above made the live-only report
            # functions again, and the captures that call them.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_reports", "0070_one_report_function")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0277 (#3904) after it: the reruns above put back the whole submission
            # guard.
            for function in ANSWER_GUARD_PARTS:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_responses", "0052_split_answer_guard")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0278 (#1063) after it: 0274's and 0277's reruns put back guards that know
            # no switched-off box.
            for function in BOX_FUNCTIONS:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_responses", "0053_family_box_switches")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0279 (#1063) after it: 0278's rerun knows no question.
            for function in QUESTION_FUNCTIONS:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_responses", "0054_family_questions")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0282 (#3714) last: 0249's rerun checks no New Member's request.
            for function in NEW_MEMBER_READS:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_responses", "0055_new_member_request_checks")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0283 (#3766) after them: 0248's, 0266's and 0275's reruns know neither
            # its kinds nor its ends.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0059_incident_ends")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0284 (#3214): 0272's rerun knows no update settings.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_audit", "0017_update_settings_audit")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0285 (#4026) last: 0215's rerun knows no change while going live.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0033_going_live_changes")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0286 (#4045): 0246's rerun knows the search as it was.
            for function in FAMILY_SEARCH:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_reports", "0072_family_search_words")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0287 (#3214): 0284's rerun knows no update runs.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_audit", "0018_update_run_audit")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0288 (#4052): 0283's rerun knows no lost Families.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0060_families_lost")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0289 (#4056): no earlier rerun knows a reminder made again.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0034_reminder_again")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0290 (#4074): 0205's and 0271's reruns know no retried start or close.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0035_boundary_retry")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0291 (#4098): 0161's rerun knows no old change that may be failed.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_accounts", "0052_free_old_change")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0292 (#4106): earlier reruns' guards refuse writes after a clock set back.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_accounts", "0053_clock_set_back")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0293 (#4128): 0164's rerun knows no person's answer.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_reports", "0073_report_prior_answers")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0295 (#4141): 0288's rerun knows no clock that was set back.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0061_clock_alert")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0296 (#4168): 0210's rerun knows no test for a real Family.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_campaigns", "0037_family_test_counts")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0297 (#4195): 0295's and 0043's reruns know the older words alone.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0062_alert_words")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0298 (#4243): 0251's and 0286's reruns know the older bodies alone.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_reports", "0074_guard_speed")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0299 (#4257): 0297's, 0206's and 0043's reruns know the older words alone.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0063_alerts_cure")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0300 (#4321): 0246's rerun keeps no decision in a request's row.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_reports", "0075_information_decisions")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0301 (#4361): 0282's rerun compares an address by its spelling.
            for function in ADDRESS_PLACE:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_responses", "0056_same_address")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0302 (#4371): 0238's rerun doesn't hear a pledge put back over an Edit.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_reports", "0076_pledge_put_back")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0303 (#4379): 0286's and 0298's reruns know fewer of a Member's names.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_reports", "0077_find_names")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0305 (#4433): 0299's rerun knows the older words alone.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0064_resolved_words")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0306 (#4453, #4457): 0305's rerun knows the older words alone.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0065_clock_and_alert")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0307 (#4434): in file order, after the alerts' other functions.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0066_newest_alert")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0308 (#3904): the reruns above put back the whole guard of the
            # changes.
            for function in CHANGE_GUARD_PARTS:
                cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_responses", "0057_split_change_guard")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0309 (#4488): 0306's rerun knows the older words alone.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0067_cleanup_alert")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            # 0310 (#4493): 0309's rerun knows the older words alone.
            module = sys.modules[
                loader.disk_migrations[
                    ("stewardship_jobs", "0068_it_person")
                ].__module__
            ]
            cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            restore_views(cursor, views_before, sources=schema_sources())
            for app, name, applied in removed:
                # A test that ran the full migration recorded the row again.
                cursor.execute(
                    "INSERT INTO django_migrations (app, name, applied) "
                    "SELECT %s, %s, %s WHERE NOT EXISTS (SELECT 1 FROM "
                    "django_migrations WHERE app=%s AND name=%s)",
                    [app, name, applied, app, name],
                )


@contextmanager
def closure_functions_absent():
    """Drop each routine the swap's closure creates, as the base lacks them.

    ``swap_pending`` keeps them (nothing there reads them), but
    database-grants on the users upgrade's base must not name them (#952).
    One that ``swap_pending`` already dropped (it is in ``CLOSURE_CREATED``
    too, such as #1024's recipient read) stays dropped. Afterwards each is
    installed again from its migration's frozen file, unless a full
    migration in the test already did.
    """
    from django.db.migrations.loader import MigrationLoader

    from parishkit.stewardship.runtime_grants import CLOSURE_FUNCTIONS

    migrations = MigrationLoader(connection).disk_migrations
    with connection.cursor() as cursor:
        for function in CLOSURE_FUNCTIONS:
            cursor.execute(f"DROP FUNCTION IF EXISTS public.{function}")
        # Those migrations' frozen files may also create routines outside the
        # registry (0070's leader copy, #1034); the base lacks them too, and
        # each file must install whole again below.
        for key in set(CLOSURE_FUNCTIONS.values()):
            module = sys.modules[migrations[key].__module__]
            text = Path(module.FROZEN_SQL).read_text(encoding="utf-8")
            for name in re.findall(r"^CREATE FUNCTION public\.(\w+)\(", text, re.M):
                # A trigger function's triggers go first (0185's recording
                # trigger, #2202); the file makes them again.
                cursor.execute(
                    "SELECT format('DROP TRIGGER %%I ON %%s', t.tgname, "
                    "t.tgrelid::regclass) FROM pg_trigger t "
                    "JOIN pg_proc p ON p.oid=t.tgfoid WHERE NOT t.tgisinternal "
                    "AND p.pronamespace='public'::regnamespace AND p.proname=%s",
                    [name],
                )
                for (statement,) in cursor.fetchall():
                    cursor.execute(statement)
                cursor.execute(f"DROP FUNCTION IF EXISTS public.{name}")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            for function, key in CLOSURE_FUNCTIONS.items():
                cursor.execute("SELECT to_regprocedure(%s)", [f"public.{function}"])
                if cursor.fetchone()[0] is None:
                    module = sys.modules[migrations[key].__module__]
                    cursor.execute(Path(module.FROZEN_SQL).read_text(encoding="utf-8"))
            rerun_old_bodies(cursor, migrations)


@contextmanager
def provisioned_logins(monkeypatch):
    """Every runtime login, empty, and the real database-grants to fill them.

    Yields a function that runs ``provision_grants`` on this test's own
    connection as the operator would. Its operator, marker and role checks
    are stubbed (the Docker provisioning test covers them); the grants
    themselves, the writer-guard check and the existing-grant checks run
    for real. The logins are dropped afterwards.
    """
    from parishkit.stewardship import database_provisioning as provisioning
    from parishkit.stewardship.runtime_identities import database_identities

    logins = [
        (login, role)
        for _, login, role, _ in database_identities()
        if role is not ServiceRole.MIGRATION
    ]
    with connection.cursor() as cursor:
        for login, role in logins:
            name = psycopg_sql.Identifier(login)
            cursor.execute(
                psycopg_sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(name)
            )
            cursor.execute(
                psycopg_sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name)
            )
            if role is ServiceRole.BACKUP_WORKER:
                cursor.execute(
                    psycopg_sql.SQL("GRANT pg_read_all_data TO {}").format(name)
                )
    # The connection limits' reconciliation (#2333) reads the whole
    # cluster's logins; the Docker provisioning test covers it.
    for name in ("_password", "_admit_operator", "role_limit", "reconcile_limits"):
        monkeypatch.setattr(provisioning, name, lambda *a, **k: None)
    monkeypatch.setattr(provisioning, "_check_role", lambda *a, **k: True)
    # The inspection login (#2148) is cluster-wide and has its own Docker
    # provisioning test; this shared cluster never gets it. The off-site
    # uploader's creation and password check (#235) read its password file,
    # which this stand-in configuration has none of; the login itself is
    # made above like every other, and its own tests cover that step.
    for name in ("ensure_inspect_login", "grant_inspect", "_ensure_uploader"):
        monkeypatch.setattr(provisioning, name, lambda *a: None)
    connection.ensure_connection()
    monkeypatch.setattr(
        provisioning, "_connection", lambda *a: nullcontext(connection.connection)
    )
    configuration = SimpleNamespace(
        postgres=SimpleNamespace(password_file=None, name="stewardship_tests")
    )

    def grants():
        """Run database-grants as the operator; its result."""
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
        return provisioning.provision_grants(configuration, uuid4())

    try:
        yield grants
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            for login, _ in logins:
                name = psycopg_sql.Identifier(login)
                cursor.execute(psycopg_sql.SQL("DROP OWNED BY {}").format(name))
                cursor.execute(psycopg_sql.SQL("DROP ROLE {}").format(name))


def test_database_grants_wait_for_the_swap_closures_functions(tmp_path, monkeypatch):
    """The users upgrade's order: base grants, conversion, migration, grants.

    On the base (the swap's closure pending, the routines and tables it
    adds absent) database-grants succeeds without them; the conversion runs
    as the admin-recovery login with exactly the grants it gave; the full
    migration then installs the swap, the Name lookup and the archive
    tables, and the grants again give web the lookup (#952), the tables
    and the digest ready row's comparison column (#1018). Mail dispatch
    still holds the earlier release's ciphertext reads on the base, which
    database-grants admits there; the full migration's 0073 revokes them
    (#389 L1), and after it the same reads would be refused as excess. The
    backup login's earlier table INSERTs on its run row and the off-site
    copy outcomes are the same case for 0195 (#235, contract): admitted on
    the base, revoked by the full migration, refused as excess after it. So
    are the latest-data export's tables and the worker's INSERT of an export,
    for 0271 (#3902).
    """
    from django.core.management import call_command

    from parishkit.stewardship.runtime_grants import (
        CLOSURE_COLUMNS,
        CLOSURE_FUNCTIONS,
        DISPATCH_TOKEN_FUNCTION,
        MEMBER_NAMES_FOR_FUNCTION,
    )

    lookup = f"public.{MEMBER_NAMES_FOR_FUNCTION}"
    store, _, _ = initialized(tmp_path, rules())
    deployment = str(SystemConfiguration.objects.get().pk)
    configuration = offline_commands(monkeypatch, store)
    with (
        provisioned_logins(monkeypatch) as grants,
        swap_pending(),
        closure_functions_absent(),
    ):
        assert scalar("SELECT to_regprocedure(%s)", [lookup]) is None
        for table in CLOSURE_TABLES:
            assert scalar("SELECT to_regclass(%s)", [f"public.{table}"]) is None
        for table, column in CLOSURE_COLUMNS:
            assert not scalar(
                "SELECT count(*) FROM pg_attribute WHERE attrelid=%s::regclass "
                "AND attname=%s AND NOT attisdropped",
                [f"public.{table}", column],
            )
        with connection.cursor() as cursor:
            cursor.execute(EARLIER_MAIL_TOKEN_READS)
            cursor.execute(EARLIER_BACKUP_INSERTS)
            cursor.execute(EARLIER_EXACT_EXPORTS)
        assert grants() == {"database_grants_provisioned": True}
        assert mail_reads_ciphertext()
        assert backup_inserts() == (True, True, True)
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_admin_recovery")
        result = operator_commands.upgrade_users_command(
            configuration,
            deployment_id=deployment,
            preview=False,
            operation_id=str(uuid4()),
            operator_name="Test operator",
            reason="Users revamp",
            confirmed_administrators=",".join(ADMINS),
        )
        assert result["users_upgrade_applied"] is True
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
        call_command("migrate", interactive=False, verbosity=0)
        runtime_database.require_current_schema()
        with connection.cursor() as cursor:
            cursor.execute("SELECT app, name FROM django_migrations")
            assert set(CLOSURE_FUNCTIONS.values()) <= set(cursor.fetchall())
        assert grants() == {"database_grants_provisioned": True}
        assert scalar(
            "SELECT has_function_privilege('pk_stewardship_web', %s, 'EXECUTE')",
            [lookup],
        )
        # Web inserts into each closure table (the large-change acceptances,
        # 0080, since System health's button, ADM-13 PR 5b), except the
        # address follow-ups (0077, #806), which only mail dispatch reads and
        # updates.
        writers = {
            "stewardship_outbox_address_retry": (
                "pk_stewardship_mail_dispatch",
                "UPDATE",
            ),
            # A refused change's example Families (0085, #530): the worker
            # records them; web only reads them.
            "stewardship_source_drop_example": ("pk_stewardship_worker", "INSERT"),
            # The publication plans and outcomes (0087, #528), which the
            # worker writes; web inserts only the confirmation.
            **dict.fromkeys(
                PUBLICATION_WORKER_TABLES, ("pk_stewardship_worker", "INSERT")
            ),
            # Point-in-time exports' discard record (0109, #1398): only its
            # owner-run functions write it; fact compaction reads it.
            "stewardship_export_discard": ("pk_stewardship_worker", "SELECT"),
            # Clear the halt's halt records (0115, #530): mail dispatch
            # records them; web only reads them.
            "stewardship_mail_halt": ("pk_stewardship_mail_dispatch", "INSERT"),
            # The server's own notices of a failed update (0261, #3590),
            # which the one-off on mail dispatch's login records.
            "stewardship_update_notice": ("pk_stewardship_mail_dispatch", "INSERT"),
            # Ministry leader emails (0120, #1592): web records the request;
            # the worker writes the cohort and recipient rows.
            **dict.fromkeys(
                (
                    "stewardship_leader_email_cohort",
                    "stewardship_leader_email_recipient",
                ),
                ("pk_stewardship_worker", "INSERT"),
            ),
            # Refresh checks (0132, #1689): the worker records them in
            # promotion and reads the start row; web only reads both.
            "stewardship_refresh_check": ("pk_stewardship_worker", "INSERT"),
            "stewardship_refresh_check_start": ("pk_stewardship_worker", "SELECT"),
            # Pledge refresh checks (0134, #1704): the worker records them
            # in promotion; web only reads them.
            "stewardship_pledge_refresh_check": ("pk_stewardship_worker", "INSERT"),
            # To review pledges' checks (0135, #1747), the same way.
            "stewardship_pledge_open_check": ("pk_stewardship_worker", "INSERT"),
            # Added Member links (0141, #1670): the worker records them in
            # promotion; web only reads them.
            "stewardship_added_member_link": ("pk_stewardship_worker", "INSERT"),
            # The report email pipeline (0156, #1786): the scheduler
            # allocates preparations, the worker writes snapshots and
            # recipients, and web reads the completion proof.
            "stewardship_report_email_preparation": (
                "pk_stewardship_scheduler",
                "INSERT",
            ),
            **dict.fromkeys(
                (
                    "stewardship_report_email_snapshot",
                    "stewardship_report_email_recipient",
                ),
                ("pk_stewardship_worker", "INSERT"),
            ),
            "stewardship_report_email_completion_ready": (
                "pk_stewardship_web",
                "SELECT",
            ),
            # Giving no current Family holds (0223, #2922): the worker
            # stages it; web only reads it.
            **dict.fromkeys(
                (
                    "stewardship_source_unattributed",
                    "stewardship_snapshot_unattributed",
                ),
                ("pk_stewardship_worker", "INSERT"),
            ),
        }
        for table in CLOSURE_TABLES:
            login, privilege = writers.get(table, ("pk_stewardship_web", "INSERT"))
            assert scalar(
                "SELECT has_table_privilege(%s, %s, %s)",
                [login, f"public.{table}", privilege],
            ), table
        for table, column in CLOSURE_COLUMNS:
            assert scalar(
                "SELECT has_column_privilege('pk_stewardship_web', %s, %s, 'SELECT')",
                [f"public.{table}", column],
            ), column
        assert not mail_reads_ciphertext()
        assert scalar(
            "SELECT has_function_privilege('pk_stewardship_mail_dispatch', %s, "
            "'EXECUTE')",
            [f"public.{DISPATCH_TOKEN_FUNCTION}"],
        )
        assert not scalar(
            "SELECT has_table_privilege('pk_stewardship_worker', "
            "'public.stewardship_export_request', 'INSERT')"
        )
        # Only the run row's other columns (the registry's column grant).
        assert backup_inserts() == (False, False, False)
        assert scalar(
            "SELECT has_column_privilege('pk_stewardship_backup_worker', "
            "'public.stewardship_backup_run', 'started_at', 'INSERT')"
        )
        with connection.cursor() as cursor:
            cursor.execute(EARLIER_BACKUP_INSERTS)
        with pytest.raises(ConfigError, match="grants exceed initial provisioning"):
            grants()
        with connection.cursor() as cursor:
            cursor.execute(
                EARLIER_BACKUP_INSERTS.replace("GRANT", "REVOKE").replace(
                    " TO ", " FROM "
                )
            )
            cursor.execute(EARLIER_MAIL_TOKEN_READS)
        with pytest.raises(ConfigError, match="column grants exceed"):
            grants()


# The earlier release's mail-dispatch reads of both token ciphertexts, which
# migration 0073 revokes (#389 L1).
EARLIER_MAIL_TOKEN_READS = (
    "GRANT SELECT (ciphertext) ON public.stewardship_family_token "
    "TO pk_stewardship_mail_dispatch; "
    "DO $$ BEGIN "
    "IF to_regclass('public.stewardship_rehearsal_credential') IS NOT NULL THEN "
    "GRANT SELECT (token_ciphertext) ON public.stewardship_rehearsal_credential "
    "TO pk_stewardship_mail_dispatch; END IF; END $$"
)


# The earlier release's backup-login table INSERTs on its run row and the
# off-site copy outcomes, which migration 0195 revokes (#235, contract).
EARLIER_BACKUP_INSERTS = (
    "GRANT INSERT ON public.stewardship_backup_run TO pk_stewardship_backup_worker; "
    "GRANT INSERT ON public.stewardship_backup_upload TO pk_stewardship_backup_worker"
)


# The earlier release's grants for the latest-data export: some on its tables,
# which migration 0271 drops, and the worker's INSERT of an export, which it
# revokes (#3902).
EARLIER_EXACT_EXPORTS = (
    "GRANT SELECT, INSERT ON public.stewardship_exact_export_request "
    "TO pk_stewardship_web; "
    "GRANT SELECT, INSERT ON public.stewardship_exact_export_resolution "
    "TO pk_stewardship_worker; "
    "GRANT INSERT ON public.stewardship_export_request TO pk_stewardship_worker"
)


def backup_inserts():
    """The backup login's table INSERTs and its INSERT on completed_at."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT has_table_privilege('pk_stewardship_backup_worker', "
            "'public.stewardship_backup_run', 'INSERT'), "
            "has_table_privilege('pk_stewardship_backup_worker', "
            "'public.stewardship_backup_upload', 'INSERT'), "
            "has_column_privilege('pk_stewardship_backup_worker', "
            "'public.stewardship_backup_run', 'completed_at', 'INSERT')"
        )
        return cursor.fetchone()


def mail_reads_ciphertext():
    """Whether mail dispatch may read every token ciphertext column there is.

    0215 (#205) drops the rehearsal credential's table.
    """
    return scalar(
        "SELECT has_column_privilege('pk_stewardship_mail_dispatch', "
        "'public.stewardship_family_token', 'ciphertext', 'SELECT') "
        "AND (to_regclass('public.stewardship_rehearsal_credential') IS NULL "
        "OR has_column_privilege('pk_stewardship_mail_dispatch', "
        "'public.stewardship_rehearsal_credential', 'token_ciphertext', 'SELECT'))"
    )


def test_closure_functions_list_every_granted_routine_the_swap_closure_adds(
    tmp_path,
):
    """No grant names an object only the users swap's closure creates, unlisted.

    A scratch database is migrated as ``migrate --users-upgrade-base`` would
    (every app to its target before the swap), then through each closure
    migration in order, and the catalog is diffed after each step (one
    ``migrate_steps`` process runs the base, another every closure step and
    records each step's catalog, #2501), so
    whatever SQL spelling a migration uses (quoting, an unqualified name,
    IF NOT EXISTS, an overload, a view or a procedure) the objects it adds
    are what PostgreSQL reports. A granted routine among them must be in
    CLOSURE_FUNCTIONS, and a granted table or view in CLOSURE_TABLES, with
    the migration that adds it, so database-grants waits for it on the base
    (#952, #1018). A granted column the base's table lacks must be in
    CLOSURE_COLUMNS, with a closure migration, and every one listed there
    must be absent from the base. Registry names are resolved by the
    database too, so type spellings need not match.
    """
    import psycopg
    from django.db.migrations.loader import MigrationLoader

    from parishkit.stewardship.operator_commands import users_upgrade_targets
    from parishkit.stewardship.runtime_grants import (
        CLOSURE_COLUMNS,
        CLOSURE_FUNCTIONS,
        MEMBER_NAMES_FOR_FUNCTION,
        runtime_functions,
        runtime_grants,
    )
    from parishkit.stewardship.runtime_identities import database_identities

    from . import migrate_steps
    from .migrate_steps import catalog, read_snapshot
    from .test_upgrade_parity_postgresql import (
        ROOT,
        SETTINGS,
        database_parameters,
        drop_database,
        run_in_tree,
    )

    loader = MigrationLoader(None, ignore_no_migrations=True)
    closure = runtime_database.users_swap_closure(loader.graph)
    # The closure in an order that applies each migration after its parents.
    steps = []
    for leaf in sorted(loader.graph.leaf_nodes()):
        steps += [
            key
            for key in loader.graph.forwards_plan(leaf)
            if key in closure and key not in steps
        ]
    assert USERS_SWAP in steps and set(CLOSURE_FUNCTIONS.values()) <= closure
    settings_directory = tmp_path / "settings"
    settings_directory.mkdir()
    (settings_directory / "upgrade_parity_settings.py").write_text(SETTINGS)
    # Beside the settings, so ``-m`` finds it on the same path as Django.
    shutil.copy(migrate_steps.__file__, settings_directory)
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    source = ROOT / "src"
    scratch = f"{connection.settings_dict['NAME']}_closure"

    def migrate_through(label, targets, output=()):
        """Migrate the scratch database to each target in one subprocess.

        Targets may be migration-graph nodes, which unpack as ``(app,
        name)`` but are not JSON, so they are passed as plain pairs.
        """
        pairs = [[app, name] for app, name in targets]
        run_in_tree(
            source,
            settings_directory,
            scratch,
            f"migrate_steps through {len(targets)} {label} targets against {scratch}",
            ["-m", "migrate_steps", json.dumps(pairs), *map(str, output)],
            MIGRATE_STEPS_TIMEOUT,
        )

    with psycopg.connect(
        **database_parameters(connection.settings_dict["NAME"]), autocommit=True
    ) as maintenance:
        drop_database(maintenance, scratch)
        maintenance.execute(f'CREATE DATABASE "{scratch}"')
        try:
            migrate_through("base", users_upgrade_targets(loader))
            added_routines, added_relations = {}, {}
            with psycopg.connect(**database_parameters(scratch)) as database:
                routines, relations = catalog(database.cursor())
                cursor = database.cursor()
                cursor.execute(
                    "SELECT c.relname, a.attname FROM pg_attribute a "
                    "JOIN pg_class c ON c.oid=a.attrelid "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='public' AND a.attnum>0 AND NOT a.attisdropped"
                )
                base_columns = set(cursor.fetchall())
                database.rollback()
                base_tables = {table for table, _ in base_columns}
                assert not set(CLOSURE_COLUMNS) & base_columns
                assert set(CLOSURE_COLUMNS.values()) <= closure
                migrate_through("closure", steps, [snapshots])
                for index, key in enumerate(steps):
                    after_routines, after_relations = read_snapshot(
                        snapshots / f"{index}.json"
                    )
                    for oid in after_routines.keys() - routines.keys():
                        added_routines[oid] = (after_routines[oid], key)
                    for oid in after_relations.keys() - relations.keys():
                        added_relations[oid] = (after_relations[oid], key)
                    routines, relations = after_routines, after_relations

                def resolve(kind, name):
                    """The oid the registry's name resolves to, or None."""
                    cursor = database.cursor()
                    cursor.execute(f"SELECT {kind}(%s)::oid", [f"public.{name}"])
                    return cursor.fetchone()[0]

                lookup = resolve("to_regprocedure", MEMBER_NAMES_FOR_FUNCTION)
                assert lookup in added_routines
                for _, _, role, target in database_identities():
                    if role is ServiceRole.MIGRATION:
                        continue
                    for function in runtime_functions(role, target=target):
                        oid = resolve("to_regprocedure", function)
                        assert oid is not None, function
                        key = added_routines.get(oid, (None, None))[1]
                        assert CLOSURE_FUNCTIONS.get(function) == key, function
                    tables, columns = runtime_grants(role, target=target)
                    for table, privileges in columns.items():
                        if table not in base_tables:
                            continue
                        for names in privileges.values():
                            for column in names:
                                pair = (table, column)
                                assert (
                                    pair in base_columns or pair in CLOSURE_COLUMNS
                                ), pair
                    for table in tables.keys() | columns.keys():
                        oid = resolve("to_regclass", table)
                        key = added_relations.get(oid, (None, None))[1]
                        assert CLOSURE_TABLES.get(table) == key, table
        finally:
            drop_database(maintenance, scratch)


def reads_domain_rules(name):
    """Whether the installed body of one replaced function names domain rules."""
    return "stewardship_domain_rule" in scalar(
        "SELECT prosrc FROM pg_proc WHERE oid=%s::regproc", [f"public.{name}"]
    )


def test_only_the_swap_closure_may_be_pending_for_recovery():
    """The relaxed check admits exactly the swap pending, nothing else."""
    runtime_database.require_current_schema()
    with swap_pending():
        with pytest.raises(ConfigError, match="do not match"):
            runtime_database.require_current_schema()
        runtime_database.require_current_schema(users_swap_pending=True)
    # Any other pending migration still refuses, relaxed or not: a leaf of
    # another app is outside the swap's closure.
    from django.db.migrations.loader import MigrationLoader

    other = next(
        key
        for key in sorted(MigrationLoader(connection).graph.leaf_nodes())
        if key[0] != USERS_SWAP[0]
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM django_migrations WHERE app=%s AND name=%s RETURNING applied",
            list(other),
        )
        (applied,) = cursor.fetchone()
    try:
        with pytest.raises(ConfigError, match="do not match"):
            runtime_database.require_current_schema(users_swap_pending=True)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO django_migrations (app, name, applied) "
                "VALUES (%s, %s, %s)",
                [*other, applied],
            )


def offline_commands(monkeypatch, store):
    """Run the operator commands in this process, admitting the real schema state.

    Process admission, the interlock and the capacity and TEMP checks are
    stubbed (covered elsewhere); require_current_schema is not, so the
    commands' own choice of what may be pending is what is tested.
    """
    configuration = SimpleNamespace(
        service_role=ServiceRole.ADMIN_RECOVERY, paths={"authority": store.root}
    )
    monkeypatch.setattr(
        operator_commands,
        "admit_offline_service",
        lambda configuration: ServiceRole.ADMIN_RECOVERY,
    )
    monkeypatch.setattr(
        operator_commands, "configure_operator_database", lambda configuration: None
    )
    monkeypatch.setattr(operator_commands, "StartupLease", lambda *a, **k: _offline())
    monkeypatch.setattr(
        operator_commands, "RuntimeLayout", lambda _: SimpleNamespace(interlock=None)
    )
    for name in (
        "require_no_temporary_authority",
        "require_capacity",
        "require_role_capacity",
    ):
        monkeypatch.setattr(runtime_database, name, lambda *a, **k: None)
    return configuration


def recover(configuration, deployment, email):
    """Recover Administrator access for ``email`` through the real command."""
    return operator_commands.recover_admin_command(
        configuration,
        deployment_id=deployment,
        operation_id=str(uuid4()),
        target_email=email,
        confirmed_email=email,
        operator_name="Test operator",
        reason="Lost administration access",
    )


def test_recovery_works_before_during_and_after_the_conversion(tmp_path, monkeypatch):
    """D2: recovery and the upgrade run with the swap pending, and after it.

    With only the swap pending and the pre-swap SQL installed, as the
    upgrade's base migration leaves the database, recover-admin adds an
    Administrator rule, which opens an Admin session at once; upgrade-users
    then converts with that Administrator confirmed too; recovery still runs
    on the converted configuration before the swap, and every Administrator
    so far opens an Admin session through the pre-swap guard. Once the swap
    is applied recovery still runs, and every Administrator recovered on the
    way opens an Admin session through the swapped guard.
    """
    store, _, _ = initialized(tmp_path, rules())
    deployment = str(SystemConfiguration.objects.get().pk)
    configuration = offline_commands(monkeypatch, store)

    portals = {}

    def sessions(*emails):
        """Each address is an Administrator user who can open an Admin session."""
        users = active_users(store)
        for email in emails:
            assert users[email][1] == "administrator", email
            if email not in portals:
                portals[email] = identity(email, signed_in=False)
            assert forge(portals[email].pk).principal_id == portals[email].pk, email

    with swap_pending():
        with base_recovery_login(monkeypatch):
            # Before the conversion, with only the swap pending.
            preview = operator_commands.preview_recovery_command(
                configuration,
                deployment_id=deployment,
                target_email="early@example.org",
            )
            assert preview["recovery_preview"]
            assert recover(configuration, deployment, "early@example.org")[
                "recovery_applied"
            ]
        # The just-recovered Administrator signs in on the pre-swap SQL.
        early = portals["early@example.org"] = identity(
            "early@example.org", signed_in=False
        )
        assert forge(early.pk).principal_id == early.pk
        with base_recovery_login(monkeypatch):
            result = operator_commands.upgrade_users_command(
                configuration,
                deployment_id=deployment,
                preview=False,
                operation_id=str(uuid4()),
                operator_name="Test operator",
                reason="Users revamp",
                confirmed_administrators=",".join(
                    sorted([*ADMINS, "early@example.org"])
                ),
            )
            assert result["users_upgrade_applied"] is True
            # Converted, swap still pending: recovery writes a users form.
            assert recover(configuration, deployment, "middle@example.org")[
                "recovery_applied"
            ]
        # The pre-swap SQL admits every Administrator of the users form.
        sessions(*ADMINS, "early@example.org", "middle@example.org")
    # The swap applied (the full migration ran): recovery still runs.
    with task_login(ServiceRole.ADMIN_RECOVERY):
        assert recover(configuration, deployment, "late@example.org")[
            "recovery_applied"
        ]
        # A converted configuration is left alone by a repeat.
        assert operator_commands.upgrade_users_command(
            configuration,
            deployment_id=deployment,
            preview=False,
            operation_id=str(uuid4()),
            operator_name="Test operator",
            reason="Users revamp",
            confirmed_administrators="admin@example.org",
        ) == {"users_upgrade_applied": False, "already_users": True}
    sessions(*ADMINS, "early@example.org", "middle@example.org", "late@example.org")


def backup_command(monkeypatch, run_backup):
    """Run `backup` in this process with ``run_backup`` standing in for the set.

    Process admission, the interlock, the identity check and the off-site
    copy are stubbed (covered elsewhere); the schema check is the real one.
    """
    from contextlib import nullcontext

    from parishkit.stewardship import (
        backup,
        backup_boundaries,
        backup_commands,
        runtime_paths,
        startup_interlock,
    )

    monkeypatch.setattr(backup_commands, "configure_logging", lambda: None)
    monkeypatch.setattr(backup_commands, "load_deployment", lambda path: None)
    monkeypatch.setattr(backup_commands, "_admit_backup_identity", lambda: None)
    monkeypatch.setattr(backup_boundaries, "admit_backup_service", lambda c: None)
    monkeypatch.setattr(
        operator_commands, "configure_operator_database", lambda c: None
    )
    monkeypatch.setattr(
        runtime_paths, "RuntimeLayout", lambda c: SimpleNamespace(interlock=None)
    )
    monkeypatch.setattr(
        startup_interlock, "StartupLease", lambda path, offline: nullcontext()
    )
    # No upgrade holds the upgrade lock (#3622; test_backup.py runs the real one).
    monkeypatch.setattr(backup, "upgrade_lock_free", lambda c: nullcontext(True))
    monkeypatch.setattr(backup, "run_backup", run_backup)


@contextmanager
def base_recovery_login(monkeypatch):
    """The admin-recovery login as database-grants leaves it on the base.

    A definer a closure migration creates (runtime_grants.CLOSURE_FUNCTIONS,
    such as #530's debug-off switch read and clear) is granted only once it
    exists (``pending_functions``), so the login's fixture grants skip each
    one the database lacks; otherwise this is ``task_login``.
    """
    from . import task_logins as background

    real = background.runtime_functions

    def base_functions(service, **kwargs):
        """The login's definers without the closure ones not created yet."""
        return frozenset(
            function
            for function in real(service, **kwargs)
            if scalar("SELECT to_regprocedure(%s)", [f"public.{function}"])
        )

    with monkeypatch.context() as patch:
        patch.setattr(background, "runtime_functions", base_functions)
        with task_login(ServiceRole.ADMIN_RECOVERY):
            yield


@contextmanager
def base_backup_login(monkeypatch):
    """The backup login as database-grants leaves it on the users upgrade's base.

    A table a closure migration creates (runtime_grants.CLOSURE_TABLES, such
    as #530's backup requests) is granted only once it exists
    (``pending_tables``), so the login's fixture grants skip each one the
    database lacks; otherwise this is ``backup_login``.
    """
    from . import task_logins as background
    from .test_backup_postgresql import backup_login

    real = background.runtime_grants

    def base_grants(service, **kwargs):
        """The login's grants without the closure tables not created yet."""
        tables, columns = real(service, **kwargs)
        absent = {
            table
            for table in CLOSURE_TABLES
            if scalar("SELECT to_regclass(%s)", [f"public.{table}"]) is None
        }
        return (
            {name: value for name, value in tables.items() if name not in absent},
            {name: value for name, value in columns.items() if name not in absent},
        )

    with monkeypatch.context() as patch:
        patch.setattr(background, "runtime_grants", base_grants)
        with backup_login():
            yield


def test_the_backup_admits_a_database_with_only_the_swap_pending(
    tmp_path, monkeypatch, capsys
):
    """A repeated deploy's step-1 backup runs between the two migrations (#952).

    The schema check is the real one: with only the swap pending the backup
    records its set, whose manifest lists every applied migration but the
    swap, so it restores exactly that state.
    """
    from parishkit.stewardship.cli import main

    from .test_backup_postgresql import FACTS

    initialized(tmp_path, rules())
    listed = []

    def run_backup(configuration, *, record, migrations, recipient):
        """Record one run and keep the migration list the manifest would carry."""
        listed.extend(migrations)
        record(started_at=scalar("SELECT statement_timestamp()"), **FACTS)
        return {
            "database": {"plaintext_bytes": 1},
            "files": {"plaintext_bytes": 1},
            "recipient_fingerprint": FACTS["recipient_fingerprint"],
        }

    backup_command(monkeypatch, run_backup)
    with swap_pending(), base_backup_login(monkeypatch):
        assert main(["backup", "--config", "unused"]) == 0
    assert json.loads(capsys.readouterr().out)["backup_recorded"] is True
    assert listed and USERS_SWAP not in set(map(tuple, listed))


@contextmanager
def restored_copy():
    """A restore of the test database as it is now, as a second database.

    pg_dump and pg_restore are not on the test runner (and the CI runner's
    cannot read a PostgreSQL 18 dump; test_restore_compare_postgresql.py),
    so the server copies the database instead (CREATE DATABASE ... TEMPLATE):
    every table row, function body and grant comes back as a restore brings
    them back. While the context is open the test's connection uses the
    copy; afterwards it is back on the test database and the copy is gone.
    """
    import psycopg

    settings = connection.settings_dict
    original = settings["NAME"]
    copy = f"{original}_restored"
    server = {
        "host": settings["HOST"],
        "port": settings["PORT"],
        "user": settings["USER"],
        "password": settings["PASSWORD"],
        "dbname": "postgres",
        "autocommit": True,
    }
    # A template copy needs no other session on its source.
    connection.close()
    with psycopg.connect(**server) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{copy}"')
        admin.execute(f'CREATE DATABASE "{copy}" TEMPLATE "{original}"')
    settings["NAME"] = copy
    try:
        yield
    finally:
        connection.close()
        settings["NAME"] = original
        with psycopg.connect(**server) as admin:
            admin.execute(f'DROP DATABASE "{copy}" WITH (FORCE)')


def test_a_swap_pending_backup_restores_into_the_same_state(
    tmp_path, monkeypatch, capsys
):
    """Back up with only the swap pending, restore, and recover Admin access.

    The set's manifest lists what the database had applied; restore-check,
    against this image's real migration files, calls it swap_pending (exit
    4), not a mismatch. The restored database is in the same state: only the
    swap pending (the services' check refuses it, the recovery commands'
    admits it) and the pre-swap function bodies installed. recover-admin
    runs there, and the recovered Administrator opens an Admin session
    through the restored pre-swap guard.
    """
    from parishkit.stewardship import restore_check
    from parishkit.stewardship.cli import main

    from .test_backup_postgresql import FACTS

    store, _, _ = initialized(tmp_path, rules())
    deployment = str(SystemConfiguration.objects.get().pk)
    manifest = tmp_path / "manifest.json"

    def run_backup(configuration, *, record, migrations, recipient):
        """Write the set's manifest as the backup does, and record the run.

        The version is this image's own, as a real backup's is: only its own
        release's set is reported as swap_pending (#3728).
        """
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "application_version": restore_check.APPLICATION_VERSION,
                    "image": "ghcr.io/example/stewardship@sha256:" + "c" * 64,
                    "migrations": sorted([app, name] for app, name in migrations),
                }
            )
        )
        record(started_at=scalar("SELECT statement_timestamp()"), **FACTS)
        return {
            "database": {"plaintext_bytes": 1},
            "files": {"plaintext_bytes": 1},
            "recipient_fingerprint": FACTS["recipient_fingerprint"],
        }

    backup_command(monkeypatch, run_backup)
    with swap_pending():
        with base_backup_login(monkeypatch):
            assert main(["backup", "--config", "unused"]) == 0
        assert json.loads(capsys.readouterr().out)["backup_recorded"] is True
        # The restore: a copy of the database the set was taken from.
        with restored_copy():
            code, report = restore_check.check(manifest)
            assert (code, report["result"]) == (
                restore_check.SWAP_PENDING,
                "swap_pending",
            )
            assert report["not_in_backup"] == sorted(
                map(list, restore_check.image_swap_closure())
            )
            assert report["unknown_to_image"] == []
            # The same pending state as before the backup.
            with pytest.raises(ConfigError, match="do not match"):
                runtime_database.require_current_schema()
            runtime_database.require_current_schema(users_swap_pending=True)
            assert (
                scalar(
                    "SELECT count(*) FROM django_migrations WHERE app=%s AND name=%s",
                    list(USERS_SWAP),
                )
                == 0
            )
            assert all(reads_domain_rules(name) for name in REPLACED)
            # Admin-access recovery works on the restored database.
            configuration = offline_commands(monkeypatch, store)
            with base_recovery_login(monkeypatch):
                assert recover(configuration, deployment, "restored@example.org")[
                    "recovery_applied"
                ]
            portal = identity("restored@example.org", signed_in=False)
            assert forge(portal.pk).principal_id == portal.pk
    # The test database itself is back with the swap applied.
    runtime_database.require_current_schema()


@contextmanager
def base_partly_applied():
    """Swap pending and one migration outside its closure pending too.

    The state a `migrate --users-upgrade-base` that stopped partway (a
    failure, a time limit) leaves: the newest migration of another app is
    not yet recorded. Its row is put back afterwards.
    """
    from django.db.migrations.loader import MigrationLoader

    other = next(
        key
        for key in sorted(MigrationLoader(connection).graph.leaf_nodes())
        if key[0] != USERS_SWAP[0]
    )
    with swap_pending():
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM django_migrations WHERE app=%s AND name=%s "
                "RETURNING applied",
                list(other),
            )
            (applied,) = cursor.fetchone()
        try:
            yield
        finally:
            with connection.cursor() as cursor:
                cursor.execute("RESET SESSION AUTHORIZATION")
                cursor.execute(
                    "INSERT INTO django_migrations (app, name, applied) "
                    "VALUES (%s, %s, %s)",
                    [*other, applied],
                )


def test_a_resumed_users_upgrade_reuses_the_earlier_runs_backup(
    tmp_path, monkeypatch, capsys
):
    """A base migration that stopped partway: the repeat reuses the backup.

    With migrations outside the swap pending, `backup` refuses as before;
    `backup --users-upgrade-resume` reports the newest recorded backup (the
    earlier run's step 1, within migrate's 24-hour window) instead of
    taking one, with that set's own off-site state. Without such a backup it
    still refuses; with only the swap pending it backs up as usual.
    """
    from datetime import timedelta

    from parishkit.stewardship.cli import main

    from .test_backup_postgresql import FACTS, recorded

    initialized(tmp_path, rules())
    taken = []

    def run_backup(configuration, *, record, migrations, recipient):
        """Record one fresh run; the reuse path never reaches this."""
        taken.append(sorted(migrations))
        record(started_at=scalar("SELECT statement_timestamp()"), **FACTS)
        return {
            "database": {"plaintext_bytes": 1},
            "files": {"plaintext_bytes": 1},
            "recipient_fingerprint": FACTS["recipient_fingerprint"],
        }

    def backup(*flags):
        """Run the command as the backup login; its exit code and JSON."""
        with base_backup_login(monkeypatch):
            code = main(["backup", "--config", "unused", *flags])
        out = capsys.readouterr().out
        return code, json.loads(out) if out else None

    backup_command(monkeypatch, run_backup)
    resume = "--users-upgrade-resume"
    with base_partly_applied():
        # No recent backup: nothing to reuse, so it refuses either way.
        recorded(age=timedelta(hours=25), manifest_digest="d" * 64)
        assert backup(resume) == (2, None)
        # The earlier run's step-1 backup, copied off-site.
        recorded(manifest_digest="e" * 64)
        assert backup() == (2, None)
        code, report = backup(resume)
        assert code == 0
        assert report["backup_recorded"] is False
        assert report["backup_reused"] is True
        assert report["reused_backup"]["manifest_digest"] == "e" * 64
        assert report["pending_base_migrations"] == 1
        # Whether it was copied is the uploader's answer (#235, contract).
        assert "offsite" not in report
        assert taken == []
    with swap_pending():
        # Only the swap pending: a fresh backup, flag or not.
        code, report = backup(resume)
        assert (code, report["backup_recorded"]) == (0, True)
        assert "backup_reused" not in report
    assert len(taken) == 1
