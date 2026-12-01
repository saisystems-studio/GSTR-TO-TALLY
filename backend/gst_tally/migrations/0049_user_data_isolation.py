from django.db import migrations, models
from django.utils import timezone

from gst_tally.services.ownership import owned_key, owner_scope

UPLOAD_GAP_SECONDS = 3   # rows of one upload are written back to back; a pause means another upload entered the batch


def rekey_vouchers(apps, schema_editor):
    Mapping = apps.get_model("gst_tally", "TallyVoucherMapping")
    rows = Mapping.objects.filter(batch__uploaded_by__isnull=False, legacy_idempotency_key="").values_list(
        "pk", "idempotency_key", "tally_company", "batch__uploaded_by_id")
    for pk, key, company, owner in list(rows):
        Mapping.objects.filter(pk=pk).update(legacy_idempotency_key=key, idempotency_key=owned_key(owner, company, key))


def restore_keys(apps, schema_editor):
    Mapping = apps.get_model("gst_tally", "TallyVoucherMapping")
    for pk, legacy in list(Mapping.objects.exclude(legacy_idempotency_key="").values_list("pk", "legacy_idempotency_key")):
        Mapping.objects.filter(pk=pk).update(idempotency_key=legacy)


def copy_ledger_names(apps, schema_editor):
    """A saved ledger name moves to its user only when exactly one user and company used that party."""
    Ledger, Mapping = apps.get_model("gst_tally", "GSTLedgerMapping"), apps.get_model("gst_tally", "TallyVoucherMapping")
    used = {}
    for gstin, owner, company in Mapping.objects.filter(batch__uploaded_by__isnull=False).values_list(
            "party_gstin", "batch__uploaded_by_id", "tally_company").distinct():
        used.setdefault(gstin, set()).add(owner_scope(owner, company))
    for row in list(Ledger.objects.filter(owner_scope="")):
        scopes = used.get(row.gstin, set())
        if len(scopes) == 1:
            Ledger.objects.get_or_create(owner_scope=next(iter(scopes)), gstin=row.gstin, mapping_type=row.mapping_type, defaults={
                "gst_party_name": row.gst_party_name, "tally_ledger_name": row.tally_ledger_name, "is_active": row.is_active})


def drop_owned_ledger_names(apps, schema_editor):
    apps.get_model("gst_tally", "GSTLedgerMapping").objects.exclude(owner_scope="").delete()


def isolate_mixed_batches(apps, schema_editor):
    """Uploads of different users could share one open batch. Rows carry no uploader, so every open batch that received more
    than one upload is closed. Nothing is deleted."""
    Batch, Invoice, Job = (apps.get_model("gst_tally", n) for n in ("GSTImportBatch", "GSTInvoice", "LocalTallyJob"))
    now = timezone.now()
    open_batches = Batch.objects.filter(expires_at__gt=now, isolated_at__isnull=True).exclude(company_gstin="")
    for pk in list(open_batches.values_list("pk", flat=True)):
        times = list(Invoice.objects.filter(import_batch_id=pk).order_by("created_at").values_list("created_at", flat=True))
        if any((b - a).total_seconds() > UPLOAD_GAP_SECONDS for a, b in zip(times, times[1:])):
            Batch.objects.filter(pk=pk).update(isolated_at=now)
            Job.objects.filter(batch_id=pk, status="QUEUED", claimed_at__isnull=True).update(
                status="EXPIRED", error_message="Batch isolated; never sent.")


class Migration(migrations.Migration):
    dependencies = [("gst_tally", "0048_master_preparation_job")]
    operations = [
        migrations.AddField("gstimportbatch", "isolated_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("tallyvouchermapping", "legacy_idempotency_key", models.CharField(blank=True, default="", max_length=64)),
        migrations.AddField("gstledgermapping", "owner_scope", models.CharField(blank=True, default="", max_length=64)),
        migrations.RemoveConstraint("gstledgermapping", "unique_gstin_mapping_type"),
        migrations.AddConstraint("gstledgermapping", models.UniqueConstraint(
            fields=["owner_scope", "gstin", "mapping_type"], name="unique_owner_gstin_mapping")),
        migrations.RunPython(rekey_vouchers, restore_keys),
        migrations.RunPython(copy_ledger_names, drop_owned_ledger_names),
        migrations.RunPython(isolate_mixed_batches, migrations.RunPython.noop),
    ]
