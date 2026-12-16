import json
from unittest.mock import patch

from odoo.tests import HttpCase, tagged

NOTES_AND_COMMUNICATION = "notes_and_communication"


@tagged("onecore", "post_install", "-at_install")
class TestLogFilterRoute(HttpCase):
    def setUp(self):
        super().setUp()
        self.user = self.env["res.users"].create(
            {
                "name": "Inbox Handlaggare",
                "login": "log_filter_inbox",
                "password": "log_filter_inbox",
                "notification_type": "inbox",
                "group_ids": [
                    (6, 0, [
                        self.env.ref("base.group_user").id,
                        self.env.ref("maintenance.group_equipment_manager").id,
                    ])
                ],
            }
        )
        self.admin = self.env.ref("base.user_admin")
        self.authenticate("log_filter_inbox", "log_filter_inbox")

    def test_opening_the_log_reads_notifications_the_filter_hides(self):
        for log_filter in (None, NOTES_AND_COMMUNICATION):
            with self.subTest(log_filter=log_filter):
                request = self.env["maintenance.request"].create(
                    {
                        "name": "Trasig kran",
                        "maintenance_request_category_id": self.env.ref(
                            "onecore_maintenance_extension.category_1"
                        ).id,
                        "space_caption": "Övrigt",
                    }
                )
                thread = request.with_user(self.admin)
                status_change = thread.message_post(
                    body="Status andrad",
                    message_type="notification",
                    subtype_xmlid="mail.mt_note",
                    partner_ids=[self.user.partner_id.id],
                )
                note = thread.message_post(
                    body="Intern notering",
                    message_type="comment",
                    subtype_xmlid="mail.mt_note",
                )
                notification = self.env["mail.notification"].search(
                    [
                        ("mail_message_id", "=", status_change.id),
                        ("res_partner_id", "=", self.user.partner_id.id),
                    ]
                )
                self.assertFalse(notification.is_read)

                result = self.make_jsonrpc_request(
                    "/onecore/mail/thread/messages",
                    {
                        "thread_model": "maintenance.request",
                        "thread_id": request.id,
                        "onecore_log_category": log_filter,
                    },
                )

                if log_filter:
                    self.assertEqual(result["messages"], [note.id])
                else:
                    self.assertIn(status_change.id, result["messages"])
                    self.assertIn(note.id, result["messages"])
                self.env.invalidate_all()
                self.assertTrue(notification.is_read)


# Drives the rendered chatter, since the default filter, the pill row and the
# switch on a jump live in OWL patches. Each step optionally clicks a pill and
# then waits until the log shows what is expected. Odoo skips browser tests
# where no Chrome is found.
LOG_CHECK = r"""
(async () => {
  const steps = %(steps)s;
  const PILLS = [
    "Noteringar & kommunikation",
    "Alla",
    "Händelser",
    "Interna noteringar",
    "Kommunikation",
  ];
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const pills = () => [...document.querySelectorAll(".o-mimer-LogFilter-pill")];
  const label = (pill) => pill.innerText.trim();
  const problemsOf = (step) => {
    const problems = [];
    const labels = pills().map(label);
    if (JSON.stringify(labels) !== JSON.stringify(PILLS)) {
      problems.push(`pills are ${JSON.stringify(labels)}`);
    }
    const pressed = pills()
      .filter((p) => p.getAttribute("aria-pressed") === "true")
      .map(label);
    if (JSON.stringify(pressed) !== JSON.stringify([step.pressed])) {
      problems.push(`pressed is ${JSON.stringify(pressed)}, expected ${step.pressed}`);
    }
    const rendered = [
      ...document.querySelectorAll(".o-mail-Chatter .o-mail-Message"),
    ].map((m) => m.innerText);
    const isRendered = (body) => rendered.some((text) => text.includes(body));
    for (const body of step.shown || []) {
      if (!isRendered(body)) {
        problems.push(`"${body}" not rendered`);
      }
    }
    for (const body of step.hidden || []) {
      if (isRendered(body)) {
        problems.push(`"${body}" rendered`);
      }
    }
    if (step.emptyText) {
      const log = document.querySelector(".o-mail-Chatter .o-mail-Thread");
      if (!log?.innerText.includes(step.emptyText)) {
        problems.push(`empty text is "${log?.innerText.trim()}"`);
      }
    }
    return problems;
  };
  for (const step of steps) {
    if (step.click) {
      pills().find((p) => label(p) === step.click).click();
    }
    for (let i = 0; i < 60 && problemsOf(step).length; i++) {
      await sleep(250);
    }
    // Let late fetches land before judging what must not be there.
    await sleep(1000);
    const problems = problemsOf(step);
    if (problems.length) {
      console.error(`${step.click || "on open"}: ${problems.join("; ")}`);
      return;
    }
  }
  console.log("test successful");
})();
"""


@tagged("onecore", "post_install", "-at_install")
class TestLogFilterChatter(HttpCase):
    def setUp(self):
        super().setUp()
        self.admin = self.env.ref("base.user_admin")
        self.admin.tour_enabled = False
        tenant = self.env["maintenance.tenant"].create(
            {
                "name": "Anna Andersson",
                "contact_code": "P900011",
                "contact_key": "_LOGFILTERKEY",
            }
        )
        self.request = self.env["maintenance.request"].create(
            {
                "name": "Trasig kran",
                "maintenance_request_category_id": self.env.ref(
                    "onecore_maintenance_extension.category_1"
                ).id,
                "space_caption": "Övrigt",
                "hidden_from_my_pages": False,
                "tenant_id": tenant.id,
            }
        )
        self.event = self.request.with_user(self.admin)._message_log(body="Handelse X")

    def _post_note_and_tenant_message(self):
        request = self.request.with_user(self.admin)
        request.message_post(
            body="Intern notering",
            message_type="comment",
            subtype_xmlid="mail.mt_note",
        )
        with patch.object(
            type(self.env["mail.message"]), "_log_my_pages_message", autospec=True
        ):
            request.message_post(
                body="Svar till hyresgast", message_type="tenant_my_pages"
            )

    def _check(self, steps, query=""):
        self.browser_js(
            f"/odoo/maintenance.request/{self.request.id}{query}",
            LOG_CHECK % {"steps": json.dumps(steps)},
            login="admin",
            timeout=90,
        )

    def test_opens_on_notes_and_communication_and_the_pills_switch(self):
        self._post_note_and_tenant_message()
        self._check(
            [
                {
                    "pressed": "Noteringar & kommunikation",
                    "shown": ["Intern notering", "Svar till hyresgast"],
                    "hidden": ["Handelse X"],
                },
                {
                    "click": "Alla",
                    "pressed": "Alla",
                    "shown": [
                        "Handelse X",
                        "Intern notering",
                        "Svar till hyresgast",
                    ],
                },
                {
                    "click": "Händelser",
                    "pressed": "Händelser",
                    "shown": ["Handelse X"],
                    "hidden": ["Intern notering"],
                },
            ]
        )

    def test_log_with_only_events_shows_the_empty_text(self):
        self._check(
            [
                {
                    "pressed": "Noteringar & kommunikation",
                    "hidden": ["Handelse X"],
                    "emptyText": "Inga noteringar eller kommunikation ännu",
                }
            ]
        )

    def test_jump_to_a_hidden_message_switches_to_alla(self):
        self._post_note_and_tenant_message()
        self._check(
            [{"pressed": "Alla", "shown": ["Handelse X"]}],
            query=f"?highlight_message_id={self.event.id}",
        )
