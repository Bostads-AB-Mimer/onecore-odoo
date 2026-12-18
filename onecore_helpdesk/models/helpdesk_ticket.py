import contextlib
import contextvars
from datetime import timedelta

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import email_normalize

# The two question blocks on a ticket: (answers field, container field). The
# form carries the questions of one errand type, the add-on form the
# questions common to every ticket of the category (e.g. "Påverkan").
QUESTION_BLOCKS = (
    ("properties", "form_id"),
    ("addon_properties", "addon_form_id"),
)

# Set only while the mail gateway creates a ticket (message_new). A Python
# context variable, not an Odoo context key: an RPC client sends the context
# and could set a key, but cannot reach this variable. The gateway reaches
# message_new for a mail to no IT address only when it runs in sudo (see
# MailThread._message_route_process).
_form_rules_skipped = contextvars.ContextVar(
    "onecore_helpdesk_form_rules_skipped", default=False
)


@contextlib.contextmanager
def form_rules_skipped():
    """Skip the category/form/answer rules for tickets created in the block."""
    token = _form_rules_skipped.set(True)
    try:
        yield
    finally:
        _form_rules_skipped.reset(token)


# Set only while the mail gateway routes an automated incoming mail (an
# out-of-office reply, a list mail). A Python context variable, not an Odoo
# context key, so an RPC client cannot set it.
_incoming_mail_automated = contextvars.ContextVar(
    "onecore_helpdesk_incoming_mail_automated", default=False
)


@contextlib.contextmanager
def incoming_mail_automated(flag):
    """Mark the incoming mail routed in the block as automated (or not)."""
    token = _incoming_mail_automated.set(bool(flag))
    try:
        yield
    finally:
        _incoming_mail_automated.reset(token)


