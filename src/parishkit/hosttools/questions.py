"""Questions to the Administrator, their checks, and the saved answers
(host-tooling spec, Questions and answers: HT-R-010 to HT-R-014, #3653).

This module knows no product: it is given ``Question``s and returns an
``Answer`` to each. An install run uses it in this order:

- ``load`` reads the answers an earlier run saved, from which the product
  makes its questions, and ``given`` those of ``--answers FILE``;
- ``collect`` settles every question, asking at the terminal
  (``Host.answer``) what is still open;
- ``confirm`` shows the whole set and asks to go on;
- ``save`` writes the answers, before the first change to the server.

Nothing is written before ``save``. A run that must stop raises
``Refused``, which the caller adds to its ``flow.Run.REFUSALS``.

**Secrets (HT-R-011).** A secret answer is always a file's content, never
typed or pasted. It is held only in memory, in fields left out of the
values' printed form. No message here holds what was typed, a file's
content or its sha256. The output scrubs a secret file's own text from
before its check runs, and what the check names (``Checked.hide``) once it
returns, in every form ``_hidden`` gives. A check that fails unexpectedly
is told by its error's type alone, since the error's own words may quote
what it was given.
"""

import hashlib
import re
from dataclasses import dataclass, field

from . import records
from .durable import Untrusted, unopened_file
from .jsondata import parsed
from .layout import ROOT
from .output import reason, shown
from .supervise import (
    ANSWER_LIMIT,
    BadAnswer,
    Interrupted,
    NoTerminal,
    Unanswered,
    Unfinished,
    Unwatched,
)

# The saved file's form, and that of ``--answers FILE``; a changed meaning,
# or another kind of answer, takes a new number.
FORMAT = 1
# The most bytes of a file given as an answer, or of ``--answers FILE``.
LIMIT = records.LIMIT
# How often each question is asked before the run stops.
TRIES = 3
# The answers that confirm.
YES = ("y", "yes")
ID = re.compile(r"[a-z0-9_]+")
SHA256 = re.compile(r"[0-9a-f]{64}")
# The most bytes of a question's own text and of the current answer shown
# in it: together well under ``supervise.QUESTION_LIMIT``.
TEXT_LIMIT, CURRENT_LIMIT = 300, 600
# The fewest characters of one line of a hidden text that are scrubbed by
# themselves. A shorter line is hardly a secret (a JSON file's "{" or
# "},"), and scrubbing it would garble every later message that has it.
LINE_LEAST = 4

UNCHANGED = "Nothing was changed."
GIVE_ANSWERS = "To answer without a terminal, give --answers FILE."
PUT_RIGHT = "Put the answers file right, then run this again."
GIVE_YES = "To go on without being asked, give --yes."


class Wrong(Exception):
    """An answer that cannot be used: its text is the reason, a clause on
    one printable line ("it is not a DNS name"). A check raises it, and
    never quotes a file's content in it."""


class Refused(Exception):
    """The run must stop, nothing having been changed: its message says
    what is wrong and what to do. ``advised`` is whether a product's hook said
    what to do, so that nothing is added to it (``Installer.advised``)."""

    advised = False


@dataclass(frozen=True)
class Checked:
    """What a check makes of a good answer: the ``value`` to use (text for
    a text question, whatever the product needs for a file), the words the
    summary shows for it (``shown``, one printable line, which may hold a
    warning), and the strings the run's output must scrub from then on
    (``hide``), in every form ``_hidden`` gives. A message may hold only a
    part of a secret: hide each part that is a secret by itself too."""

    value: object = field(repr=False)
    shown: str
    hide: tuple = field(default=(), repr=False)

    def __post_init__(self):
        if not _line(self.shown):
            raise ValueError("a checked answer is shown as one printable line")
        # A bare string would scrub each of its letters from every message.
        if not isinstance(self.hide, tuple) or not all(
            isinstance(text, str) for text in self.hide
        ):
            raise ValueError("what a checked answer hides is a tuple of strings")
        if any(form in self.shown for form in _hidden(self.hide)):
            raise ValueError("a checked answer shows what it hides")


