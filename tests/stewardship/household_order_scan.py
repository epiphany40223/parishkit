"""Finds code that orders a Family's Members by a rule of its own (#3300).

``parishsoft.household_order`` is the one rule and the SQL function
``stewardship_household_order_v1`` its one twin (ui-conventions spec, "Order of
a Family's Members"). ``test_household_order_guard.py`` scans the source with
these helpers and ``database/test_household_order_sql_postgresql.py`` the
installed functions, each against its own short list of exceptions.

The scans read names, not meaning, and prefer missing a copy to stopping
unrelated work. They find the usual forms only: a sort by a Member's DUID,
type or birth date, by whatever name this code base gives them. They pass a
list sorted first by name (a Ministry's roster) and a read that keeps the
newest row of each change. They do not see a list shown in the order it was
stored, or a sort key made in another module.
"""

import ast
import re

# The head and child types household_order knows.
TYPES = ("Head", "Husband", "Wife", "Child", "Son", "Daughter")
_QUOTED = re.compile(rf"""(['"])({"|".join(TYPES)})\1""")
# What a sort names when it sorts a Family's Members or heads. A list called
# ``members`` counts only when it is sorted by number, so by DUID.
_PYTHON = re.compile(
    r"memberDUID|memberType|birth_?date|head_duids|member_duid"
    r"|member_key|entity_key|head_key|kind == .member\b"
    r"|\bheads\b|members\b.*\bint\b"
)
_SQL = re.compile(
    r"\bhead\b|\bhead_(?:key|duid)|member_?(?:key|duid|type)"
    r"|\bm+\.source_key|\bentity_key|birth_?date",
    re.I,
)
# A sort that uses the shared rule: the function itself, or a row's ``place``,
# which household.entity_order made.
_SHARED = re.compile(
    r"\bhousehold_order\b|\bentity_order\b|\.place\b|\[\"place\"\]"
    r"|\bstewardship_household_order_v1\("
)
# A Family's name is no Member's: rows may be grouped by it and then sorted.
_NAME = re.compile(r"(?<!family_)name", re.I)
_NEWEST = re.compile(r"family_version", re.I)
_ENDS = re.compile(r"\b(?:LIMIT|OFFSET|ROWS|FROM|UNION)\b", re.I)


def listed_types(text):
    """The head and child types ``text`` quotes, as code naming them would."""
    return sorted({found[1] for found in _QUOTED.findall(text)})


def _own_rule(pattern, text, key):
    """Whether a sort, written ``text``, orders Members by a rule of its own.

    ``key`` is the part that says by what. A key that starts with a name
    makes a list by name, and one with a version keeps the newest rows.
    """
    if not pattern.search(text) or _SHARED.search(text) or _NEWEST.search(text):
        return False
    name, member = _NAME.search(key), pattern.search(key)
    return not name or bool(member and member.start() < name.start())


def sql_orders(text):
    """Every ORDER BY in ``text`` that sorts Members or heads by its own rule.

    Each is the clause up to the parenthesis, semicolon or keyword that ends
    it, on one line; comments are left out.
    """
    text = re.sub(r"--[^\n]*", "", text)
    found = []
    for start in re.finditer(r"\bORDER\s+BY\b", text, re.I):
        depth, end = 0, start.end()
        while end < len(text):
            if text[end] == "(":
                depth += 1
            elif text[end] == ")":
                depth -= 1
            if depth < 0 or text[end] == ";" or (depth == 0 and _ENDS.match(text, end)):
                break
            end += 1
        clause = " ".join(text[start.start() : end].split())
        if _own_rule(_SQL, clause, clause):
            found.append(clause)
    return found


def python_orders(source):
    """Every sort in Python ``source`` of Members or heads by its own rule.

    ``sorted(...)``, ``.sort(...)`` and ``.order_by(...)`` calls, as written,
    on one line; and the ORDER BY of any SQL the source holds. A sort key that
    is a function of the same module is judged by that function's code.
    """

    def written(*nodes):
        """The source of ``nodes`` on one line."""
        parts = (ast.get_source_segment(source, node) for node in nodes)
        return " ".join(" ".join(part.split()) for part in parts)

    tree = ast.parse(source)
    functions = {
        node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
    }
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found += sql_orders(node.value)
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name not in ("sorted", "sort", "order_by"):
            continue
        # Only the call's own arguments and the list it sorts, not a whole
        # query chain before ``.order_by``.
        keys = [keyword.value for keyword in node.keywords]
        by = node.args if name == "order_by" else keys
        key = written(*by)
        if helper := functions.get(key):
            # Without its docstring, which may name anything.
            key = written(*helper.body[ast.get_docstring(helper) is not None :])
        text = written(*node.args, *keys, *([node.func] if name == "sort" else []))
        if _own_rule(_PYTHON, f"{text} {key}", key):
            found.append(text)
    return found
