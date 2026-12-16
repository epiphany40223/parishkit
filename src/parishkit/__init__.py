"""Parish-neutral operations automation tools."""

__all__ = ["__version__"]


def __getattr__(name):
    """``__version__``, read from the installed distribution when asked for.

    It is the Python package's version (pyproject.toml), not a product's:
    each product has its own ``version.py``.
    """
    if name == "__version__":
        from importlib.metadata import version

        return version("parishkit")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
