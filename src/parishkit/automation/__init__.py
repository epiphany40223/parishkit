"""Generic command-line automation of a ParishKit product's admin pages.

The ParishKit admin automation spec (``docs/specs/automation/spec.md``)
replaces per-page command-line "twins" with four verbs, ``pages``, ``get``,
``post`` and ``help``, which run the product's real views in process and
print one self-describing JSON page document (``pk-page/1``).

This package is the product-neutral half (AUTO-R-012): the page document
and its schema (``document``), the HTML extractor (``extract``), the
in-process dispatcher (``dispatch``), form submission rules (``forms``), the
command line (``cli``) and the session adapter contract each product
implements (``adapter``). It imports no product module; a product supplies
one adapter (Stewardship: ``parishkit.stewardship.admin_automation``).
"""
