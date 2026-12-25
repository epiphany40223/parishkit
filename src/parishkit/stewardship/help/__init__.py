"""Help topics: Markdown files beside the code, read and drawn for the Admin portal.

Stewardship's UI spec, "Help", and UI-R-006 of the ParishKit UI conventions
give the rules. A topic is one file, ``en/<topic>.md``:

- YAML front matter between two ``---`` lines, with these keys:
  ``title``; ``audience`` (``staff`` or ``it``); ``summary``, one sentence;
  ``pages``, the navigation-registry keys of the pages it is the help of;
  ``roles``, who sees it; ``phase`` (``before``, ``during``, ``after`` or
  ``any``); and ``group``, where the help centre shows it: ``intro`` (the
  introduction and its concepts, and the glossary), ``phase`` (a topic of the
  campaign year, with its phase; the one with ``steps`` is its phase's
  guide), ``role`` (one for each role), ``faq`` (questions: each ``##``
  heading ends in ``?``) or ``page``. Only a page topic names ``pages``, and
  it names one at least; a topic of ``intro``, ``role`` or ``faq`` has
  ``phase: any`` (Stewardship's UI spec, "Help topic groups"). A page that
  one address pattern serves several of is named with its argument:
  ``integration_settings/parishsoft``. A page's entry may end
  in the anchor of one of the topic's ``##`` headings, such as
  ``review_wizard_page#pages``: that page's Help control opens the topic
  there, and at its top otherwise. ``steps`` is optional,
  for a guide: the anchors of ``##`` headings, each with one sentence that the
  help centre shows under that step. ``covers`` and ``specs`` are optional
  too: the repository paths (a file, or a folder ending in ``/``) and the
  Stewardship spec sections
  (``docs/specs/stewardship/<spec>/spec.md#<anchor>``) whose change can make
  the topic wrong, beyond its pages' own files (``coverage``, #3017).
- A CommonMark body with ``##`` and ``###`` headings, each ending in its
  anchor: ``## Decide a request {#decide}``. A ``##`` heading may keep its
  section to some of the topic's roles: ``{#enter roles=administrator,staff}``.
- Links: ``page:<key>`` to an Admin page, ``help:<topic>`` or
  ``help:<topic>#<anchor>`` to a topic, and ``https:`` to another site. A
  link its reader may not open is drawn as its text alone.
- Bold names a control, word for word. Bold that ends in a colon is a lead-in,
  which starts its paragraph or list item. A lead-in is the topic's own words,
  which no test ties to a page: a reviewer checks it against what it describes.
- A block quote that starts with ``**Ask IT:**`` is an Ask IT callout, the one
  place a staff topic may link an IT topic or use an IT word. It is drawn as an
  information notice titled Ask IT. A Ministry leader reads none: they ask the
  parish office or a Staff person.
- A diagram, at most one in a topic, is a fenced block that opens with
  ``flow`` and the diagram's name. Each line is one step, ``Label: words``;
  the two lines after a step that start with ``- `` are its named branches,
  for one choice at most (``topics._flow`` has an example). It is drawn as a
  list of boxes joined by arrows.
- Only paragraphs, lists (one inside another at most), Ask IT callouts,
  diagrams, bold, emphasis, links and code words. No code block: name a
  command in the text.

``topics`` reads and checks the files, ``access`` decides who sees what,
``rendering`` draws a topic as sanitized HTML and ``centre`` gathers them for
the help centre (``accounts/help_views.py``). ``coverage`` is the pull
request help check, which names the topics a change can make wrong.
``tests/stewardship/test_admin_help_topics.py`` checks the topics themselves.
"""
