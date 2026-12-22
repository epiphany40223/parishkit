"""Stewardship's host tools: the updater (#3216, #3526) and the
installer (#3685).

Like Sync's host package, and unlike the rest of Stewardship, these
modules run on the host itself, as a zipapp under the host's own Python
(``/usr/bin/python3 -IS``), with nothing of ParishKit installed: they
import only the standard library, the shared host package
(``parishkit.hosttools``) and each other, never Django or the rest of
Stewardship (``tests/stewardship/host/test_imports.py``). The shared
host-tooling spec (docs/specs/host-tooling/spec.md) says what they do.
"""
