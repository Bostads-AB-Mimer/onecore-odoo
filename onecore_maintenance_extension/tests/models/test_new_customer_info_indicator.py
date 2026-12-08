"""Tests for the "Ny kund" notification (MIM-1844).

MIM-1960 split the channels: a Mina-sidor tenant message is now
"Meddelande från kund" (see test_customer_message_indicator.py). "Ny kund"
means exactly what the name says: recently_added_tenant, the tenant was
back-filled from the OneCore API onto a request that had none. There is no
timestamp — the signal *is* the flag, so acknowledging it just clears it.

Both audiences see it. Acknowledgement is shared and first-click-wins, the
same rule as "Meddelande från kund" (906947cd): the first person to click,
from Mimer or from an external contractor, clears it for everyone.

The file also covers the hover text on the "Viktig kundinfo" badge.
"""
from lxml import etree

from odoo.tests.common import TransactionCase
from odoo.tests import tagged
from odoo.tools import file_open

from ..utils.test_utils import (
    create_internal_user,
    create_external_contractor_user,
    create_maintenance_request,
)


def _get_or_create_mimer_user(env):
    """The integration account Mina sidor posts tenant communications as."""
    user = env["res.users"].sudo().search([("login", "=", "odoo@mimer.nu")], limit=1)
    if not user:
        user = env["res.users"].sudo().create(
            {
                "name": "Mimer Integration",
                "login": "odoo@mimer.nu",
                # message_post() creates a mail.message tied to the request,
                # which requires write access on maintenance.request. Mirror the
                # internal-handler groups so the record rule lets the post
                # through (base.group_user alone fails the team record rule).
                "group_ids": [
                    (
                        6,
                        0,
                        [
                            env.ref("base.group_user").id,
                            env.ref("maintenance.group_equipment_manager").id,
                        ],
                    )
                ],
            }
        )
    return user


def _post_customer_info(
    request, mimer_user, recipient, body="Ny info från hyresgäst", is_read=False
):
    """Post a message authored by odoo@mimer.nu that generates an inbox
    notification, as Mina sidor does."""
    message = request.with_user(mimer_user).message_post(
        body=body, message_type="comment", subtype_xmlid="mail.mt_comment"
    )
    request.env["mail.notification"].sudo().create(
        {
            "mail_message_id": message.id,
            "res_partner_id": recipient.partner_id.id,
            "notification_type": "inbox",
            "is_read": is_read,
        }
    )
    return message


@tagged("onecore")
class TestHasUnreadNewCustomerInfo(TransactionCase):
    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)
        self.mimer_user = _get_or_create_mimer_user(self.env)
        # The external-contractor record rule (security/maintenance.xml) only
        # grants access to requests on the contractor's own team, same as
        # test_dialog_indicator.py.
        self.team = self.env["maintenance.team"].create({"name": "Test Team"})
        self.team.write({"member_ids": [(4, self.external_user.id)]})
        self.request = create_maintenance_request(
            self.env, maintenance_team_id=self.team.id
        )

    def _refresh(self, user):
        record = self.request.with_user(user)
        record.invalidate_recordset(["has_unread_new_customer_info"])
        return record

    def test_tenant_message_does_not_raise_ny_kundinfo(self):
        # MIM-1960 split the channels: a Mina-sidor message is
        # "Meddelande från kund", not "Ny kundinfo". "Ny kundinfo ska röra att
        # kundinformation uppdateras."
        _post_customer_info(self.request, self.mimer_user, self.internal_user)
        self.assertFalse(self._refresh(self.internal_user).has_unread_new_customer_info)
        self.assertFalse(self._refresh(self.external_user).has_unread_new_customer_info)

    def test_ack_clears_the_recently_added_tenant_flag(self):
        self.request.recently_added_tenant = True
        self.request.with_user(
            self.internal_user
        ).action_acknowledge_new_customer_info()
        self.assertFalse(self.request.recently_added_tenant)
        self.assertFalse(self._refresh(self.internal_user).has_unread_new_customer_info)

    def test_external_contractor_sees_recently_added_tenant(self):
        # A newly attached tenant is actionable for the contractor too — it is
        # who they can now contact about the ärende.
        self.request.recently_added_tenant = True
        self.assertTrue(self._refresh(self.external_user).has_unread_new_customer_info)

    def test_external_ack_clears_the_flag_for_mimer(self):
        # Shared, first-click-wins across audiences: the contractor clicking
        # "Markera ny kund som läst" silences it for Mimer as well.
        self.request.recently_added_tenant = True
        self.request.with_user(
            self.external_user
        ).action_acknowledge_new_customer_info()
        self.assertFalse(self.request.recently_added_tenant)
        self.assertFalse(self._refresh(self.internal_user).has_unread_new_customer_info)

    def test_internal_ack_clears_the_flag_for_external(self):
        # The mirror of the above — whoever is first clears it for both sides.
        self.request.recently_added_tenant = True
        self.request.with_user(
            self.internal_user
        ).action_acknowledge_new_customer_info()
        self.assertFalse(self.request.recently_added_tenant)
        self.assertFalse(self._refresh(self.external_user).has_unread_new_customer_info)

    def test_second_ack_is_a_no_op(self):
        # The `if self.recently_added_tenant` guard: acking an already-cleared
        # request must not raise, whichever side clicks second.
        self.request.recently_added_tenant = True
        self.request.with_user(
            self.internal_user
        ).action_acknowledge_new_customer_info()
        self.request.with_user(
            self.external_user
        ).action_acknowledge_new_customer_info()
        self.assertFalse(self.request.recently_added_tenant)

    def test_no_customer_message_means_no_unread(self):
        self.assertFalse(self._refresh(self.internal_user).has_unread_new_customer_info)

    def test_recently_added_tenant_raises_flag(self):
        self.request.recently_added_tenant = True
        self.assertTrue(self._refresh(self.internal_user).has_unread_new_customer_info)


