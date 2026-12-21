"""Read-only, value-free PostgreSQL schema fingerprints, one digest per object.

The one reader of Stewardship's schema: the recorded baseline, the upgrade
parity test, the leaked-schema guard and the fingerprint file of a live
database (``schema_read``) all use it. It renders what a definition means,
never the history that led to it (HT-R-044): rights are sorted sets, and a
definition PostgreSQL prints in two ways after a dump and reload is brought
to one (``settled``). Changing what it renders changes every digest, so it
also raises ``parishkit.schema_fingerprint.FORMAT_VERSION``.
"""

import hashlib
import json
import re


def _rights(acl):
    """SQL for an access-control list as the sorted set of its entries.

    PostgreSQL keeps a list in the order of the grants that made it, so two
    equal databases can store it differently. Each entry is (grantee,
    privilege, grantable, grantor), sorted by bytes, not by the database's
    own collation. No role can be named ``public``, so it stands for PUBLIC.
    """
    return f"""ARRAY(
                   SELECT json_build_array(
                       CASE WHEN a.grantee=0 THEN 'public'
                            ELSE pg_get_userbyid(a.grantee)::text END,
                       a.privilege_type, a.is_grantable,
                       pg_get_userbyid(a.grantor))::text COLLATE "C"
                   FROM aclexplode({acl}) a ORDER BY 1)"""


# A list never changed is stored as NULL, which means the default: one whose
# grants were all undone must equal it. A sequence's default is 's' ('S' is a
# foreign server's).
_RELATION_ACL = """COALESCE(c.relacl, acldefault(
                   CASE WHEN c.relkind='S' THEN 's'::"char" ELSE 'r'::"char" END,
                   c.relowner))"""
_FUNCTION_ACL = "COALESCE(p.proacl,acldefault('f',p.proowner))"

QUERIES = {
    "relations": f"""
        SELECT c.relname, c.relkind, c.relrowsecurity, c.relforcerowsecurity,
               c.relpersistence,
               ARRAY(SELECT o COLLATE "C" FROM unnest(c.reloptions) o ORDER BY 1),
               CASE WHEN c.relkind IN ('v','m') THEN pg_get_viewdef(c.oid, true) END,
               pg_get_userbyid(c.relowner),
               {_rights(_RELATION_ACL)},
               s.seqtypid::regtype::text, s.seqstart, s.seqincrement, s.seqmax,
               s.seqmin, s.seqcache, s.seqcycle
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_sequence s ON s.seqrelid=c.oid
        WHERE n.nspname='public' AND c.relname LIKE 'stewardship_%'
              AND c.relkind IN ('r','v','S','p','m','f')
    """,
    # attacl holds column-level grants (database-grants installs many, such as
    # runtime_grants.BACKUP_PANEL_COLUMNS); without it a committed column GRANT
    # or REVOKE went unnoticed (#1519). PostgreSQL resets it to NULL once the
    # last column grant is revoked or its grantee dropped, so no normalising.
    "columns": f"""
        SELECT c.relname || '.' || a.attname,
               format_type(a.atttypid,a.atttypmod), a.attnotnull,
               a.attidentity, a.attgenerated, co.collname,
               pg_get_expr(d.adbin,d.adrelid),
               row_number() OVER (PARTITION BY c.oid ORDER BY a.attnum),
               {_rights("a.attacl")}
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        LEFT JOIN pg_collation co ON co.oid=a.attcollation
        WHERE n.nspname='public' AND c.relname LIKE 'stewardship_%'
          AND c.relkind IN ('r','v','p','m','f')
          AND a.attnum>0 AND NOT a.attisdropped
    """,
    # PostgreSQL enforces a foreign key with internal triggers on both tables,
    # which DISABLE TRIGGER ALL (or an interrupted pg_restore
    # --disable-triggers) leaves off. Their names hold object numbers, so each
    # is told by its side, its event and whether it is enabled.
    "constraints": """
        SELECT c.relname || '.' || k.conname, k.contype, k.convalidated,
               k.condeferrable, k.condeferred, pg_get_constraintdef(k.oid, true),
               ARRAY(SELECT (t.tgrelid=k.conrelid)::text || t.tgtype
                            || t.tgenabled::text COLLATE "C"
                     FROM pg_trigger t
                     WHERE t.tgconstraint=k.oid AND t.tgisinternal ORDER BY 1)
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname LIKE 'stewardship_%'
    """,
    "indexes": """
        SELECT i.relname, pg_get_indexdef(i.oid), x.indisvalid, x.indisready
        FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
        JOIN pg_class c ON c.oid=x.indrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname LIKE 'stewardship_%'
    """,
    "functions": f"""
        SELECT p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')',
               pg_get_functiondef(p.oid), pg_get_userbyid(p.proowner),
               {_rights(_FUNCTION_ACL)}
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public' AND p.proname LIKE 'stewardship_%'
    """,
    "triggers": """
        SELECT c.relname || '.' || t.tgname, t.tgenabled, pg_get_triggerdef(t.oid, true)
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname LIKE 'stewardship_%'
          AND NOT t.tgisinternal
    """,
    # The schema has none, so any is a stray one: a rule can drop a write
    # without an error. A view's own definition is its "_RETURN" rule.
    "rules": """
        SELECT c.relname || '.' || r.rulename, r.ev_enabled,
               pg_get_ruledef(r.oid, true)
        FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname LIKE 'stewardship_%'
          AND r.rulename <> '_RETURN'
    """,
    "policies": """
        SELECT c.relname || '.' || p.polname, p.polcmd, p.polpermissive,
               ARRAY(SELECT CASE WHEN role=0 THEN 'public'
                     ELSE pg_get_userbyid(role)::text END COLLATE "C"
                     FROM unnest(p.polroles) role ORDER BY 1),
               pg_get_expr(p.polqual,p.polrelid),
               pg_get_expr(p.polwithcheck,p.polrelid)
        FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname LIKE 'stewardship_%'
    """,
}


