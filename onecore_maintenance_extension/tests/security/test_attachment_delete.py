import base64

from odoo import api
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import HttpCase, TransactionCase

from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
)


CONTRACTOR_GROUP = "onecore_maintenance_extension.group_external_contractor"


def _unlink_error(*requests):
    ids = ", ".join(f"od-{i}" for i in sorted({r.id for r in requests}))
    return (
        f"Du kan inte ta bort bilagor på ärende {ids}. "
        "Be en handläggare att ta bort bilagan."
    )


def _write_error(*requests):
    ids = ", ".join(f"od-{i}" for i in sorted({r.id for r in requests}))
    return (
        f"Du kan inte flytta eller ersätta bilagor på ärende {ids}. "
        "Be en handläggare om hjälp."
    )


@tagged("onecore")
class TestAttachmentDelete(TransactionCase):
    def setUp(self):
        super().setUp()
        self.contractor = create_external_contractor_user(self.env)
        self.team = create_maintenance_team(
            self.env, member_ids=[(4, self.contractor.id)]
        )
        self.other_team = create_maintenance_team(self.env)
        self.request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )
        self.second_request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )
        self.other_request = create_maintenance_request(
            self.env, maintenance_team_id=self.other_team.id
        )
        self.handlaggare = create_internal_user(self.env)
        self.attachment = self._attach(self.env, self.request)

    def _attach(self, env, request, name="photo.png"):
        return env["ir.attachment"].create(
            {
                "name": name,
                "raw": b"image-bytes",
                "res_model": "maintenance.request",
                "res_id": request.id,
            }
        )

    def _pending(self, user, name="pending.png"):
        return (
            self.env["ir.attachment"]
            .with_user(user)
            .create(
                {
                    "name": name,
                    "raw": b"pending-bytes",
                    "res_model": "mail.compose.message",
                    "res_id": 0,
                }
            )
        )

    def _post_with_attachment(self, user):
        """Post a comment with one composer file, as the chatter does."""
        pending = self._pending(user)
        message = self.request.with_user(user).message_post(
            body="Bild från platsen",
            message_type="comment",
            attachment_ids=[pending.id],
        )
        return message, pending

    # Contractor: deleting is refused

    def test_contractor_unlink_on_team_request_is_refused(self):
        with self.assertRaises(UserError) as cm:
            self.attachment.with_user(self.contractor).unlink()
        self.assertEqual(str(cm.exception), _unlink_error(self.request))
        self.assertTrue(self.attachment.exists())

    def test_contractor_unlink_of_own_upload_is_refused(self):
        attachment = self._attach(self.env(user=self.contractor), self.request)
        self.assertEqual(attachment.create_uid, self.contractor)
        with self.assertRaises(UserError) as cm:
            attachment.unlink()
        self.assertEqual(str(cm.exception), _unlink_error(self.request))
        self.assertTrue(attachment.exists())

    def test_contractor_message_update_without_attachments_is_refused(self):
        # /mail/message/update_content passes the message in sudo, the thread
        # as the user.
        message, attachment = self._post_with_attachment(self.contractor)
        with self.assertRaises(UserError) as cm:
            self.request.with_user(self.contractor)._message_update_content(
                message.with_user(self.contractor).sudo(), body="", attachment_ids=[]
            )
        self.assertEqual(str(cm.exception), _unlink_error(self.request))
        self.assertTrue(attachment.exists())
        self.assertEqual(message.attachment_ids, attachment)

    def test_contractor_controller_delete_is_refused(self):
        message, attachment = self._post_with_attachment(self.contractor)
        as_contractor = attachment.with_user(self.contractor)
        self.assertTrue(as_contractor._has_attachments_ownership([None]))
        with self.assertRaises(UserError) as cm:
            as_contractor.sudo()._delete_and_notify(message)
        self.assertEqual(str(cm.exception), _unlink_error(self.request))
        self.assertTrue(attachment.exists())
        self.assertEqual(message.attachment_ids, attachment)

    def test_contractor_mixed_batch_is_refused_whole(self):
        pending = self._pending(self.contractor)
        batch = (self.attachment | pending).with_user(self.contractor)
        with self.assertRaises(UserError) as cm:
            batch.unlink()
        self.assertEqual(str(cm.exception), _unlink_error(self.request))
        self.assertTrue(self.attachment.exists())
        self.assertTrue(pending.exists())

    def test_contractor_unlink_on_several_requests_names_each_once(self):
        second = self._attach(self.env, self.second_request)
        extra = self._attach(self.env, self.request, name="extra.png")
        batch = (second | self.attachment | extra).with_user(self.contractor)
        with self.assertRaises(UserError) as cm:
            batch.unlink()
        self.assertEqual(
            str(cm.exception), _unlink_error(self.request, self.second_request)
        )
        self.assertTrue(second.exists())
        self.assertTrue(self.attachment.exists())
        self.assertTrue(extra.exists())

    def test_contractor_unlink_on_other_team_request_is_access_error(self):
        attachment = self._attach(self.env, self.other_request)
        with self.assertRaises(AccessError) as cm:
            attachment.with_user(self.contractor).unlink()
        self.assertNotIn(f"od-{self.other_request.id}", str(cm.exception))
        self.assertTrue(attachment.exists())

    # Contractor: adding files and composer files still work

    def test_contractor_post_with_attachment_moves_it_to_request(self):
        message, attachment = self._post_with_attachment(self.contractor)
        self.assertEqual(attachment.res_model, "maintenance.request")
        self.assertEqual(attachment.res_id, self.request.id)
        self.assertEqual(message.attachment_ids, attachment)

    def test_contractor_can_create_attachment_on_request(self):
        attachment = self._attach(
            self.env(user=self.contractor), self.request, name="new.png"
        )
        self.assertEqual(attachment.res_model, "maintenance.request")
        self.assertEqual(attachment.res_id, self.request.id)
        self.assertEqual(attachment.sudo().raw, b"image-bytes")

    def test_contractor_can_unlink_own_pending_composer_attachment(self):
        pending = self._pending(self.contractor)
        pending.unlink()
        self.assertFalse(pending.exists())

    # Handläggare and root delete as before

    def test_handlaggare_unlink_deletes(self):
        self.attachment.with_user(self.handlaggare).unlink()
        self.assertFalse(self.attachment.exists())

    def test_handlaggare_message_update_removes_attachments(self):
        message, attachment = self._post_with_attachment(self.handlaggare)
        self.request.with_user(self.handlaggare)._message_update_content(
            message.with_user(self.handlaggare).sudo(), body="", attachment_ids=[]
        )
        self.assertFalse(attachment.exists())

    def test_unlink_without_a_user_deletes(self):
        # Server code can work on files before anyone is logged in.
        self.env.flush_all()
        env = api.Environment(self.env.cr, None, {}, su=True)
        env["ir.attachment"].browse(self.attachment.id).unlink()
        self.assertFalse(self.attachment.exists())

    def test_root_unlink_deletes(self):
        self.attachment.unlink()
        self.assertFalse(self.attachment.exists())

    # Contractor: moving or replacing is refused, other edits are allowed

    def test_contractor_move_to_other_request_is_refused(self):
        with self.assertRaises(UserError) as cm:
            self.attachment.with_user(self.contractor).write(
                {"res_id": self.second_request.id}
            )
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(self.attachment.res_model, "maintenance.request")
        self.assertEqual(self.attachment.res_id, self.request.id)

    def test_contractor_move_to_own_partner_is_refused(self):
        with self.assertRaises(UserError) as cm:
            self.attachment.with_user(self.contractor).write(
                {
                    "res_model": "res.partner",
                    "res_id": self.contractor.partner_id.id,
                }
            )
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(self.attachment.res_model, "maintenance.request")
        self.assertEqual(self.attachment.res_id, self.request.id)

    def test_contractor_move_to_composer_is_refused(self):
        # A composer file is removable, so moving one there would open a way
        # around the delete guard.
        attachment = self._attach(self.env(user=self.contractor), self.request)
        with self.assertRaises(UserError) as cm:
            attachment.write({"res_model": "mail.compose.message", "res_id": 0})
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(attachment.res_model, "maintenance.request")
        self.assertEqual(attachment.res_id, self.request.id)

    def test_contractor_hide_behind_res_field_is_refused(self):
        # A file with res_field set drops out of the ärende's attachment list.
        attachment = self._attach(self.env(user=self.contractor), self.request)
        with self.assertRaises(UserError) as cm:
            attachment.write({"res_field": "description"})
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertFalse(attachment.sudo().res_field)

    def test_contractor_turn_into_url_is_refused(self):
        # A file turned into a url attachment can no longer be opened.
        attachment = self._attach(self.env(user=self.contractor), self.request)
        with self.assertRaises(UserError) as cm:
            attachment.write({"type": "url"})
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(attachment.type, "binary")

    def test_contractor_write_unchanged_res_field_and_type_is_allowed(self):
        self.attachment.with_user(self.contractor).write(
            {"res_field": False, "type": "binary", "name": "unchanged.png"}
        )
        self.assertEqual(self.attachment.name, "unchanged.png")

    def test_contractor_replace_content_is_refused(self):
        with self.assertRaises(UserError) as cm:
            self.attachment.with_user(self.contractor).write({"raw": b"other"})
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(self.attachment.raw, b"image-bytes")

    def test_contractor_replace_datas_is_refused(self):
        with self.assertRaises(UserError) as cm:
            self.attachment.with_user(self.contractor).write(
                {"datas": base64.b64encode(b"other")}
            )
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(self.attachment.raw, b"image-bytes")

    def test_contractor_rename_is_allowed(self):
        self.attachment.with_user(self.contractor).write({"name": "renamed.png"})
        self.assertEqual(self.attachment.name, "renamed.png")

    def test_contractor_write_same_res_model_and_res_id_is_allowed(self):
        self.attachment.with_user(self.contractor).write(
            {
                "res_model": "maintenance.request",
                "res_id": self.request.id,
                "name": "same-place.png",
            }
        )
        self.assertEqual(self.attachment.res_id, self.request.id)
        self.assertEqual(self.attachment.name, "same-place.png")

    def test_handlaggare_move_is_allowed(self):
        self.attachment.with_user(self.handlaggare).write(
            {"res_id": self.second_request.id}
        )
        self.assertEqual(self.attachment.res_id, self.second_request.id)

    # Contractor: the link key and file type of an ärende file

    def test_contractor_rewrite_access_token_is_refused(self):
        # Images inside a message body are served through the token.
        self.attachment.generate_access_token()
        token = self.attachment.access_token
        with self.assertRaises(UserError) as cm:
            self.attachment.with_user(self.contractor).write({"access_token": "x"})
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(self.attachment.access_token, token)

    def test_contractor_can_generate_a_first_access_token(self):
        attachment = self._attach(self.env(user=self.contractor), self.request)
        attachment.generate_access_token()
        self.assertTrue(attachment.sudo().access_token)

    def test_contractor_change_mimetype_is_refused(self):
        mimetype = self.attachment.mimetype
        with self.assertRaises(UserError) as cm:
            self.attachment.with_user(self.contractor).write(
                {"mimetype": "application/zip"}
            )
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(self.attachment.mimetype, mimetype)

    # Files shown on an ärende message without belonging to the ärende record

    def _done_activity_file(self, user):
        """Complete an activity with a file, which Odoo moves to the log
        message."""
        activity = self.request.with_user(user).activity_schedule(
            "mail.mail_activity_data_todo", user_id=user.id
        )
        attachment = (
            self.env["ir.attachment"]
            .with_user(user)
            .create(
                {
                    "name": "activity.png",
                    "raw": b"activity-bytes",
                    "res_model": "mail.activity",
                    "res_id": activity.id,
                }
            )
        )
        activity.with_user(user).action_feedback(
            feedback="Klart", attachment_ids=attachment.ids
        )
        attachment = attachment.sudo()
        message = self.env["mail.message"].search(
            [("attachment_ids", "in", attachment.ids)]
        )
        self.assertEqual(attachment.res_model, "mail.message")
        self.assertEqual(message.res_id, self.request.id)
        return message, attachment

    def test_contractor_unlink_of_activity_file_is_refused(self):
        _message, attachment = self._done_activity_file(self.handlaggare)
        with self.assertRaises(UserError) as cm:
            attachment.with_user(self.contractor).sudo(False).unlink()
        self.assertEqual(str(cm.exception), _unlink_error(self.request))
        self.assertTrue(attachment.exists())

    def test_contractor_unlink_of_message_with_activity_file_is_refused(self):
        message, attachment = self._done_activity_file(self.handlaggare)
        with self.assertRaises(UserError) as cm:
            message.with_user(self.contractor).sudo(False).unlink()
        self.assertEqual(str(cm.exception), _unlink_error(self.request))
        self.assertTrue(attachment.exists())

    def test_contractor_detach_of_activity_file_is_refused(self):
        message, attachment = self._done_activity_file(self.handlaggare)
        for command in ([(3, attachment.id)], [(5, 0, 0)], [(6, 0, [])]):
            with self.subTest(command=command):
                with self.assertRaises(UserError) as cm, self.env.cr.savepoint():
                    message.with_user(self.contractor).sudo(False).write(
                        {"attachment_ids": command}
                    )
                self.assertEqual(str(cm.exception), _unlink_error(self.request))
                message.invalidate_recordset(["attachment_ids"])
                self.assertEqual(message.attachment_ids, attachment)

    def test_contractor_replace_activity_file_is_refused(self):
        _message, attachment = self._done_activity_file(self.handlaggare)
        with self.assertRaises(UserError) as cm:
            attachment.with_user(self.contractor).sudo(False).write({"raw": b"x"})
        self.assertEqual(str(cm.exception), _write_error(self.request))
        self.assertEqual(attachment.raw, b"activity-bytes")

    def test_contractor_can_complete_own_activity_with_file(self):
        message, attachment = self._done_activity_file(self.contractor)
        self.assertEqual(message.attachment_ids, attachment)

    def test_handlaggare_can_detach_and_delete_activity_file(self):
        message, attachment = self._done_activity_file(self.handlaggare)
        message.with_user(self.handlaggare).sudo().write(
            {"attachment_ids": [(3, attachment.id)]}
        )
        attachment.with_user(self.handlaggare).sudo(False).unlink()
        self.assertFalse(attachment.exists())

    def _own_user_file(self):
        return (
            self.env["ir.attachment"]
            .with_user(self.contractor)
            .create(
                {
                    "name": "own.png",
                    "raw": b"own-bytes",
                    "res_model": "res.users",
                    "res_id": self.contractor.id,
                }
            )
        )

    def test_contractor_unlink_of_other_file_posted_on_request_is_refused(self):
        attachment = self._own_user_file()
        self.request.with_user(self.contractor).message_post(
            body="Bild", message_type="comment", attachment_ids=attachment.ids
        )
        with self.assertRaises(UserError) as cm:
            attachment.unlink()
        self.assertEqual(str(cm.exception), _unlink_error(self.request))
        self.assertTrue(attachment.sudo().exists())

    def test_contractor_can_unlink_own_file_that_is_not_on_a_request(self):
        attachment = self._own_user_file()
        attachment.unlink()
        self.assertFalse(attachment.exists())

    def test_contractor_can_add_a_file_to_own_message(self):
        message = self.request.with_user(self.contractor).message_post(
            body="Text", message_type="comment"
        )
        pending = self._pending(self.contractor)
        self.request.with_user(self.contractor)._message_update_content(
            message.sudo(), body="Text", attachment_ids=pending.ids
        )
        self.assertEqual(message.sudo().attachment_ids, pending)


@tagged("onecore", "post_install", "-at_install")
class TestContractorSessionGroups(HttpCase):
    """The browser gets the contractor flag with the session, without asking."""

    def _session_groups(self, user):
        self.authenticate(user.login, user.login)
        return self.make_jsonrpc_request("/web/session/get_session_info", {})["groups"]

    def test_session_info_flags_contractor(self):
        contractor = create_external_contractor_user(self.env)
        contractor.password = contractor.login
        self.assertIs(self._session_groups(contractor)[CONTRACTOR_GROUP], True)

    def test_session_info_does_not_flag_handlaggare(self):
        handlaggare = create_internal_user(self.env)
        handlaggare.password = handlaggare.login
        self.assertIs(self._session_groups(handlaggare)[CONTRACTOR_GROUP], False)
