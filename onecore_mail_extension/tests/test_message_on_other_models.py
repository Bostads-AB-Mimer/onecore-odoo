from unittest.mock import ANY, patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.onecore_maintenance_extension.tests.utils.test_utils import (
    create_internal_user,
    create_maintenance_request,
)

TENANT_MESSAGE_ONLY_ON_REQUEST = (
    "Meddelanden till hyresgäst kan bara skickas från ett ärende."
)


@tagged("onecore", "post_install", "-at_install")
class TestMessageOnOtherModels(TransactionCase):
    """mail.message.create is overridden for every model, so it must cope with
    messages that are not on an ärende."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = create_internal_user(cls.env)
        cls.user.group_ids = [(4, cls.env.ref("base.group_partner_manager").id)]
        cls.partner = cls.env["res.partner"].create({"name": "Annan post"})
        cls.request = create_maintenance_request(cls.env, hidden_from_my_pages=False)
        cls.Message = cls.env["mail.message"].with_user(cls.user)

    def test_message_without_type_on_another_model_is_a_comment(self):
        message = self.Message.create(
            {"model": "res.partner", "res_id": self.partner.id, "body": "x"}
        )

        self.assertEqual(message.message_type, "comment")
        self.assertEqual(message.res_id, self.partner.id)

    def test_message_without_type_or_model_is_created(self):
        message = self.Message.create({"body": "x"})

        self.assertTrue(message.exists())
        self.assertEqual(message.message_type, "comment")

    def test_tenant_sms_on_another_model_is_refused_before_calling_core(self):
        with patch.object(type(self.Message), "get_core_api") as get_core_api:
            with self.assertRaises(UserError) as error:
                self.Message.create(
                    {
                        "model": "res.partner",
                        "res_id": self.partner.id,
                        "body": "x",
                        "message_type": "tenant_sms",
                    }
                )

        self.assertEqual(str(error.exception), TENANT_MESSAGE_ONLY_ON_REQUEST)
        get_core_api.assert_not_called()

    def test_my_pages_message_on_another_model_is_refused_and_not_logged(self):
        with patch.object(
            type(self.Message), "_log_my_pages_message", autospec=True
        ) as log_mock:
            with self.assertRaises(UserError) as error:
                self.Message.create(
                    {
                        "model": "res.partner",
                        "res_id": self.partner.id,
                        "body": "x",
                        "message_type": "tenant_my_pages",
                    }
                )

        self.assertEqual(str(error.exception), TENANT_MESSAGE_ONLY_ON_REQUEST)
        log_mock.assert_not_called()

    def test_my_pages_message_without_body_is_logged_with_empty_text(self):
        with patch.object(
            type(self.Message), "_log_my_pages_message", autospec=True
        ) as log_mock:
            message = self.Message.create(
                {
                    "model": "maintenance.request",
                    "res_id": self.request.id,
                    "message_type": "tenant_my_pages",
                }
            )

        self.assertEqual(message.message_type, "tenant_my_pages")
        log_mock.assert_called_once_with(
            ANY, f"od-{self.request.id}", ANY, "", self.user.name
        )