@dataclass(frozen=True)
class Answer:
    """A settled answer: its checked ``value`` and the words that show it.
    A file's has the ``sha256`` of the content that was checked; one kept
    in place was not read, and has neither value nor sha256."""

    value: object = field(repr=False)
    shown: str
    sha256: object = field(default=None, repr=False)


@dataclass(frozen=True)
class Question:
    """One question of a product's.

    ``id`` names it in the answers files (lowercase letters, digits and
    ``_``) and ``what`` in messages ("the public name"); ``text`` is the
    question, one line without its colon. ``check(given)`` gets the text,
    or the file's bytes, and returns ``Checked`` or raises ``Wrong``; it
    may look something up through the run's supervised call, and changes
    nothing.

    A text question may have a ``default``, the saved or suggested value.
    A ``file`` question takes the path of a file whose content is the
    answer, which may be ``secret`` (its check must then say what to
    ``hide``); ``in_place`` describes the file the product already has, and
    ``destination`` is where it keeps it (with none, nothing of the answer
    is saved). ``missing`` says what to do, in one line or more, to someone
    who has no file yet: with none in place, an empty answer then stops
    the run with it (P-19). ``fixed`` says in one line why a
    re-run may not change the answer it has, and what to do instead;
    ``same(given)`` then says whether another text, or a file's bytes, is
    that same answer all the same, which may be no secret.

    A malformed one is a defect of the product's module: ``ValueError``.
    """

    id: str
    what: str
    text: str
    check: object
    default: object = None
    file: bool = False
    secret: bool = False
    in_place: object = None
    destination: object = None
    missing: object = None
    fixed: object = None
    same: object = None

    def __post_init__(self):
        if not isinstance(self.id, str) or not ID.fullmatch(self.id):
            raise ValueError("a question's id is lowercase letters, digits and _")
        if problem := self._problem():
            raise ValueError(f"the question {self.id}: {problem}")

    def _problem(self):
        """What is wrong with the fields after ``id``, or None."""
        if not _line(self.what) or not callable(self.check):
            return "it needs a name for messages and a check"
        if not _line(self.text) or len(self.text.encode()) > TEXT_LIMIT:
            return f"its text is one printable line of at most {TEXT_LIMIT} bytes"
        if type(self.file) is not bool or type(self.secret) is not bool:
            return "file and secret are true or false"
        files_own = (self.in_place, self.destination, self.missing)
        if self.file:
            if self.default is not None:
                return "a file question has no default"
            if self.in_place is not None and not _line(self.in_place):
                return "in_place is one printable line"
            place = self.destination
            if place is not None and not str(place).startswith(str(ROOT)):
                return "destination is an absolute path"
            if self.missing is not None and not str(self.missing).strip():
                return "missing is what to say"
        elif self.secret or files_own != (None, None, None):
            return "secret, in_place, destination and missing need file"
        elif self.default is not None and not isinstance(self.default, str):
            return "default is text"
        if self.fixed is not None:
            if not _line(self.fixed):
                return "fixed is one printable line"
            if self.default is None and self.in_place is None:
                return "a fixed question needs the answer it has"
        if self.same is not None and (self.secret or not callable(self.same)):
            return "same is a function, and of no secret"
        return None


def _line(text):
    """Whether ``text`` is one printable line that is not empty."""
    return isinstance(text, str) and bool(text) and text.isprintable()


def _typed(text):
    """Whether ``text`` is what a typed answer can be: one printable line
    within the terminal's bound, with no space around it."""
    return (
        _line(text) and text == text.strip(" ") and len(text.encode()) <= ANSWER_LIMIT
    )


