"""Submitting a form exactly as the page offered it (AUTO-R-009, AUTO-R-010).

A form from a page document is submitted with its hidden fields as given,
its fields' current values, and the caller's ``FIELD=VALUE`` arguments for
the fields a person would fill in. Everything is checked before anything is
sent:

- an unknown field, a hidden field (except the request key, through
  ``--request-key``), a secret or file field given as an argument (a
  secret takes ``--secret``, a file an upload), a value
  a choice does not offer, or a disabled field whose condition the
  submission does not meet is a usage error (exit 2);
- a form the server shows unavailable is refused with its reason
  (exit 1); a client-only prerequisite never blocks;
- a form marked ``confirm`` needs ``--yes`` (exit 4); ``--yes`` never
  fills a value in.

Field values are never logged.
"""

from . import errors

UPLOAD = "@-"


def split_uploads(items):
    """``NAME=VALUE`` items apart from the ``NAME=@-`` uploads.

    Returns the other items and the upload field names, in command-line
    order, which is the order the host half sends their frames in.
    """
    plain, uploads = [], []
    for item in items:
        name, separator, value = item.partition("=")
        if separator and name and value == UPLOAD:
            uploads.append(name)
        else:
            plain.append(item)
    return plain, uploads


def parse_assignments(items, *, stdin=None):
    """``NAME=VALUE`` arguments as a dict of name to a list of values.

    A repeated name gives a multiple choice several values. ``NAME=-``
    reads the value from standard input (at most one per invocation).
    Uploads (``NAME=@-``) are taken apart first (``split_uploads``); any
    other value starting with ``@`` names a path, which only the host half
    can read, so it is refused.
    """
    values, read = {}, False
    for item in items:
        name, separator, value = item.partition("=")
        if not separator or not name:
            raise errors.UsageError("A field is given as NAME=VALUE.")
        if value.startswith("@"):
            raise errors.UsageError("Files reach the command through the host half.")
        if value == "-":
            if read or stdin is None:
                raise errors.UsageError("Only one field may read standard input.")
            read = True
            data = stdin.read()
            value = data.decode("utf-8") if isinstance(data, bytes) else data
            value = value.removesuffix("\n")
        values.setdefault(name, []).append(value)
    return values


def _as_list(value):
    """A field's current value as a list of submitted values."""
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _met(depends_on, values):
    """Whether the values submitted enable a conditional field."""
    current = values.get(depends_on["field"], [])
    if depends_on.get("except"):
        return not any(value in depends_on["except"] for value in current)
    return any(value in depends_on["values"] for value in current)


