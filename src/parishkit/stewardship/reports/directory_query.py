"""The installed selection kernel owns both bounded pages and complete exports.

``stewardship_directory_report_v2`` (migration 0050, #933) is v1 plus the
Response and ParishSoft data to check filters, the response columns and
their sort orders. It is also the one place that searches Families: each typed
word must be found (#4045, #4379, migration 0303).
"""

DIRECTORY = "SELECT stewardship_directory_report_v2(%s,%s::jsonb,%s)::text"
