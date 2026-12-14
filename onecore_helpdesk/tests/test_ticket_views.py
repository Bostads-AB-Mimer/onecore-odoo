from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged("onecore", "post_install", "-at_install")
class TestItTicketViews(TransactionCase):
    """The channel a ticket came in through, in the ticket list and search."""

    def _arch(self, view_xmlid, view_type):
        view = self.env["helpdesk.ticket"].get_view(
            self.env.ref(view_xmlid).id, view_type
        )
        return etree.fromstring(view["arch"])

    def test_ticket_list_shows_the_channel_column(self):
        arch = self._arch("helpdesk_mgmt.ticket_view_tree", "list")

        (column,) = arch.xpath("//field[@name='channel_id']")
        self.assertEqual(column.get("optional"), "show")

    def test_tickets_can_be_grouped_by_channel(self):
        arch = self._arch("helpdesk_mgmt.helpdesk_ticket_view_search", "search")

        (group_by,) = arch.xpath("//filter[@name='group_channel']")
        self.assertEqual(group_by.get("string"), "Kanal")
        self.assertEqual(group_by.get("context"), "{'group_by': 'channel_id'}")
