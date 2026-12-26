"""The schema as it was before frozen migration 0271 (#3902), for tests.

0271 drops the latest-data participation export. The closing checks of
earlier migrations still name its tables and functions, and 0271's own tests
start from an installation that has them, so ``before_0271`` puts them back.
"""

import re
from pathlib import Path

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
DROPPED = Path(__file__).with_name("pre_drop_exact_exports_definitions.sql")
# The functions 0271 replaces, each with the file that last defined it before.
REPLACED = {
    "stewardship_source_pin_guard": "0196_report_email_population.sql",
    "stewardship_exact_fact_pin_guard_v1": "0161_report_conversion.sql",
    "stewardship_fact_runtime_binding_v1": "0230_report_facts_takeover.sql",
    "stewardship_fact_input_pin_commit_v1": "0196_report_email_population.sql",
    "stewardship_fact_disposable": "0185_series_in_force.sql",
    "stewardship_export_immutable_v1": "0237_testing_exports.sql",
    "stewardship_export_request_guard_v1": "0237_testing_exports.sql",
    "stewardship_participation_export_capture_v1": "0237_testing_exports.sql",
    "stewardship_participation_export_summary_v1": (
        "0142_participation_export_summary.sql"
    ),
    "stewardship_export_discard_batch_v1": "0109_point_in_time_exports.sql",
    "stewardship_export_discard_due_v1": "0109_point_in_time_exports.sql",
    "stewardship_task_type_creators_v1": "0205_setup_final_load_again.sql",
    "stewardship_task_type_login_v1": "0173_report_email_test.sql",
}
# What 0109 and 0185 changed on the tables, and what 0271 takes from the
# ordinary exports' discard record.
ALTERED = """
ALTER TABLE stewardship_exact_export_request
    ADD COLUMN review_watermark bigint NOT NULL CHECK (review_watermark >= 0);
ALTER TABLE stewardship_exact_export_resolution ALTER COLUMN fact_set_id DROP NOT NULL;
ALTER TABLE stewardship_export_discard ALTER COLUMN request_id DROP NOT NULL;
ALTER TABLE stewardship_export_discard ADD COLUMN exact_request_id uuid UNIQUE
    REFERENCES stewardship_exact_export_request(id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE stewardship_export_discard ADD CONSTRAINT export_discard_one_request
    CHECK ((exact_request_id IS NULL) <> (request_id IS NULL));
"""


def last_body(name, function):
    """``function``'s last definition in frozen file ``name``, whole, as
    ``CREATE OR REPLACE FUNCTION``."""
    text = (MIGRATIONS / name).read_text(encoding="utf-8")
    start = [
        match.start()
        for match in re.finditer(
            rf"^CREATE (?:OR REPLACE )?FUNCTION public\.{function}\(", text, re.M
        )
    ][-1]
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    end = text.index(";", text.index(quote[1], quote.end())) + 1
    return re.sub(r"^CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", text[start:end])


def before_0271(cursor):
    """Put back everything 0271 dropped or replaced, in this transaction."""
    cursor.execute("SET LOCAL check_function_bodies = false")
    cursor.execute(DROPPED.read_text(encoding="utf-8"))
    cursor.execute(ALTERED)
    for function, name in REPLACED.items():
        cursor.execute(last_body(name, function))
    for part in ("ended", "discard"):
        cursor.execute(
            last_body(
                "0109_point_in_time_exports.sql", f"stewardship_exact_export_{part}_v1"
            )
        )
