"""Component checks of the shared UI package that every product's browser
job runs: each product has a thin test file that calls them."""

import pytest

pytest.register_assert_rewrite("shared_ui.shell")
pytest.register_assert_rewrite("shared_ui.toggletip", "shared_ui.help_panel")
