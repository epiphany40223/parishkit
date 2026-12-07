"""Helpers shared from ``test_admin_report_reads.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

POPULATION = {
    "families": 10,
    "active_members": 20,
    "eligible_email": 9,
    "deliverable_email": 8,
    "responses": 3,
    "annual_pledge": "1234.56",
}


# Counts of Families whose email the campaign may use, named as the
# statistics name them: numbers, never an address.
COUNTS = {"eligible_email", "deliverable_email"}
