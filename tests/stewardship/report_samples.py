"""Synthetic report email values for the report schedule tests."""


def report(**values):
    """Valid report values with ``values`` replacing the defaults."""
    base = {
        "campaign_id": "6f1c5a52-6c3e-4f2f-9a59-0f4b3c1f2e10",
        "kind": "report",
        "name": "Report",
        "subject": "",
        "intro_html": "",
        "intro_text": "",
        "recipients": [{"group": "administrators"}],
        "schedule": {
            "type": "repeat",
            "frequency": "daily",
            "from": "campaign_start",
            "until": "campaign_end",
            "time": "07:00:00",
        },
        "as_of": "send_time",
        "blocks": [{"block": "response_funnel", "version": 1, "options": {}}],
        "content_required": False,
        "skip_dates": [],
        "paused_ranges": [],
        "slot_basis": "send_date",
    }
    return base | values
