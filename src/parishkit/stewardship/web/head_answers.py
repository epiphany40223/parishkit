"""The answer to HEAD leaves the application without its body (#4266).

Django hands the server the body of an answer to HEAD too. Gunicorn drops it,
and warns of it in the process log, so an outside monitor that asks with HEAD
filled that log with empty warnings.

This wraps the whole WSGI application instead of being a middleware. A
middleware would have to be the outermost of a list that the web runtime
extends at its front, would miss what Django answers outside that list, and
would have to replace the body of a response that owns a file or a guarded
database read. Here every answer is final, and nothing after it reads the body.
"""


class _WithoutBody:
    """An answer's body, produced and closed as before, with its bytes left out."""

    def __init__(self, body, *, read):
        self.body, self.read = body, read

    def __iter__(self):
        """One empty piece for each real one.

        The body is still produced: a guarded page's audit entry says whether
        its producer finished (``web.responses``). The empty pieces make the
        server send the headers when it did before, so an error halfway ends
        the same way.
        """
        if self.read:
            for _ in self.body:
                yield b""

    def close(self):
        """Close the response, and with it its file or its guarded read."""
        close = getattr(self.body, "close", None)
        if close is not None:
            close()


def without_head_bodies(application):
    """Wrap a WSGI application; the headers, and every other method, are untouched."""

    def answer(environ, start_response):
        """Pass a request on, and keep the body of an answer to HEAD back."""
        body = application(environ, start_response)
        if environ["REQUEST_METHOD"] != "HEAD":
            return body
        # HEAD needs no bytes of a file, and Gunicorn reads no real one either.
        wrapper = environ.get("wsgi.file_wrapper")
        is_file = wrapper is not None and isinstance(body, wrapper)
        return _WithoutBody(body, read=not is_file)

    return answer
