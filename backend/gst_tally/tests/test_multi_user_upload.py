"""Two registered users, two devices, the same company: uploads, previews and batches never mix."""
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from gst_tally.models import GSTImportBatch, GSTInvoice

HEADER = b"GSTIN of supplier,GSTIN of recipient,Invoice number,Invoice Date,Taxable Value,Invoice Value\n"
ROW = b"33AAACB2894G1ZJ,33AFHPM6103Q1Z8,INV-%d,01-08-2026,100,118\n"


@override_settings(TALLY_LOCAL_AGENT_REQUIRED=True, GST_LOOKUP_ENABLED=False)
class MultiUserUploadTests(TestCase):
    def setUp(self):
        self.users = [get_user_model().objects.create_user(name, password="x", email=f"{name}@example.com")
                      for i, name in enumerate(("laptop-a", "laptop-b"))]
        self.a, self.b = (self.login(user, f"device-{i}") for i, user in enumerate(self.users))

    def login(self, user, device):
        client = APIClient()   # real JWT, so the ownership middleware runs exactly as in production
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}", HTTP_X_DEVICE_ID=device)
        return client

    def upload(self, client, number=1, name="B2B_082026_33AFHPM6103Q1Z8_GSTR2A.csv"):
        stream = BytesIO(HEADER + ROW % number)
        stream.name = name
        response = client.post("/api/gst-tally/import/", {"file": stream, "return_type": "GSTR2A"}, format="multipart")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["id"]

    def test_same_company_file_gives_each_user_an_own_previewable_batch(self):
        first, second = self.upload(self.a), self.upload(self.b)
        self.assertNotEqual(first, second)
        for client, pk, user in ((self.a, first, self.users[0]), (self.b, second, self.users[1])):
            self.assertEqual(GSTImportBatch.objects.get(pk=pk).uploaded_by, user)
            self.assertEqual(client.get(f"/api/gst-tally/batches/{pk}/preview/").status_code, 200)
            self.assertEqual(GSTInvoice.objects.filter(import_batch_id=pk, processing_state="PENDING").count(), 1)

    def test_another_users_batch_is_never_readable_listed_or_changed(self):
        first, second = self.upload(self.a), self.upload(self.b)
        for path in (f"batches/{first}/", f"batches/{first}/preview/", f"import-batches/{first}/parties/",
                     f"import-batches/{first}/company/", f"import-batches/{first}/tally-vouchers/preview/"):
            self.assertEqual(self.b.get("/api/gst-tally/" + path).status_code, 404, path)
        listed = self.b.get("/api/gst-tally/batches/").json()
        self.assertEqual([row["id"] for row in listed], [second])
        self.assertEqual(self.b.get(f"/api/gst/sandbox/status/?batch_id={first}").status_code, 404)

    def test_the_owner_still_continues_the_same_open_session(self):
        first = self.upload(self.a)
        self.upload(self.b)
        self.assertEqual(self.upload(self.a, number=2, name="B2B_082026_33AFHPM6103Q1Z8_GSTR2A_more.csv"), first)
        self.assertEqual(GSTInvoice.objects.filter(import_batch_id=first, processing_state="PENDING").count(), 2)

    def test_second_file_of_the_other_user_never_lands_in_the_first_users_batch(self):
        first = self.upload(self.a)
        second = self.upload(self.b, number=7)
        self.assertEqual(set(GSTInvoice.objects.filter(import_batch_id=first).values_list("invoice_no", flat=True)), {"INV-1"})
        self.assertEqual(set(GSTInvoice.objects.filter(import_batch_id=second).values_list("invoice_no", flat=True)), {"INV-7"})
