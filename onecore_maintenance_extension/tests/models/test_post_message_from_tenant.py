"""Tests for post_message_from_tenant: a Mina sidor message with images.

OneCore's work-order service calls
execute_kw('maintenance.request', 'post_message_from_tenant',
[[id], body, files]) with files = [{name, datas (base64 str), mimetype}] and
expects the new message id back. Every test calls the method with plain str
base64, exactly as core sends it.
"""

import base64
import io

from PIL import Image

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from ..utils.test_utils import (
    create_external_contractor_user,
    create_maintenance_team,
    create_tenant,
)
from .test_customer_message_indicator import CustomerMessageCase
from ...models.constants import CUSTOMER_MESSAGE_TYPE


def _image_bytes(fmt):
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), (200, 30, 30)).save(buffer, format=fmt)
    return buffer.getvalue()


JPEG_BYTES = _image_bytes("JPEG")
PNG_BYTES = _image_bytes("PNG")
HEIC_BYTES = b"\x00\x00\x00\x18ftypheic" + b"\x00\x01\x02\x03" * 16


def _b64(raw):
    return base64.b64encode(raw).decode("ascii")


def _file(name, raw, mimetype):
    return {"name": name, "datas": _b64(raw), "mimetype": mimetype}


@tagged("onecore")
class TestPostMessageFromTenant(CustomerMessageCase):
    def _call(self, body, files, user=None):
        return self.request.with_user(user or self.mimer_user).post_message_from_tenant(
            body, files
        )

    def _attachments(self):
        return self.env["ir.attachment"].search(
            [
                ("res_model", "=", "maintenance.request"),
                ("res_id", "=", self.request.id),
            ]
        )

    def _messages(self, message_type=None):
        domain = [
            ("model", "=", "maintenance.request"),
            ("res_id", "=", self.request.id),
        ]
        if message_type:
            domain.append(("message_type", "=", message_type))
        return self.env["mail.message"].search(domain)

    def _assert_nothing_saved(self):
        self.assertEqual(len(self._attachments()), 0)
        self.assertEqual(len(self._messages(CUSTOMER_MESSAGE_TYPE)), 0)

    # Success path

    def test_text_and_jpeg_post_a_from_tenant_message(self):
        message_id = self._call(
            "Kranen droppar<br>Se bild",
            [_file("kran.jpg", JPEG_BYTES, "image/jpeg")],
        )
        self.assertIsInstance(message_id, int)
        message = self.env["mail.message"].browse(message_id)
        self.assertEqual(message.message_type, "from_tenant")
        self.assertEqual(message.model, "maintenance.request")
        self.assertEqual(message.res_id, self.request.id)
        self.assertIn("Kranen droppar<br>Se bild", str(message.body))
        self.assertNotIn("&lt;br&gt;", str(message.body))

    def test_jpeg_becomes_one_attachment_on_the_message(self):
        message_id = self._call(
            "Kranen droppar<br>Se bild",
            [_file("kran.jpg", JPEG_BYTES, "image/jpeg")],
        )
        attachments = self.env["mail.message"].browse(message_id).attachment_ids
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments.mimetype, "image/jpeg")
        self.assertEqual(attachments.res_model, "maintenance.request")
        self.assertEqual(attachments.res_id, self.request.id)
        self.assertEqual(attachments.name, "kran.jpg")

    def test_png_and_heic_keep_the_mimetype_as_sent(self):
        message_id = self._call(
            "Två bilder",
            [
                _file("golv.png", PNG_BYTES, "image/png"),
                _file("vagg.heic", HEIC_BYTES, "image/heic"),
            ],
        )
        attachments = self.env["mail.message"].browse(message_id).attachment_ids
        by_name = {a.name: a.mimetype for a in attachments}
        self.assertEqual(by_name, {"golv.png": "image/png", "vagg.heic": "image/heic"})

    def test_heic_raw_equals_the_bytes_sent(self):
        message_id = self._call(
            "Bild", [_file("vagg.heic", HEIC_BYTES, "image/heic")]
        )
        attachment = self.env["mail.message"].browse(message_id).attachment_ids
        self.assertEqual(len(attachment), 1)
        self.assertEqual(attachment.raw, HEIC_BYTES)

    def test_empty_body_with_a_file_posts(self):
        message_id = self._call("", [_file("kran.jpg", JPEG_BYTES, "image/jpeg")])
        message = self.env["mail.message"].browse(message_id)
        self.assertEqual(message.message_type, "from_tenant")
        self.assertEqual(len(message.attachment_ids), 1)

    # Refusals: nothing is saved

    def _assert_refused(self, body, files, expected_text):
        # assertRaises(UserError) lets a TypeError/KeyError through as an
        # error, so this fails on a non-UserError too.
        with self.assertRaises(UserError) as caught:
            self._call(body, files)
        error = str(caught.exception)
        self.assertIn(f"od-{self.request.id}", error)
        self.assertIn(expected_text, error)
        self._assert_nothing_saved()
        return error

    def test_invalid_base64_in_second_file_saves_nothing(self):
        files = [
            _file("kran.jpg", JPEG_BYTES, "image/jpeg"),
            {"name": "trasig.png", "datas": "not*base64!", "mimetype": "image/png"},
        ]
        error = self._assert_refused("Kranen droppar", files, "inte giltig base64")
        self.assertIn("trasig.png", error)

    def test_base64_that_only_decodes_leniently_is_refused(self):
        # Each of these decodes to garbage bytes without validate=True.
        for datas in ("==", "AAAA*", "data:image/jpeg;base64," + _b64(JPEG_BYTES)):
            with self.subTest(datas=datas[:30]):
                self._assert_refused(
                    "Bild",
                    [{"name": "kran.jpg", "datas": datas, "mimetype": "image/jpeg"}],
                    "inte giltig base64",
                )

    def test_bad_shapes_raise_user_error(self):
        valid_file = _file("kran.jpg", JPEG_BYTES, "image/jpeg")
        incomplete = "saknar namn, innehåll eller filtyp"
        cases = {
            "files is a str": ("Hej", "x", "har fel format"),
            "files is None": ("Hej", None, "har fel format"),
            "file is not a dict": ("Hej", ["kran.jpg"], incomplete),
            "file without datas": ("Hej", [{"name": "a.jpg"}], incomplete),
            "empty datas": (
                "Hej",
                [{"name": "a.jpg", "datas": "", "mimetype": "image/jpeg"}],
                incomplete,
            ),
            "datas is an int": (
                "Hej",
                [{"name": "a.jpg", "datas": 123, "mimetype": "image/jpeg"}],
                incomplete,
            ),
            "file without name": (
                "Hej",
                [{"datas": valid_file["datas"], "mimetype": "image/jpeg"}],
                incomplete,
            ),
            "file without mimetype": (
                "Hej",
                [{"name": "a.jpg", "datas": valid_file["datas"]}],
                incomplete,
            ),
            "body is None": (None, [valid_file], "saknar text i rätt format"),
        }
        for label, (body, files, expected_text) in cases.items():
            with self.subTest(label):
                self._assert_refused(body, files, expected_text)

    def test_empty_body_and_no_files_is_refused(self):
        self._assert_refused("", [], "är tomt")

    def test_contractor_on_another_team_is_refused(self):
        outsider = create_external_contractor_user(self.env)
        create_maintenance_team(self.env, member_ids=[(4, outsider.id)])
        with self.assertRaises(AccessError):
            self._call(
                "Hej", [_file("kran.jpg", JPEG_BYTES, "image/jpeg")], user=outsider
            )
        self._assert_nothing_saved()

    def test_access_is_checked_before_the_payload(self):
        outsider = create_external_contractor_user(self.env)
        create_maintenance_team(self.env, member_ids=[(4, outsider.id)])
        with self.assertRaises(AccessError):
            self._call("Hej", "x", user=outsider)

    # Parity with the text-only message_post path

    def test_sets_last_customer_message_at(self):
        message_id = self._call(
            "Kranen droppar", [_file("kran.jpg", JPEG_BYTES, "image/jpeg")]
        )
        message = self.env["mail.message"].browse(message_id)
        self.assertEqual(self.request.last_customer_message_at, message.date)

    def test_names_the_tenant_and_keeps_the_integration_author(self):
        self.request.tenant_id = create_tenant(self.env, name="Anna Andersson")
        message_id = self._call(
            "Kranen droppar", [_file("kran.jpg", JPEG_BYTES, "image/jpeg")]
        )
        message = self.env["mail.message"].browse(message_id)
        self.assertEqual(message.onecore_from_tenant_name, "Anna Andersson")
        self.assertEqual(message.author_id, self.mimer_user.partner_id)

    def test_adds_exactly_one_message(self):
        before = len(self._messages())
        self._call("Kranen droppar", [_file("kran.jpg", JPEG_BYTES, "image/jpeg")])
        self.assertEqual(len(self._messages()), before + 1)