class HelpdeskTicket(models.Model):
    _inherit = "helpdesk.ticket"

    # OCA's keys, named as IT's priorities: "3" is P1, the most urgent.
    priority = fields.Selection(
        selection=[("0", "P4"), ("1", "P3"), ("2", "P2"), ("3", "P1 (akut)")]
    )
    p1_alarm_sent = fields.Boolean(
        string="P1-larm skickat", copy=False, readonly=True
    )
    closed_reply_sent_at = fields.Datetime(copy=False, readonly=True)
    # The mail that opened the ticket was automated
    opened_by_automated_mail = fields.Boolean(copy=False, readonly=True)
    form_id = fields.Many2one(
        comodel_name="helpdesk.ticket.form",
        string="Formulär",
        compute="_compute_form_id",
        store=True,
        readonly=False,
        precompute=True,
        ondelete="restrict",
        tracking=True,
        domain="[('kind', '=', 'form'), ('category_id', '=', category_id)]",
        help="Vilket formulär ärendet anmäldes med. Styr vilka extra frågor "
        "som visas på ärendet.",
    )
    category_form_count = fields.Integer(related="category_id.form_count")
    # OCA points the definition at the team. Mimer has one IT team and several
    # forms per category, so the form is the container of the questions.
    properties = fields.Properties(
        definition="form_id.ticket_properties", copy=True, precompute=False
    )
    # A Properties definition may only follow one relation, so the category's
    # add-on is mirrored on the ticket for the second block to read.
    addon_form_id = fields.Many2one(
        related="category_id.addon_form_id",
        string="Tilläggsformulär",
        store=True,
        precompute=True,
    )
    addon_properties = fields.Properties(
        string="Tilläggsfrågor",
        definition="addon_form_id.ticket_properties",
        copy=True,
        precompute=False,
    )
    # titles and intros of the two blocks, for the ticket form view
    form_question_title = fields.Char(related="form_id.name")
    form_question_intro = fields.Html(related="form_id.description")
    addon_question_title = fields.Char(related="addon_form_id.name")
    addon_question_intro = fields.Html(related="addon_form_id.description")

    @api.model
    def _set_priority_labels_in_all_languages(self):
        """Name the priorities as the field does in en_US and every installed
        language.

        Relabelling a selection only changes its en_US value: the other
        languages keep the translation from helpdesk_mgmt.
        """
        langs = [code for code, _name in self.env["res.lang"].get_installed()]
        labels = dict(self._fields["priority"].selection)
        options = self.env["ir.model.fields.selection"].search(
            [("field_id.model", "=", self._name), ("field_id.name", "=", "priority")]
        )
        for option in options:
            option.update_field_translations(
                "name", dict.fromkeys([*langs, "en_US"], labels[option.value])
            )
        self.env.registry.clear_cache("stable")

    @api.depends("category_id")
    def _compute_form_id(self):
        """Keep a form that matches the category, preselect the category's
        only form, otherwise clear."""
        for ticket in self:
            forms = ticket.category_id.form_ids
            if ticket.form_id and ticket.form_id in forms:
                continue
            ticket.form_id = forms if len(forms) == 1 else False

    @api.constrains("form_id", "category_id")
    def _check_form_matches_category(self):
        for ticket in self:
            if ticket.form_id and ticket.form_id.category_id != ticket.category_id:
                raise ValidationError(
                    _(
                        "Formuläret %(form)s hör till kategorin %(form_category)s, "
                        "inte %(category)s.",
                        form=ticket.form_id.name,
                        form_category=ticket.form_id.category_id.complete_name,
                        category=ticket.category_id.complete_name or _("(ingen)"),
                    )
                )

    # The category is read in sudo: the constraint also runs when the related
    # field is recomputed, for users who cannot read the category's add-on.
    @api.constrains("addon_form_id")
    def _check_addon_form_follows_category(self) -> None:
        for ticket in self:
            if ticket.addon_form_id != ticket.category_id.sudo().addon_form_id:
                raise ValidationError(
                    _(
                        "Tilläggsformuläret följer kategorin och kan inte ändras "
                        "på ärendet %(ticket)s. Byt kategori, eller byt "
                        "tilläggsformulär på kategorin.",
                        ticket=ticket.number,
                    )
                )

    # Every ticket needs a category, and a form when the category has any,
    # whoever creates it: users in Odoo, the portal, the mail gateway, API
    # clients and automations alike. Automated callers get defaults instead
    # of an exemption: a ticket created without a category gets the team's
    # default category (see create). Only the mail gateway skips the rule:
    # message_new runs inside form_rules_skipped(), since an email can neither
    # pick a form nor answer questions. A mail to an IT address gets that
    # address's team and category; a mail to no IT address creates a ticket
    # only when the gateway runs in sudo (fetched mail, the cron), so a
    # logged-in user cannot pass their own values through
    # message_process. Not a constraint: write only
    # checks when the category, form or answers change, so stage moves and
    # other edits never trip over an old ticket.
    def _check_category_and_form_required(self, answer_blocks=None):
        """``answer_blocks``: the answer fields to check for required
        answers; every block when left out."""
        if _form_rules_skipped.get():
            return
        for ticket in self:
            if not ticket.category_id:
                raise ValidationError(_("Välj en kategori för ärendet."))
            if ticket.category_id.form_ids and not ticket.form_id:
                raise ValidationError(
                    _(
                        "Kategorin %(category)s kräver att du väljer ett formulär.",
                        category=ticket.category_id.complete_name,
                    )
                )
        if answer_blocks is None:
            answer_blocks = [field_name for field_name, _container in QUESTION_BLOCKS]
        self._check_required_answers(answer_blocks)

    # Questions flagged ``required`` must be answered, in every block given.
    # The flag is a Mimer extension of the definition schema (see
    # models/base.py); the widget enforces it in the browser, this is the
    # server-side half.
    def _check_required_answers(self, answer_blocks):
        if not answer_blocks:
            return
        for data in self.read(answer_blocks):
            missing = [
                prop.get("string") or prop["name"]
                for field_name in answer_blocks
                for prop in data[field_name]
                if self._is_missing_required_answer(prop)
            ]
            if missing:
                raise ValidationError(self._missing_answers_message(missing))

    @api.model
    def _missing_answers_message(self, labels):
        """The refusal for unanswered required questions. Labels lose their
        trailing periods, colons and spaces; the sentence ends in a period
        unless the last label ends in a question or exclamation mark."""
        cleaned = [label.rstrip(".: ") or label for label in labels]
        message = _(
            "Besvara de obligatoriska frågorna: %(questions)s",
            questions=", ".join(cleaned),
        )
        return message if message.endswith(("?", "!")) else message + "."

    @api.model
    def _is_missing_required_answer(self, prop):
        if not prop.get("required") or prop.get("type") in ("separator", "boolean"):
            return False
        return self._is_blank_answer(prop.get("value"))

    @api.model
    def _is_blank_answer(self, value):
        """Unanswered in read format. Identity checks on purpose: ``0 == False``
        in Python, and a numeric answer of 0 is an answer."""
        return value is None or value is False or value in ("", [])

    # The form determines the category, so a payload with only form_id (an API
    # client, or an agent attaching a form to a ticket without one) implies it.
    # A payload without any category (mail gateway, automations, scripts) gets
    # the team's default category. An explicit empty category is kept and left
    # to the rule. A mismatching form is left to the constraint.
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("form_id") and not vals.get("category_id"):
                vals["category_id"] = self._form_category_id(vals["form_id"])
            elif "category_id" not in vals:
                vals["category_id"] = self._default_category_id(vals)
            self._fill_question_containers(vals)
        tickets = super().create(vals_list)
        tickets._check_category_and_form_required()
        return tickets

    @api.model
    def _fill_question_containers(self, vals):
        """Put the form and add-on into the create values.

        Odoo rebuilds every properties value at create from its container's
        defaults, and drops the given value when the container is not among
        the create values (``_add_missing_default_values``). form_id and
        addon_form_id are computed from the category, so a payload with a
        category and answers but no containers would lose the answers before
        the required check. Fill them in the way the computes would.
        """
        category = self.env["helpdesk.ticket.category"].browse(vals.get("category_id") or [])
        if not category:
            return
        if "form_id" not in vals and len(category.form_ids) == 1:
            vals["form_id"] = category.form_ids.id
        if "addon_form_id" not in vals:
            vals["addon_form_id"] = category.addon_form_id.id

    @api.model
    def _default_category_id(self, vals):
        team = self.env["helpdesk.ticket.team"].browse(vals.get("team_id") or [])
        return team.default_category_id.id

    def _definition_edit_blocks(self, vals):
        """The answer fields in ``vals`` whose write changes the questions on
        the form (the gear editor, read format) rather than plain answers.

        A block counts when one of its questions carries definition_changed
        (added or changed) or definition_deleted (deleted), the two flags
        Odoo's Properties.write acts on. The flags come from the client, so
        they only count where Odoo acts on them: Properties.write stores the
        new definition on the block's container, which checks that the user
        may write the form. A flagged block without a container changes no
        questions.
        """
        return {
            field_name
            for field_name, container in QUESTION_BLOCKS
            if self.mapped(container)
            and isinstance(vals.get(field_name), list)
            and any(
                isinstance(prop, dict)
                and (prop.get("definition_changed") or prop.get("definition_deleted"))
                for prop in vals[field_name]
            )
        }

    def _log_deleted_question_answers(self, vals):
        """Deleting a question with the gear icon removes it from the form's
        definition, and with it the answer on every ticket using that form.
        Keep those answers on each ticket before the definition changes."""
        Ticket = self.env["helpdesk.ticket"].sudo().with_context(active_test=False)
        for field_name, container in QUESTION_BLOCKS:
            value = vals.get(field_name)
            if not isinstance(value, list):
                continue
            deleted = {
                prop["name"]
                for prop in value
                if isinstance(prop, dict) and prop.get("definition_deleted")
            }
            if not deleted:
                continue
            for form in self.mapped(container):
                tickets = Ticket.search([(container, "=", form.id)])
                for data in tickets.read([field_name]):
                    gone = [p for p in data[field_name] if p["name"] in deleted]
                    answers = [a for a in map(self._format_answer, gone) if a]
                    if answers:
                        Ticket.browse(data["id"])._log_answer_snapshot(
                            form, answers, deleted_questions=True
                        )

    def write(self, vals):
        if vals.get("form_id") and "category_id" not in vals:
            without_category = self.filtered(lambda t: not t.category_id)
            if without_category:
                without_category.write(
                    dict(vals, category_id=self._form_category_id(vals["form_id"]))
                )
                rest = self - without_category
                return rest.write(vals) if rest else True
        touches_container = "category_id" in vals or "form_id" in vals
        written_blocks = {
            field_name for field_name, _c in QUESTION_BLOCKS if field_name in vals
        }
        # Read before super(): Odoo's Properties.write strips the
        # definition_changed and definition_deleted flags from these dicts.
        # A write that also carries the category or the form is never a
        # question edit.
        definition_blocks = (
            set() if touches_container else self._definition_edit_blocks(vals)
        )
        snapshots = self._answer_snapshots() if touches_container else {}
        self._log_deleted_question_answers(vals)
        res = super().write(vals)
        if touches_container or written_blocks:
            # Editing the questions with the gear icon writes the new
            # definition through the host ticket. That is configuration, not
            # answering: a required question added that way is enforced from
            # the next answer edit on, not on the ticket it was added from.
            # Answers written to another block in the same write are checked.
            if written_blocks and written_blocks <= definition_blocks:
                answer_blocks = []
            else:
                answer_blocks = [
                    field_name
                    for field_name, _c in QUESTION_BLOCKS
                    if field_name not in definition_blocks
                ]
            self._check_category_and_form_required(answer_blocks=answer_blocks)
        for ticket in self:
            for field_name, container in QUESTION_BLOCKS:
                old_form, answers = snapshots.get(ticket.id, {}).get(
                    field_name, (False, [])
                )
                if old_form and answers and ticket[container] != old_form:
                    ticket._log_answer_snapshot(old_form, answers)
        return res

    @api.model
    def _form_category_id(self, form_id):
        return self.env["helpdesk.ticket.form"].browse(form_id).category_id.id

    def onchange(self, values, field_names, fields_spec):
        result = super().onchange(values, field_names, fields_spec)
        for field_name, container in QUESTION_BLOCKS:
            self._onchange_return_questions(
                field_name, container, values, field_names, fields_spec, result
            )
        return result

    def _onchange_return_questions(
        self, field_name, container, values, field_names, fields_spec, result
    ):
        """Send a block's questions to the client as soon as its container
        (form or add-on form) changes.

        Odoo only returns a field from an onchange when its value changed
        between the before and after snapshots. Unanswered properties are not
        stored, so with questions that have no defaults the stored answers are
        ``{}`` both before and after, the block is left out of the response,
        and the questions only appear once the ticket is saved and read back.
        Odoo's own tests for this flow all use defaults. The same gap leaves
        stale questions on screen when the container is cleared.
        """
        if field_name not in fields_spec:
            return
        value = result.setdefault("value", {})
        if field_name in value:
            return
        if container in value:
            new_container = value[container]
            container_id = (
                new_container["id"] if isinstance(new_container, dict) else new_container
            )
        elif container in field_names:
            container_id = values.get(container)
        else:
            return
        if not container_id:
            value[field_name] = []
            return
        field = self._fields[field_name]
        # keep the answers the client already has (same keys survive a switch),
        # then apply the new container's defaults, exactly as the compute would
        ticket = self.new({container: container_id, field_name: values.get(field_name) or []})
        ticket[field_name] = field._add_default_values(
            self.env, {field_name: ticket[field_name], container: ticket[container]}
        )
        value[field_name] = ticket.web_read({field_name: {}})[0][field_name]

    def _notify_get_reply_to_batch(self, defaults=None, author_ids=None):
        """Give mass mails the team alias as Reply-To too. helpdesk_mgmt only
        overrides ``_notify_get_reply_to``, which the composer does not call,
        so a stage mail would be answered to the catchall."""
        res = super()._notify_get_reply_to_batch(
            defaults=defaults, author_ids=author_ids
        )
        for ticket in self.filtered("team_id"):
            res.update(
                ticket._notify_get_reply_to(
                    default=(defaults or {}).get(ticket.id),
                    author_id=(author_ids or {}).get(ticket.id),
                )
            )
        return res

    @api.private
    @api.model
    def message_new(self, msg, custom_values=None):
        """Email tickets are free text: create gives them the team's default
        category, and an email can neither pick a form nor answer questions,
        so only the mail gateway skips the rules (form_rules_skipped) and an
        agent completes the ticket later. Private, so no RPC client can call
        it directly. ``message_process`` reaches it for a mail to no IT
        address only in sudo (fetched mail, the cron): a logged-in user's
        call is refused before (MailThread._message_route_process).

        An unknown sender gets a contact, the ticket's requester and the
        message's author, so IT's answers have someone to go to.

        A ticket from mail starts unassigned unless the address's default
        values name a user."""
        if not msg.get("author_id") and msg.get("email_from"):
            sender = self._partner_find_from_emails_single(
                [msg["email_from"]], no_create=False
            )
            if sender:
                # the gateway posts the message from this same dict
                msg["author_id"] = sender.id
        custom_values = dict(
            custom_values or {},
            opened_by_automated_mail=self.env.context.get("automated_mail", False),
        )
        custom_values.setdefault("user_id", False)
        with form_rules_skipped():
            return super().message_new(msg, custom_values=custom_values)

    @api.model
    def _is_it_partner(self, partner):
        """Whether the partner has an active user in the Helpdesk group."""
        return bool(
            partner
            and partner.sudo().user_ids.filtered_domain(
                [
                    ("active", "=", True),
                    ("all_group_ids", "in", self._helpdesk_group_id()),
                ]
            )
        )

    @api.model
    def _helpdesk_group_id(self):
        return self.env["ir.model.data"]._xmlid_to_res_id(
            "helpdesk_mgmt.group_helpdesk_user_own"
        )

    def _answer_mailed_to_it(self, message, msg_vals=False):
        """Whether a message is an answer from outside IT that also reaches
        the IT handlers following the ticket by email: not the message that
        opens the ticket, not on a closed ticket, not from an IT user and not
        in reply to an automatic mail."""
        self.ensure_one()
        if _incoming_mail_automated.get() or self.stage_id.closed:
            return False
        subtype_id = (
            msg_vals["subtype_id"]
            if msg_vals and "subtype_id" in msg_vals
            else message.sudo().subtype_id.id
        )
        if subtype_id == self._creation_subtype().id:
            return False
        author_id = (msg_vals and msg_vals.get("author_id")) or message.author_id.id
        return not self._is_it_partner(self.env["res.partner"].browse(author_id))

    def _notify_get_recipients(self, message, msg_vals=False, **kwargs):
        """Everyone outside IT (no Helpdesk group) gets a ticket's messages by
        email, also users notified in Odoo's inbox: they don't watch it. IT
        handlers get an answer from outside IT by email too (see
        ``_answer_mailed_to_it``). Internal messages (notes, tracking) and
        IT's own messages keep each user's setting."""
        recipients = super()._notify_get_recipients(
            message, msg_vals=msg_vals, **kwargs
        )
        subtype_id = (
            msg_vals["subtype_id"]
            if msg_vals and "subtype_id" in msg_vals
            else message.sudo().subtype_id.id
        )
        if self.env["mail.message.subtype"].sudo().browse(subtype_id).internal:
            return recipients
        helpdesk_group_id = self._helpdesk_group_id()
        mail_it = self._answer_mailed_to_it(message, msg_vals)
        return [
            dict(recipient, notif="email")
            if recipient["notif"] == "inbox"
            and recipient["email_normalized"]
            and (mail_it or helpdesk_group_id not in recipient["groups"])
            else recipient
            for recipient in recipients
        ]

    @api.private
    def message_update(self, msg, update_vals=None):
        """A mail on a closed ticket is stored but not picked up, so the sender
        gets an automatic reply."""
        closed = self.filtered(lambda ticket: ticket.stage_id.closed)
        res = super().message_update(msg, update_vals=update_vals)
        closed._send_closed_reply(msg)
        return res

    def _send_closed_reply(self, msg):
        """At most one reply per ticket in 24 hours, which also ends a loop with
        another autoresponder. An automated mail gets none, and neither do the
        team's own members."""
        sender = email_normalize(msg.get("email_from"))
        if not sender or self.env.context.get("automated_mail"):
            return
        now = fields.Datetime.now()
        for ticket in self:
            members = ticket.sudo().team_id.user_ids
            if sender in members.mapped("email_normalized"):
                continue
            sent_at = ticket.closed_reply_sent_at
            if sent_at and now - sent_at < timedelta(hours=24):
                continue
            values = {
                "email_to": sender,
                "headers": repr({"Auto-Submitted": "auto-replied"}),
            }
            # Without these the reply is sent as whoever fetched the mail
            team_address = ticket._notify_get_reply_to().get(ticket.id)
            if team_address:
                values.update(email_from=team_address, reply_to=team_address)
            self.env.ref("onecore_helpdesk.mail_template_closed_reply").send_mail(
                ticket.id, email_values=values
            )
            ticket.sudo().closed_reply_sent_at = now
            ticket._message_log(
                body=f"Automatiskt svar skickat till {sender}: ärendet är stängt."
            )

    def message_mail_with_source(self, source_ref, **kwargs):
        """Odoo sends the Löst mail by itself: none goes to a system, and the
        others say that they are automatic."""
        solved = self.env.ref(
            "onecore_helpdesk.mail_template_ticket_solved", raise_if_not_found=False
        )
        if source_ref != solved:
            return super().message_mail_with_source(source_ref, **kwargs)
        tickets = self.filtered(
            lambda ticket: not ticket.opened_by_automated_mail
            and not self._is_automated_mail(
                ticket.partner_id.email or ticket.partner_email
            )
        )
        if not tickets:
            return self.env["mail.mail"].sudo()
        return super(
            HelpdeskTicket, tickets.with_context(auto_generated_mail=True)
        ).message_mail_with_source(source_ref, **kwargs)

    def _notify_by_email_get_headers(self, headers=None):
        headers = super()._notify_by_email_get_headers(headers=headers)
        if self.env.context.get("auto_generated_mail"):
            headers["Auto-Submitted"] = "auto-generated"
        return headers

    # Odoo recomputes a question block when its container changes and keeps
    # only the answers whose keys exist in the new definition (none, when the
    # container is cleared). Property changes are not tracked, so keep the old
    # answers readable in the chatter.
    def _answer_snapshots(self):
        """{ticket id: {answers field: (form record, [(label, display)])}}.

        One batched read: the read format carries the definition (labels,
        selection options, tags) and display names for relational values.
        """
        fields_to_read = [field_name for field_name, _container in QUESTION_BLOCKS]
        by_id = {ticket.id: ticket for ticket in self}
        snapshots = {}
        for data in self.read(fields_to_read):
            ticket = by_id[data["id"]]
            snapshots[ticket.id] = {
                field_name: (
                    ticket[container],
                    [a for a in map(self._format_answer, data[field_name]) if a],
                )
                for field_name, container in QUESTION_BLOCKS
            }
        return snapshots

    def _displayed_answers(self):
        """[(label, display value)] of the answered questions, form block
        first, then the add-on block, for the portal ticket page."""
        self.ensure_one()
        snapshot = self._answer_snapshots().get(self.id, {})
        return [
            answer
            for field_name, _container in QUESTION_BLOCKS
            for answer in snapshot.get(field_name, (False, []))[1]
        ]

    @api.model
    def _format_answer(self, prop):
        """(label, display) for an answered property in read format, else None."""
        value = prop.get("value")
        ptype = prop.get("type")
        if ptype == "separator" or self._is_blank_answer(value):
            return None
        if ptype == "selection":
            display = dict(prop.get("selection") or []).get(value, value)
        elif ptype == "many2one":
            display = value[1] if isinstance(value, (list, tuple)) else value
        elif ptype == "many2many":
            display = ", ".join(str(item[1]) for item in value)
        elif ptype == "tags":
            labels = {tag[0]: tag[1] for tag in prop.get("tags") or []}
            display = ", ".join(str(labels.get(key, key)) for key in value)
        elif ptype == "boolean":
            display = _("Ja")
        elif ptype == "datetime":
            # stored in UTC, shown in the reader's time zone
            local = fields.Datetime.context_timestamp(self, fields.Datetime.to_datetime(value))
            display = local.strftime("%Y-%m-%d %H:%M")
        else:
            display = value
        return prop.get("string") or prop["name"], display

    def _log_answer_snapshot(self, old_form, answers, deleted_questions=False):
        """Keep answers that are about to disappear: a chatter note, and the
        same list appended to the description so agents see it on the ticket
        without opening the log."""
        self.ensure_one()
        items = Markup("").join(
            Markup("<li>%s: %s</li>") % (escape(label), escape(str(value)))
            for label, value in answers
        )
        if deleted_questions:
            title = _(
                "Svar på frågor som togs bort ur formuläret %(form)s:", form=old_form.name
            )
        else:
            title = _("Svar från formuläret %(form)s innan det byttes:", form=old_form.name)
        self.message_post(
            body=Markup("<p>%s</p><ul>%s</ul>") % (title, items),
            subtype_xmlid="mail.mt_note",
        )
        self.description = (self.description or Markup("")) + Markup(
            "<p><strong>%s</strong></p><ul>%s</ul>"
        ) % (title, items)