# PostgreSQL prints two things in one way when a statement was first run and in
# another once that text has been reloaded from a dump (a further reload changes
# nothing). Both mean the same, so ``settled`` gives them one form. It does not
# parse SQL, so it also rewrites such text inside a string or a quoted name;
# nobody writes that by accident. A form missing here (a literal of another type
# in a UNION) fails the dump-and-restore test, never silently.
#
# 1. ``column IN ('a', 'b')`` on a varchar column: first a cast of the whole
#    array, then one of each element, in the two styles PostgreSQL prints.
#    Only an array of nothing but varchar literals is touched.
_STRING = r"E?'(?:[^']|'')*'"
_VARCHAR = rf"{_STRING}::character varying"
_VARCHARS = rf"{_VARCHAR}(?:, {_VARCHAR})*"
_PRETTY_ARRAY = re.compile(rf"ARRAY\[({_VARCHARS})\]::text\[\]")
_PLAIN_ARRAY = re.compile(rf"\(ARRAY\[({_VARCHARS})\]\)::text\[\]")
# 2. A bare literal in a later arm of a subquery's UNION: first unnamed, then
#    named after its own type. Such a name means nothing, since the first arm
#    names the column, so it is dropped.
_TYPE_NAMES = {
    "text": "text",
    "character varying": '"varchar"',
    "numeric": '"numeric"',
    "smallint": "int2",
    "integer": "int4",
    "bigint": "int8",
    "boolean": "bool",
    "uuid": "uuid",
    "jsonb": "jsonb",
    "date": "date",
    "timestamp with time zone": "timestamptz",
    "interval": '"interval"',
    "bytea": "bytea",
}
_NAMED_LITERAL = re.compile(
    rf"((?:NULL|{_STRING})::(?:"
    + "|".join(
        rf"{kind}(?:\[\])?(?= AS {name}[,\n)])" for kind, name in _TYPE_NAMES.items()
    )
    + r')) AS [a-z0-9"]+'
)


# A function's SET clauses, in the header pg_get_functiondef prints.
_SETTINGS = re.compile(r"(?:^ SET .*\n)+(?=AS \$|BEGIN ATOMIC|RETURN )", re.M)


def ordered(function):
    """A function's text with its settings sorted, not in the order they were set."""
    return _SETTINGS.sub(
        lambda found: "".join(sorted(found[0].splitlines(True))), function, count=1
    )


def settled(definition):
    """An expression or view in the one form both of its histories share."""
    definition = _PLAIN_ARRAY.sub(
        lambda found: f"ARRAY[{re.sub(_VARCHAR, r'(\g<0>)::text', found[1])}]",
        definition,
    )
    definition = _PRETTY_ARRAY.sub(
        lambda found: f"ARRAY[{re.sub(_VARCHAR, r'\g<0>::text', found[1])}]",
        definition,
    )
    return _NAMED_LITERAL.sub(r"\1", definition)


def definitions(connection):
    """Map each object to the text its digest is taken from, per kind.

    Tests print this text to explain a difference; it never leaves them. A
    function's text is its source as written, which no reload changes, so only
    its settings are ``ordered``.
    """
    result = {}
    with connection.cursor() as cursor:
        for kind, query in QUERIES.items():
            cursor.execute(query)
            objects = {}
            for name, *definition in cursor.fetchall():
                if name in objects:
                    raise ValueError("Duplicate schema inventory identity")
                form = ordered if kind == "functions" else settled
                definition = [
                    form(value) if isinstance(value, str) else value
                    for value in definition
                ]
                objects[name] = json.dumps(definition, separators=(",", ":"))
            result[kind] = dict(sorted(objects.items()))
    return result


def digest(text):
    """The SHA-256 of one definition's text."""
    return hashlib.sha256(text.encode()).hexdigest()


def inventory(connection):
    """Fingerprint definitions, never table contents, credentials or object OIDs."""
    return {
        kind: {name: digest(text) for name, text in objects.items()}
        for kind, objects in definitions(connection).items()
    }