def _hidden(texts):
    """Every form in which a message may hold one of the secret ``texts``:
    whole; stripped, since a file's last newline is rarely part of its
    secret; and each line, stripped, of ``LINE_LEAST`` characters or more.
    Each is also given as ``shown`` writes it. A blank text has none."""
    forms = {form for text in texts for form in (text, text.strip()) if text.strip()}
    lines = {line.strip() for text in texts for line in text.splitlines()}
    forms |= {line for line in lines if len(line) >= LINE_LEAST}
    return forms | {shown(form, len(form)) for form in forms}


def _by_id(questions):
    """The questions by their ids, in order; one id twice is a defect."""
    questions = tuple(questions)
    found = {question.id: question for question in questions}
    if len(found) != len(questions):
        raise ValueError("two questions have the same id")
    return found


# The saved answers, and --answers FILE (HT-R-012).


def load(store, files):
    """The fields of the saved answers' file (``files.answers``, a
    ``layout.StateFiles``), each answer under ``answers`` by its question's
    id; None when there is no file. One that is damaged, or that anyone but
    root may change, is ``Refused``, never read as none."""
    if not _directory(store, files):
        return None
    try:
        return records.load(store, files.answers, _problem)
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise Refused(
            f"The saved answers in {files.answers} cannot be used: {error}. "
            f"{UNCHANGED} Do not remove the file or move it aside: it says "
            "whether an installation here was finished. If a newer release wrote "
            "it, use that release's tool. Otherwise put it right, or put it back "
            "from a copy, then run this again. With no copy, ask for help; a site "
            "that is installed runs and is updated without this file."
        ) from None


def _directory(store, files):
    """Whether the state directory is there. It is opened as the updater's
    engine opens it (``Durable.open_trusted``), and ``Refused`` if anyone
    but root may change it or a directory above it: they could take the
    saved answers away, or put others there."""
    try:
        store.close(store.open_trusted(files.directory))
    except Untrusted as error:
        if error.missing:
            return False
        why = str(error)
    except OSError as error:
        why = reason(error)
    else:
        return True
    raise Refused(
        f"The state directory {files.directory} cannot be used: {why}. "
        f"{UNCHANGED} Put that right, then run this again."
    )


def given(store, path, questions):
    """The answers in ``--answers FILE`` at ``path``, by question id, for
    ``collect``. A file that cannot be read or has another form, a question
    not among ``questions`` or an answer of the wrong kind is ``Refused``,
    before anything is asked."""
    questions = _by_id(questions)

    def checked(fields):
        """What is wrong with the file, or None."""
        if problem := _problem(fields, saved=False):
            return problem
        unknown = sorted(fields["answers"].keys() - questions.keys())
        if unknown:
            return f"it answers what is not asked: {shown(', '.join(unknown))}"
        for name, entry in fields["answers"].items():
            if questions[name].file and isinstance(entry, str):
                return f'{name} must name a file, as {{"file": "PATH"}}'
            if not questions[name].file and not isinstance(entry, str):
                return f"{name} must be text, not a file"
        return None

    try:
        return parsed(_content(store, {"file": str(path)}), checked)["answers"]
    except (Wrong, ValueError) as error:
        raise Refused(
            f"The answers file {shown(path)} cannot be used: {error}. "
            f"{UNCHANGED} Put that right, then run this again."
        ) from None


