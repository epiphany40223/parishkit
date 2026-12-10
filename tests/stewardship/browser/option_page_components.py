"""Campaign images' refused uploads as pages of their own (#2774).

A refused upload answers with Campaign images drawn again (status 400),
which ``artwork_components`` serves only as the answer to an upload's POST.
The converted-page checks (``test_option_pages.py``) open that error
re-render directly, so these paths serve the same bodies:

- ``ARTWORK_REFUSED``: the Welcome page icon's file refused as no usable
  image, the longest common refusal, with the error summary above the
  slots;
- ``ARTWORK_MISSING``: the Member pages icon's upload refused with no file
  chosen.

Built after ``artwork_components``, which fills the answers they reuse.
"""

from . import artwork_components as artwork

ARTWORK_REFUSED = "/artwork-refused-image"
ARTWORK_MISSING = "/artwork-refused-missing"


def components(context, admin):
    """The two refused re-renders, keyed by the path they are fetched at."""
    refused = {
        ARTWORK_REFUSED: artwork.POSTS[artwork.REFUSED_IMAGE],
        ARTWORK_MISSING: artwork.POSTS[artwork.REFUSED_UPLOAD],
    }
    # Each is a refusal (status 400) with its page as the body.
    assert all(status == 400 for status, _location, _body in refused.values())
    return {path: ("text/html", body) for path, (_s, _l, body) in refused.items()}
