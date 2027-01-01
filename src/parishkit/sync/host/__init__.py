"""Sync's host tooling: the host command, and what the installer will use.

Everything here runs on the host as root under the host's own
``/usr/bin/python3 -IS``, so it imports only the standard library and this
package, and each tool ships as a zipapp the build tool composes
(docs/specs/sync/host-tooling/spec.md).
"""
