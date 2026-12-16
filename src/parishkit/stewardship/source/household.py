"""The order in which one Family's Members are shown (#3259, #3300).

``parishsoft.household_order`` is the rule: heads of household, then other
adults, then children, oldest first. Every page, email and file that lists
one Family's Members sorts them by it, through this module where the list
also holds the Family itself or Members the Family added on its form. A
Family's own name lists its heads by it too. The names SQL searches and sorts
by use the rule's one SQL twin, ``stewardship_household_order_v1`` (frozen
migration 0246).

The order is for showing only. The Family form's projection, its digests and
the stored response keep Member DUID order (``responses.inputs``), so the
order shown never makes an open form stale.
"""

from django.db import connection

from parishkit.parishsoft import household_order

# The key of the Family's own rows, which come before its Members'.
FAMILY_PLACE = (0,)
# Only what the order needs of each asked Member of one snapshot.
_RECORDS_SQL = """
SELECT m.source_key, p.canonical::jsonb->>'memberType',
    p.canonical::jsonb->>'birthdate'
FROM stewardship_snapshot_member m
JOIN stewardship_source_member p ON p.id=m.payload_id
WHERE m.snapshot_id=%s AND m.source_key=ANY(%s)
"""


def entity_order(kind, key, member_type=None, birthdate=None):
    """The sort key of one subject among its Family's, by its entity.

    ``kind`` and ``key`` are the entity as change rows name it: a Member
    (``"member"``, its DUID) sorts by the household order of its type and
    birth date, a Member the Family added (``"proposed_member"``, its local
    id) after every ParishSoft Member, and anything else is the Family's
    own, which comes first. Local ids ascend in the order the Members were
    added (``family-v1.js``). A Member whose record is gone has no type, so
    it sorts among the other adults.
    """
    if kind == "member" and str(key).isdigit():
        record = {
            "memberDUID": key,
            "memberType": member_type,
            "birthdate": birthdate,
        }
        return (1, household_order(record))
    if kind in {"member", "proposed_member"}:
        return (2, str(key))
    return FAMILY_PLACE


def member_types(snapshot_id, duids):
    """``{DUID text: (type, birth date)}`` of the Members in one snapshot.

    For lists whose own read does not give them; the pairs are
    ``entity_order``'s last arguments. A Member the snapshot does not hold is
    left out. One query, none without a Member to look up.
    """
    keys = sorted({str(duid) for duid in duids})
    if not keys:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(_RECORDS_SQL, [snapshot_id, keys])
        return {key: (kind, born) for key, kind, born in cursor}
