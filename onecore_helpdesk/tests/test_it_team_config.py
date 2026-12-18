from ast import literal_eval

from odoo import fields
from odoo.tests import TransactionCase, tagged
from odoo.tools import convert_file

from .test_mail_gateway import EMAIL_TEMPLATE

TEAM_DATA_FILE = "data/helpdesk_it_team_data.xml"

OCA_STAGE_XMLIDS = [
    "helpdesk_mgmt.helpdesk_ticket_stage_new",
    "helpdesk_mgmt.helpdesk_ticket_stage_in_progress",
    "helpdesk_mgmt.helpdesk_ticket_stage_awaiting",
    "helpdesk_mgmt.helpdesk_ticket_stage_done",
    "helpdesk_mgmt.helpdesk_ticket_stage_cancelled",
    "helpdesk_mgmt.helpdesk_ticket_stage_rejected",
]

PRIORITY_LABELS = [("0", "P4"), ("1", "P3"), ("2", "P2"), ("3", "P1 (akut)")]


@tagged("onecore", "post_install", "-at_install")
class TestItTeamConfig(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        cls.team = ref("onecore_helpdesk.team_it")
        cls.stage_new = ref("onecore_helpdesk.stage_new")
        cls.stage_awaiting_user = ref("onecore_helpdesk.stage_awaiting_user")
        cls.stage_user_replied = ref("onecore_helpdesk.stage_user_replied")
        cls.stage_solved = ref("onecore_helpdesk.stage_solved")
        cls.stage_closed = ref("onecore_helpdesk.stage_closed")

        alias_domain = cls.env["mail.alias.domain"].create({"name": "test.mimer.nu"})
        cls.env.company.alias_domain_id = alias_domain
        cls.team.alias_name = "it-config-test"
        cls.team_address = "it-config-test@test.mimer.nu"

        cls.handler = cls.env["res.users"].create(
            {
                "name": "IT-handläggare",
                "login": "it.handlaggare@test.mimer.nu",
                "email": "it.handlaggare@test.mimer.nu",
                "group_ids": [
                    (6, 0, [ref("helpdesk_mgmt.group_helpdesk_user_team").id])
                ],
            }
        )
        cls.team.user_ids = [(4, cls.handler.id)]

    def _process(self, subject, msg_id, extra=""):
        message = EMAIL_TEMPLATE.format(
            sender="Anna Andersson <anna.andersson@mimer.nu>",
            to=self.team_address,
            msg_id=msg_id,
            extra_headers=extra,
            subject=subject,
            body="Skrivaren fungerar inte.",
        )
        return self.env["mail.thread"].message_process(None, message)

    def _ticket_from_mail(self):
        ticket_id = self._process("Skrivaren på plan 3", "<first@test.mimer.nu>")
        return self.env["helpdesk.ticket"].browse(ticket_id)

    def _reply(self, msg_id):
        self._process(
            "Re: Skrivaren på plan 3",
            msg_id,
            extra="In-Reply-To: <first@test.mimer.nu>\n"
            "References: <first@test.mimer.nu>\n",
        )

    def _p1_mails(self, ticket):
        return self.env["mail.mail"].search(
            [
                ("model", "=", "helpdesk.ticket"),
                ("res_id", "=", ticket.id),
                ("subject", "=like", "P1:%"),
            ]
        )

    def _ticket(self, **values):
        return self.env["helpdesk.ticket"].create(
            {
                "name": "Servern svarar inte",
                "description": "Ingen kommer åt filservern.",
                "team_id": self.team.id,
                **values,
            }
        )

    def _priority_labels(self, lang):
        Ticket = self.env["helpdesk.ticket"].with_context(lang=lang)
        return Ticket.fields_get(["priority"])["priority"]["selection"]

    def _it_member(self, login, email):
        return self.env["res.users"].create(
            {
                "name": login,
                "login": login,
                "email": email,
                "group_ids": [
                    (
                        6,
                        0,
                        [self.env.ref("helpdesk_mgmt.group_helpdesk_user_team").id],
                    )
                ],
            }
        )

    def _load_team_data(self, mode):
        """Load the team data file the way load_data() in odoo/modules/loading.py
        does: mode 'init' at install, 'update' at upgrade."""
        convert_file(
            self.env, "onecore_helpdesk", TEAM_DATA_FILE, {}, mode, noupdate=False
        )

    def _oca_stages(self):
        return self.env["helpdesk.ticket.stage"].browse(
            [self.env.ref(xmlid).id for xmlid in OCA_STAGE_XMLIDS]
        )

    def test_only_the_it_stages_are_offered(self):
        for xmlid in OCA_STAGE_XMLIDS:
            self.assertFalse(self.env.ref(xmlid).active, xmlid)
        self.assertEqual(
            self.team._get_applicable_stages().mapped("name"),
            [
                "Ny",
                "Pågår",
                "Väntar på användare",
                "Återkopplad",
                "Beställd",
                "Löst",
                "Stängt",
            ],
        )

    def test_install_archives_the_oca_stages(self):
        stages = self._oca_stages()
        stages.active = True

        self._load_team_data("init")

        self.assertEqual(stages.filtered("active").mapped("name"), [])

    def test_upgrade_keeps_a_reactivated_oca_stage(self):
        stages = self._oca_stages()
        reactivated = self.env.ref("helpdesk_mgmt.helpdesk_ticket_stage_awaiting")
        reactivated.active = True

        self._load_team_data("update")

        self.assertEqual(stages.filtered("active"), reactivated)

    def test_team_has_the_it_categories(self):
        self.assertEqual(len(self.team.category_ids), 6)

    def test_new_ticket_from_mail_starts_in_ny(self):
        ticket = self._ticket_from_mail()

        self.assertEqual(ticket.team_id, self.team)
        self.assertEqual(ticket.stage_id, self.stage_new)

    def test_reply_on_awaiting_user_moves_to_user_replied(self):
        ticket = self._ticket_from_mail()
        ticket.stage_id = self.stage_awaiting_user

        self._reply("<reply-awaiting@test.mimer.nu>")

        self.assertEqual(ticket.stage_id, self.stage_user_replied)

    def test_reply_on_solved_reopens_as_user_replied(self):
        ticket = self._ticket_from_mail()
        ticket.stage_id = self.stage_solved

        self._reply("<reply-solved@test.mimer.nu>")

        self.assertEqual(ticket.stage_id, self.stage_user_replied)

    def test_reply_on_closed_does_not_reopen(self):
        ticket = self._ticket_from_mail()
        ticket.stage_id = self.stage_closed

        self._reply("<reply-closed@test.mimer.nu>")

        self.assertEqual(ticket.stage_id, self.stage_closed)

    def test_solved_tickets_close_after_two_inactive_days(self):
        self.assertTrue(self.team.close_inactive_tickets)
        self.assertEqual(self.team.ticket_stage_ids, self.stage_solved)
        self.assertEqual(self.team.inactive_tickets_day_limit_closing, 2)
        self.assertEqual(self.team.inactive_tickets_day_limit_warning, 0)
        self.assertFalse(self.team.close_inactive_mail_template_id)
        self.assertEqual(self.team.closing_ticket_stage, self.stage_closed)

    def test_only_solved_mails_the_requester(self):
        template = self.env.ref("onecore_helpdesk.mail_template_ticket_solved")

        self.assertEqual(self.stage_solved.mail_template_id, template)
        other_stages = self.team._get_applicable_stages() - self.stage_solved
        self.assertEqual(other_stages.filtered("mail_template_id").mapped("name"), [])

    def test_p1_mails_the_team_members_once(self):
        requester = self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self.env["helpdesk.ticket"].create(
            {
                "name": "Servern svarar inte",
                "description": "Ingen kommer åt filservern.",
                "team_id": self.team.id,
                "partner_id": requester.id,
                "priority": "1",
            }
        )
        self.assertFalse(self._p1_mails(ticket))

        ticket.priority = "3"

        mails = self._p1_mails(ticket)
        self.assertEqual(len(mails), 1)
        self.assertEqual(mails.recipient_ids, self.handler.partner_id)
        self.assertFalse(mails.email_to)

        ticket.write({"description": "Fortfarande nere.", "priority": "3"})

        self.assertEqual(len(self._p1_mails(ticket)), 1)

        ticket.priority = "2"
        ticket.priority = "3"

        self.assertEqual(len(self._p1_mails(ticket)), 1)

    def test_ticket_created_as_p1_mails_the_team(self):
        ticket = self.env["helpdesk.ticket"].create(
            {
                "name": "Hela nätverket är nere",
                "description": "Inget fungerar.",
                "team_id": self.team.id,
                "priority": "3",
            }
        )

        self.assertEqual(len(self._p1_mails(ticket)), 1)

    def test_priorities_are_p1_to_p4_in_english(self):
        self.assertEqual(self._priority_labels("en_US"), PRIORITY_LABELS)

    def test_priorities_are_p1_to_p4_in_swedish(self):
        self.env["res.lang"]._activate_lang("sv_SE")
        # helpdesk_mgmt's Swedish label, as its translation file loads it
        very_high = self.env.ref("helpdesk_mgmt.selection__helpdesk_ticket__priority__3")
        very_high.update_field_translations("name", {"sv_SE": "Mycket hög"})
        self.env.registry.clear_cache("stable")
        self.assertEqual(dict(self._priority_labels("sv_SE"))["3"], "Mycket hög")

        self.env["helpdesk.ticket"]._set_priority_labels_in_all_languages()

        self.assertEqual(self._priority_labels("sv_SE"), PRIORITY_LABELS)

    def test_new_ticket_without_priority_is_p3(self):
        ticket = self._ticket()

        self.assertEqual(ticket.priority, "1")
        self.assertEqual(dict(self._priority_labels("en_US"))[ticket.priority], "P3")

    def test_p1_mail_names_the_requester_and_links_the_ticket(self):
        requester = self.env["res.partner"].create(
            {"name": "Anna Andersson", "email": "anna.andersson@mimer.nu"}
        )
        ticket = self._ticket(partner_id=requester.id)
        self.assertFalse(ticket.partner_name)

        ticket.priority = "3"

        body = self._p1_mails(ticket).body_html
        self.assertIn("Anna Andersson", body)
        self.assertIn("Servern svarar inte", body)
        self.assertIn(
            f'/mail/view?model=helpdesk.ticket&amp;res_id={ticket.id}"', body
        )

    def test_p1_without_a_team_mails_once_the_team_is_set(self):
        ticket = self._ticket(
            team_id=False,
            category_id=self.env.ref("onecore_helpdesk.category_it_other").id,
            priority="3",
        )
        self.assertFalse(ticket.team_id)
        self.assertFalse(self._p1_mails(ticket))

        ticket.team_id = self.team

        mails = self._p1_mails(ticket)
        self.assertEqual(len(mails), 1)
        self.assertEqual(mails.recipient_ids, self.handler.partner_id)

    def test_alarmed_ticket_moved_to_another_team_is_not_alarmed_again(self):
        other_member = self._it_member("drift@test.mimer.nu", "drift@test.mimer.nu")
        other_team = self.env["helpdesk.ticket.team"].create(
            {"name": "Drift", "user_ids": [(6, 0, other_member.ids)]}
        )
        ticket = self._ticket(priority="3")
        self.assertEqual(len(self._p1_mails(ticket)), 1)

        ticket.team_id = other_team

        self.assertEqual(len(self._p1_mails(ticket)), 1)

        ticket.priority = "2"
        ticket.priority = "3"

        self.assertEqual(len(self._p1_mails(ticket)), 1)

    def test_p1_mail_leaves_out_members_without_an_email(self):
        without_email = self._it_member("utan.epost", False)
        self.team.user_ids = [(4, without_email.id)]
        self.assertFalse(without_email.partner_id.email)

        ticket = self._ticket(priority="3")

        self.assertEqual(
            self._p1_mails(ticket).recipient_ids, self.handler.partner_id
        )

    def test_tickets_set_to_p1_together_are_each_alarmed_once(self):
        first = self._ticket()
        second = self._ticket(name="Nätverket är nere")
        tickets = first + second

        tickets.write({"priority": "3"})

        self.assertEqual(len(self._p1_mails(first)), 1)
        self.assertEqual(len(self._p1_mails(second)), 1)

        tickets.write({"priority": "2"})
        tickets.write({"priority": "3"})

        self.assertEqual(len(self._p1_mails(first)), 1)
        self.assertEqual(len(self._p1_mails(second)), 1)

    def test_later_writes_do_not_alarm(self):
        alarmed = self._ticket(priority="3")
        not_p1 = self._ticket(name="Ny skärm")

        alarmed.description = "Fortfarande nere."
        not_p1.write({"description": "Den gamla flimrar.", "priority": "2"})

        self.assertEqual(len(self._p1_mails(alarmed)), 1)
        self.assertFalse(self._p1_mails(not_p1))
        self.assertTrue(alarmed.p1_alarm_sent)
        self.assertFalse(not_p1.p1_alarm_sent)

    def test_p1_alarm_rule_watches_priority_and_team(self):
        rule = self.env.ref("onecore_helpdesk.automation_p1_alarm")

        self.assertEqual(rule.trigger, "on_create_or_write")
        self.assertEqual(
            [tuple(leaf) for leaf in literal_eval(rule.filter_domain or "[]")],
            [
                ("priority", "=", "3"),
                ("team_id", "!=", False),
                ("p1_alarm_sent", "=", False),
            ],
        )
        self.assertEqual(
            rule.trigger_field_ids,
            self.env.ref("helpdesk_mgmt.field_helpdesk_ticket__priority")
            + self.env.ref("helpdesk_mgmt.field_helpdesk_ticket__team_id"),
        )

    # Server-set fields: only the server (sudo) writes them

    def _handler_ticket(self, **values):
        return (
            self.env["helpdesk.ticket"]
            .with_user(self.handler)
            .create(
                {
                    "name": "Servern svarar inte",
                    "description": "Ingen kommer åt filservern.",
                    "team_id": self.team.id,
                    **values,
                }
            )
        )

    def test_p1_created_by_a_handler_with_alarm_sent_still_alarms(self):
        ticket = self._handler_ticket(priority="3", p1_alarm_sent=True)

        self.assertEqual(len(self._p1_mails(ticket)), 1)
        self.assertTrue(ticket.p1_alarm_sent)

    def test_handler_cannot_rearm_the_p1_alarm(self):
        ticket = self._ticket(priority="3")
        self.assertEqual(len(self._p1_mails(ticket)), 1)

        as_handler = ticket.with_user(self.handler)
        as_handler.write({"p1_alarm_sent": False})
        as_handler.write({"priority": "2"})
        as_handler.write({"priority": "3"})

        self.assertEqual(len(self._p1_mails(ticket)), 1)
        self.assertTrue(ticket.p1_alarm_sent)

    def test_handler_create_ignores_the_server_set_fields(self):
        ticket = self._handler_ticket(
            closed_reply_sent_at=fields.Datetime.now(),
            opened_by_automated_mail=True,
        )

        self.assertFalse(ticket.closed_reply_sent_at)
        self.assertFalse(ticket.opened_by_automated_mail)

    def test_handler_create_ignores_a_default_for_a_server_set_field(self):
        ticket = self.env["helpdesk.ticket"].with_user(self.handler).with_context(
            default_opened_by_automated_mail=True
        ).create(
            {
                "name": "Servern svarar inte",
                "description": "Ingen kommer åt filservern.",
                "team_id": self.team.id,
            }
        )

        self.assertFalse(ticket.opened_by_automated_mail)

    def test_handler_write_ignores_the_closed_reply_stamp(self):
        ticket = self._ticket()

        ticket.with_user(self.handler).write(
            {"closed_reply_sent_at": fields.Datetime.now()}
        )

        self.assertFalse(ticket.closed_reply_sent_at)

    def test_sudo_still_sets_the_server_set_fields(self):
        now = fields.Datetime.now()
        Ticket = self.env["helpdesk.ticket"].with_user(self.handler).sudo()
        ticket = Ticket.create(
            {
                "name": "Servern svarar inte",
                "description": "Ingen kommer åt filservern.",
                "team_id": self.team.id,
                "opened_by_automated_mail": True,
            }
        )

        ticket.write({"closed_reply_sent_at": now})

        self.assertTrue(ticket.opened_by_automated_mail)
        self.assertEqual(ticket.closed_reply_sent_at, now)
