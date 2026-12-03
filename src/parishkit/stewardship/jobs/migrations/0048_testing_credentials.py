"""Model state for Testing's real Family credentials (#205, code PR 2).

The outbox admits Testing mail in the production credential namespace, and
still the rehearsal shape already recorded. The frozen file 0215
(``stewardship_campaigns.0024_testing_credentials``) changes the constraints
in the database; this records them in Django's model state only, so
``makemigrations --check`` stays clean.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_campaigns", "0024_testing_credentials"),
        ("stewardship_jobs", "0047_backup_key_change_once"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="outboxmessage",
                    name="outbox_credential_namespace",
                ),
                migrations.RemoveConstraint(
                    model_name="outboxmessage",
                    name="outbox_family_test_testing",
                ),
                migrations.AddConstraint(
                    model_name="outboxmessage",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("purpose", "family_test"), _negated=True),
                            models.Q(
                                (
                                    "credential_namespace__in",
                                    ["production", "rehearsal"],
                                ),
                                ("mode", "testing"),
                            ),
                            _connector="OR",
                        ),
                        name="outbox_family_test_testing",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="outboxmessage",
                    constraint=models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("credential_epoch_id", None),
                                ("credential_namespace", "none"),
                                ("rehearsal_epoch_id", None),
                                ("sealed_key_id", None),
                                ("sealed_substitutions", None),
                                ("token_generation_id", None),
                            ),
                            models.Q(
                                ("family__isnull", False),
                                models.Q(
                                    models.Q(
                                        ("credential_epoch_id__isnull", False),
                                        ("credential_namespace", "production"),
                                        ("token_generation_id__isnull", False),
                                        models.Q(
                                            models.Q(
                                                ("mode", "production"),
                                                ("rehearsal_epoch_id", None),
                                            ),
                                            models.Q(
                                                ("mode", "testing"),
                                                ("rehearsal_epoch_id__isnull", False),
                                            ),
                                            _connector="OR",
                                        ),
                                    ),
                                    models.Q(
                                        ("credential_epoch_id", None),
                                        ("credential_namespace", "rehearsal"),
                                        ("mode", "testing"),
                                        ("rehearsal_epoch_id__isnull", False),
                                        ("token_generation_id", None),
                                    ),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="outbox_credential_namespace",
                    ),
                ),
            ],
        ),
    ]