def submission(
    form,
    assignments,
    *,
    yes=False,
    request_key=None,
    key_field=None,
    submitter=None,
    secrets=None,
    uploads=None,
):
    """The data to post for ``form``, or a refusal before anything is sent.

    ``submitter`` picks a named submitter (``NAME`` or ``NAME=VALUE``);
    without one, the first submitter is used, as pressing the form's
    primary action does. A submitter that clears the form's filters sends
    only the form's ``kept`` fields and takes no field arguments. Returns a
    dict of name to a list of values; an upload's value is a ``(file name,
    bytes)`` pair.

    For a multiple choice (checkboxes, a multiple select), ``NAME=`` with
    no value selects nothing, so a ticked box can be cleared.

    ``secrets`` maps a secret field to the value ``--secret`` gave, and
    ``uploads`` a file field to its list of ``(file name, bytes)``; a
    secret field takes no other value and a file field nothing else.
    """
    secrets, uploads = secrets or {}, uploads or {}
    fields = {field["name"]: field for field in form["fields"]}
    assignments = {
        name: (
            []
            if values == [""] and (fields.get(name) or {}).get("multiple")
            else values
        )
        for name, values in assignments.items()
    }
    for name, values in assignments.items():
        if name in form["hidden"]:
            raise errors.UsageError("A hidden field cannot be set.")
        field = fields.get(name)
        if field is None:
            raise errors.UsageError("The form has no such field.")
        if field.get("secret") or field["type"] == "file":
            raise errors.UsageError("That field cannot be given as an argument.")
        if "choices" in field:
            offered = {
                choice["value"]
                for choice in field["choices"]
                if not choice.get("disabled")
            }
            if any(value not in offered for value in values):
                raise errors.UsageError("That choice is not offered.")
        if not field.get("multiple") and len(values) != 1:
            raise errors.UsageError("That field takes one value.")
    for name in secrets:
        if name in assignments or not (fields.get(name) or {}).get("secret"):
            raise errors.UsageError("That field takes no --secret.")
    for name, files in uploads.items():
        field = fields.get(name)
        if name in assignments or field is None or field["type"] != "file":
            raise errors.UsageError("That field takes no upload.")
        if not field.get("multiple") and len(files) != 1:
            raise errors.UsageError("That field takes one file.")
    given = {
        **assignments,
        **{name: [value] for name, value in secrets.items()},
        **uploads,
    }
    if request_key is not None and (
        key_field is None or key_field not in form["hidden"]
    ):
        raise errors.UsageError("This form has no request key.")
    pressed = _submitter(form, submitter)
    if not form["available"]:
        refusal = errors.Unavailable if form.get("temporary") else errors.NotAvailable
        raise refusal("The form is unavailable.", detail=form.get("reason"))

    data = {name: _as_list(value) for name, value in form["hidden"].items()}
    if request_key is not None:
        data[key_field] = [request_key]
    chosen = {
        name: given.get(name, _as_list(field.get("value")))
        for name, field in fields.items()
    }
    for name, field in fields.items():
        depends_on = field.get("depends_on")
        if depends_on is not None:
            enabled = _met(depends_on, chosen)
        else:
            # A disabled field without a condition is never sent.
            enabled = not field.get("disabled")
        if not enabled:
            if name in given:
                raise errors.UsageError("That field is not available.")
            continue
        if chosen[name]:
            data[name] = chosen[name]
    if pressed is CLEARED:
        # A filter form's Clear: only its kept fields, as drawn, and never
        # the submitter's own name, as the page's script sends it.
        if given or request_key is not None:
            raise errors.UsageError("Clearing the filters takes no fields.")
        data = {name: values for name, values in data.items() if name in form["kept"]}
    else:
        data.update(pressed)
    if form.get("confirm") and not yes:
        raise errors.ConfirmationRequired("This form needs --yes.")
    return data


# What ``_submitter`` returns for a submitter that clears the form's
# filters (``clears``): the form's kept fields are then all that is sent.
CLEARED = object()


def _submitter(form, choice):
    """The chosen submitter's name and value, as a browser sends them.

    A form with several submitters needs ``--submit``, unless all but one
    of them clear the form's filters (a filter form's Apply and Clear):
    the one that submits its values is then the default. An unavailable
    submitter is refused like an unavailable form. A clearing submitter
    gives ``CLEARED``.
    """
    submitters = form.get("submitters") or []
    if choice is None:
        submitting = [item for item in submitters if not item.get("clears")]
        if len(submitting) > 1 or (not submitting and len(submitters) > 1):
            raise errors.UsageError("This form has several submitters; use --submit.")
        chosen = (submitting or submitters or [None])[0]
    else:
        name, separator, value = choice.partition("=")
        chosen = next(
            (
                item
                for item in submitters
                if item.get("name") == name
                and (not separator or item.get("value") == value)
            ),
            None,
        )
        if chosen is None:
            raise errors.UsageError("The form has no such submitter.")
    if chosen is not None and chosen.get("available") is False:
        refusal = errors.Unavailable if chosen.get("temporary") else errors.NotAvailable
        raise refusal("The submitter is unavailable.", detail=chosen.get("reason"))
    if chosen is not None and chosen.get("clears") and "kept" in form:
        return CLEARED
    if chosen is None or not chosen.get("name"):
        return {}
    return {chosen["name"]: [chosen.get("value") or ""]}