def _problem(fields, saved=True):
    """What is wrong with the fields of an answers file, or None. A field
    or question not known here is no problem. A file's sha256 may be left
    out unless the file is the ``saved`` one."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    if type(fields.get("format")) is not int or fields["format"] != FORMAT:
        return f"format is not {FORMAT}"
    if not isinstance(fields.get("answers"), dict):
        return "answers is not a JSON object"
    for name, entry in fields["answers"].items():
        if isinstance(entry, str):
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            return f"the answer {shown(name)} is neither text nor a file"
        if saved or "sha256" in entry:
            digest = entry.get("sha256")
            if not isinstance(digest, str) or not SHA256.fullmatch(digest):
                return f"the answer {shown(name)} does not hold a sha256"
    return None


def save(run, files, questions, answers, saved):
    """Write ``answers`` (``collect``'s) to the saved answers' file,
    atomically, root's alone. Call it once confirmed, before the first
    change to the server.

    ``saved`` is what ``load`` returned: its fields and answers not known
    here are kept, and so is the entry of a file kept in place. A file's
    entry is where the product keeps it and the sha256 of what was given,
    never the content or the path it came from. A missing state directory
    is made, root's 0700.
    """
    run.step = "saving the answers"
    store, saved = run.store, saved or {}
    entries = dict(saved.get("answers", {}))
    for name, question in _by_id(questions).items():
        answer = answers[name]
        if not question.file:
            entries[name] = answer.value
            continue
        # A text here is an older release's, whose question was one.
        if isinstance(entries.get(name), str):
            del entries[name]
        if answer.sha256 is not None and question.destination is not None:
            place = {"file": str(question.destination), "sha256": answer.sha256}
            entries[name] = {**entries.get(name, {}), **place}
    try:
        data = records.dumped({**saved, "format": FORMAT, "answers": entries}, _problem)
    except ValueError as error:
        raise Refused(
            f"The answers cannot be saved in {files.answers}: {error}. {UNCHANGED}"
        ) from None
    if not _directory(store, files):
        store.make_dir(files.directory)
    store.write(files.answers, data)


# Asking and checking (HT-R-010, HT-R-013).


def collect(run, questions, supplied, ask):
    """The ``Answer`` to each question by its id, in the questions' order.

    ``supplied`` (``given``'s, or None) comes first; then, with ``ask``,
    the terminal; without it, the default or the file in place. A
    ``fixed`` question keeps what it has, and is shown instead of asked.
    Every supplied and fixed answer is settled before anything is asked, so
    one that must stop the run costs the Administrator no typing: all are
    named in one ``Refused``. A wrong supplied answer that may still be
    asked for is said, then asked for.
    """
    questions, supplied = _by_id(questions), supplied or {}
    answers, refused = {}, []
    for name, question in questions.items():
        entry = supplied.get(name)
        try:
            if question.fixed is not None:
                answers[name] = _fixed(run, question, entry)
            elif entry is not None:
                answers[name] = _supplied(run, question, entry)
            elif not ask:
                answers[name] = _current(run, question)
        except Wrong as wrong:
            why = _sentence(f"{question.what}: {wrong}")
            if ask and question.fixed is None:
                run.say(f"An answer that was given cannot be used. {why}")
            else:
                refused.append(f"- {why}")
    if refused:
        listed = "\n".join(refused)
        raise Refused(
            f"These answers are missing or cannot be used:\n{listed}\n"
            f"{UNCHANGED} {PUT_RIGHT if supplied else GIVE_ANSWERS}"
        )
    for name, question in questions.items():
        if name not in answers:
            answers[name] = _asked(run, question)
        elif ask and question.fixed is not None:
            now = _sentence(f"{question.what}: {answers[name].shown}")
            run.say(f"{now} This is not asked again: {_ended(question.fixed)}")
    return {name: answers[name] for name in questions}


def confirm(run, summary, question, yes):
    """Say the ``summary`` of what the run will do, then ask ``question``,
    one short line; anything but ``y`` or ``yes`` is ``Refused``. With
    ``yes`` (``--yes``) nothing is asked, and the log says so. A signal
    that came since the last call or question ends the run here
    (``Interrupted``), so nothing is saved after one."""
    run.say(summary)
    if yes:
        run.record("Not asked: --yes was given.")
    else:
        typed = _ask(run, "the confirmation", f"{question} [y/N] ", GIVE_YES)
        if typed.strip(" ").lower() not in YES:
            raise Refused(f"Not confirmed (only y or yes confirms). {UNCHANGED}")
    run.supervisor.check()


def _fixed(run, question, entry):
    """The answer a ``fixed`` question has; ``Wrong``, with the question's
    reason, if ``entry`` supplies another (HT-R-013): neither the very text
    or the product's own file, nor what the question calls the ``same``. A
    text is shown as it is saved, and not checked again, since a check that
    fails today (a name that does not resolve) must not stop a repair over
    an answer that cannot change."""
    if question.file:
        same = entry is None or _names_own(question, entry)
    else:
        same = entry in (None, question.default)
    if not same and question.same is not None:
        same = question.same(_content(run.store, entry) if question.file else entry)
    if not same:
        raise Wrong(question.fixed)
    if question.file:
        return _current(run, question)
    return Answer(question.default, shown(question.default, ANSWER_LIMIT))


def _supplied(run, question, entry):
    """The answer in ``entry`` (an answers file's, or as one what was
    typed), checked; the file in place, not read, if it names that."""
    if not question.file:
        if not _typed(entry):
            raise Wrong(
                f"it is not one printable line of 1 to {ANSWER_LIMIT} bytes "
                "with no space around it"
            )
        return _checked(run, question, entry)
    if not _names_own(question, entry):
        return _checked(run, question, _content(run.store, entry))
    if question.in_place is None:
        raise Wrong("that is the product's own file, which is not in place yet")
    return _current(run, question)


def _names_own(question, entry):
    """Whether a file's ``entry`` names the product's own file, which means
    "keep the file in place", as a saved entry given back does. Its sha256
    is of what the product was given, and the product may have tidied or
    replaced the file since, so it is not compared."""
    own = question.destination
    return own is not None and entry["file"] == str(own)


def _current(run, question):
    """The answer the question already has: its default, checked again, or
    the file in place, which is not read."""
    if question.default is not None:
        return _checked(run, question, question.default)
    if question.in_place is not None:
        return Answer(None, question.in_place)
    raise Wrong(question.missing or "no answer was given")


def _asked(run, question):
    """Ask at the terminal until an answer can be used, ``TRIES`` times at
    most. An empty line keeps the current answer; with none, it stops the
    run at once if the question says what to do then (``missing``)."""
    prompt = question.text
    current = question.in_place if question.file else question.default
    if current is not None:
        prompt += f" [{_bounded(current)}] (Enter keeps this)"
    for _ in range(TRIES):
        typed = _ask(run, question.what, f"{prompt}: ", GIVE_ANSWERS).strip(" ")
        if not typed and current is None and question.missing is not None:
            raise Refused(f"{_sentence(question.missing)} {UNCHANGED}")
        try:
            if not typed:
                return _current(run, question)
            entry = {"file": typed} if question.file else typed
            return _supplied(run, question, entry)
        except Wrong as wrong:
            run.say(_sentence(f"that answer cannot be used: {wrong}"))
    raise Refused(
        f"None of {TRIES} answers for {question.what} could be used. "
        f"{UNCHANGED} Run the installer again. {GIVE_ANSWERS}"
    )


def _ask(run, what, prompt, instead):
    """One question at the terminal, and the line typed. The log gets the
    question, never what was typed. No terminal, no answer in time, an
    answer too long or not UTF-8, and the end of input are ``Refused``,
    with ``instead``, what to give in place of an answer. A signal goes on
    to end the run (``Interrupted``)."""
    run.step = f"asking for {what}"
    run.record(f"Asking at the terminal for {what}: {prompt}")
    try:
        typed = run.host.answer(what, prompt, record=run.record)
    except (NoTerminal, Unanswered, BadAnswer) as error:
        raise Refused(f"{_sentence(str(error))} {UNCHANGED} {instead}") from None
    if typed is None:
        raise Refused(
            f"The input ended before an answer for {what}. {UNCHANGED} {instead}"
        )
    return typed


def _checked(run, question, found):
    """``found`` (text, or a file's bytes) as the question's check makes it,
    what it hides given to the output's scrubber at once; ``Wrong`` as the
    check raises it, scrubbed. A secret file's own text is scrubbed from
    before the check, so one that quotes it, or forgets to hide it, shows
    none of its lines.

    Any other error is a defect of the check, and only its type is told.
    The refusals are raised outside the handler, so that none carries the
    check's own error along (``__context__``).
    """
    run.step = f"checking {question.what}"
    if question.secret:
        _scrub(run, [found.decode("utf-8-sig", "replace")])
    checked = wrong = defect = None
    try:
        checked = question.check(found)
        if not isinstance(checked, Checked):
            raise TypeError("a check returns Checked")
        # So that a saved text can be given back in an answers file.
        if not question.file and not _typed(checked.value):
            raise TypeError("a text answer's value is text that can be typed")
        if question.secret and not _hidden(checked.hide):
            raise TypeError("a secret's check says what the output must hide")
    except (Interrupted, Unwatched, Unfinished):
        raise  # the run's own endings, of a call the check made
    except Wrong as error:
        wrong = run.out.scrub(str(error))
        if not _line(wrong):
            defect = "a reason that is not one printable line"
    except Exception as error:
        defect = type(error).__name__
    if defect is not None:
        raise Refused(
            f"The check of {question.what} failed unexpectedly ({defect}): this "
            f"is a fault of the tool, not of the answer. {UNCHANGED}"
        )
    if wrong is not None:
        raise Wrong(wrong)
    _scrub(run, checked.hide)
    digest = hashlib.sha256(found).hexdigest() if question.file else None
    return Answer(checked.value, checked.shown, digest)


def _scrub(run, texts):
    """Have the run's output scrub the secret ``texts`` from now on."""
    for form in _hidden(texts):
        run.out.scrub.saw(form)


def _content(store, entry):
    """The bytes of the file that ``entry`` names, read once; ``Wrong``,
    never naming the path or quoting the file, for one that cannot be
    used or does not have the entry's sha256.

    The operator's file may be in a directory of their own, so it is
    reached as ``durable.Filesystem`` says such a path must be: one
    directory at a time from ``/``, no link followed. Whoever owns it may
    change it later: the bytes read here are the ones checked and used.
    """
    text = entry["file"]
    path = ROOT / text.lstrip(str(ROOT))
    plain = text.isprintable() and path.name and ".." not in path.parts
    if not text.startswith(str(ROOT)) or not plain:
        raise Wrong("it is not the whole path of a file, from a slash, with no '..'")
    held = []
    try:
        held.append(store.walk_trusted(path.parent, owned=False)[0])
        held.append(store.open_read_at(held[0], path.name))
        data = store.read_capped(held[1], LIMIT)
    except Untrusted as error:
        raise Wrong(f"a directory on the file's path {error.why}") from None
    except OSError as error:
        why = f"cannot be read ({reason(error)})"
        if len(held) == 1:
            why = unopened_file(error)
        raise Wrong(f"the file {why}") from None
    finally:
        for fd in held:
            store.close(fd)
    if len(data) > LIMIT:
        raise Wrong(f"the file holds more than {LIMIT} bytes")
    if entry.get("sha256") not in (None, hashlib.sha256(data).hexdigest()):
        raise Wrong("the file is not the one its sha256 names")
    return data


def _bounded(current):
    """The current answer as a question shows it, which must leave the
    question within its bound: whole if it could have been typed."""
    said = shown(current, ANSWER_LIMIT)
    return said if len(said.encode()) <= CURRENT_LIMIT else "too long to show"


def _ended(text):
    """``text`` with a full stop at its end."""
    return text if text.endswith(".") else f"{text}."


def _sentence(text):
    """``text`` as a sentence: a capital first, a full stop last."""
    return _ended(text[:1].upper() + text[1:])
