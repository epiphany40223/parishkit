"""The host modules every product's host tools share (#3216, #3521).

Process control, locks, power-cut-safe files, bounded downloads, the
pinned cosign and its checks of a release's image (#3526), the checks a
zipapp makes before anything else, the build of a zipapp, and the
supported-platform table and its checks (``--check-host``, #3527), first
written for Sync's installer and host command
(docs/specs/sync/host-tooling/spec.md) and shared by every product's
installer and updater (docs/specs/host-tooling/spec.md).

Everything here runs on a host as root under the host's own
``/usr/bin/python3 -IS``, so it imports only the standard library and this
package, never a product: what is a product's own reaches it as an
argument (a ``layout.Layout``, a check of every call, the tool's own
refusals). A product's host package imports it, and each tool's zipapp
carries the modules of both that it uses (``build``).
"""