@tagged("onecore")
class TestRecentlyAddedTenantFormVisibility(TransactionCase):
    """The "Ny hyresgäst, ärendet är uppdaterat" marker on the shared request
    form must stay in step with _compute_has_unread_new_customer_info: both
    audiences see the badge, so both see the marker. There is only one request
    form view and external contractors use it too, so what this pins down is
    the *absence* of a group guard on the marker.
    """

    MARKER = "Ny hyresgäst, ärendet är uppdaterat"

    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)

    def _form_arch(self, user):
        return (
            self.env["maintenance.request"]
            .with_user(user)
            .get_view(view_type="form")["arch"]
        )

    def test_internal_user_gets_the_marker(self):
        self.assertIn(self.MARKER, self._form_arch(self.internal_user))

    def test_external_contractor_gets_the_marker(self):
        self.assertIn(self.MARKER, self._form_arch(self.external_user))


@tagged("onecore")
class TestSpecialAttentionTooltip(TransactionCase):
    """Hovering the "Viktig kundinfo" badge, on the ärende form and on the
    kanban card, says what the flag asks of whoever visits the tenant. Both
    places also carry the same text as a line of its own, for screens without
    hover, shown under the same condition as the badge.
    """

    TEXT = "Åk aldrig ensam till kund. Ta alltid med dig en kollega vid hembesök."

    def setUp(self):
        super().setUp()
        self.internal_user = create_internal_user(self.env)
        self.external_user = create_external_contractor_user(self.env)

    HINT_XPATH = (
        "//*[contains(concat(' ', normalize-space(@class), ' '), ' mimer-touch-hint ')]"
    )

    def _form_arch(self, user):
        arch = (
            self.env["maintenance.request"]
            .with_user(user)
            .get_view(view_type="form")["arch"]
        )
        return etree.fromstring(arch)

    def _card_template(self):
        with file_open(
            "onecore_maintenance_extension/static/src/views/maintenance_request_item.xml",
            "rb",
        ) as source:
            return etree.parse(source)

    def _hints(self, tree, condition_attribute):
        """The text and display condition of each visible line in the tree."""
        return [
            (" ".join("".join(hint.itertext()).split()), hint.get(condition_attribute))
            for hint in tree.xpath(self.HINT_XPATH)
        ]

    def _form_badge_titles(self, user):
        badges = self._form_arch(user).xpath(
            "//div[span[normalize-space()='Viktig kundinfo']]"
        )
        return [badge.get("title") for badge in badges]

    def test_internal_user_gets_the_tooltip_on_the_form_badge(self):
        self.assertEqual(self._form_badge_titles(self.internal_user), [self.TEXT])

    def test_external_contractor_gets_the_tooltip_on_the_form_badge(self):
        self.assertEqual(self._form_badge_titles(self.external_user), [self.TEXT])

    def test_card_template_badge_has_the_tooltip(self):
        badges = self._card_template().xpath(
            "//span[normalize-space()='Viktig kundinfo']"
        )
        self.assertEqual([badge.get("title") for badge in badges], [self.TEXT])

    def test_internal_user_gets_the_visible_line_on_the_form(self):
        self.assertEqual(
            self._hints(self._form_arch(self.internal_user), "invisible"),
            [(self.TEXT, "not special_attention")],
        )

    def test_external_contractor_gets_the_visible_line_on_the_form(self):
        self.assertEqual(
            self._hints(self._form_arch(self.external_user), "invisible"),
            [(self.TEXT, "not special_attention")],
        )

    def test_card_template_has_the_visible_line(self):
        self.assertEqual(
            self._hints(self._card_template(), "t-if"),
            [(self.TEXT, "record.special_attention.raw_value")],
        )
