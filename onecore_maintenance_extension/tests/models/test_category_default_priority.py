"""A new ärende gets its category's default priority when it is created
without one, in the form and from OneCore. A priority someone chose or OneCore
sent is never overwritten, and saved ärenden are not changed.
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ...models.services import management_area_service as mas_module
from ...models.services import onecore_flag_sync_service as sync_module
from ...models.services.record_management_service import RecordManagementService
from ..utils.test_utils import (
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
)


class CategoryDefaultPriorityFixture:
    """One category per kind of default priority."""

    def setUp(self):
        super().setUp()
        Category = self.env["maintenance.request.category"]
        self.cat_7 = Category.create(
            {"name": "Test 7 dagar", "default_priority_expanded": "7"}
        )
        self.cat_custom = Category.create(
            {
                "name": "Test 3 veckor",
                "default_priority_expanded": "custom",
                "default_priority_weeks": 3,
            }
        )
        self.cat_akut = Category.create(
            {"name": "Test akut", "default_priority_expanded": "0"}
        )
        self.cat_none = Category.create({"name": "Test utan prioritet"})

    def _request(self, category, env=None, **kwargs):
        """A new ärende on ``category``, without a priority unless one is sent."""
        vals = {
            "maintenance_request_category_id": category.id,
            "priority_expanded": False,
            "space_caption": "Övrigt",
        }
        vals.update(kwargs)
        return create_maintenance_request(self.env if env is None else env, **vals)


@tagged("onecore")
class TestCategoryDefaultPriorityCreate(
    CategoryDefaultPriorityFixture, TransactionCase
):
    """create(), including OneCore's creates with the vals its odoo-adapter
    sends (work-order service, adapters/odoo-adapter/index.ts)."""

    RENTAL_ID = "705-022-04-0201"

    def setUp(self):
        super().setUp()
        self.integration_user = create_internal_user(
            self.env, name="Integration Testsson"
        )
        self.core_env = self.env(user=self.integration_user)
        self.team = self.env.ref("onecore_maintenance_extension.7")
        mas_module._district_cache.clear()
        sync_module._pest_set_cache.clear()
        self.addCleanup(mas_module._district_cache.clear)
        self.addCleanup(sync_module._pest_set_cache.clear)
        # The lease and tenant ids read back empty inside create(), so reading
        # the ärende would ask OneCore for a lease; that is not what is tested.
        patcher = patch.object(
            RecordManagementService, "_create_missing_lease_and_tenant"
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _rental_property(self):
        """createRentalPropertyRecord."""
        return self.core_env["maintenance.rental.property"].create(
            {
                "name": self.RENTAL_ID,
                "rental_property_id": self.RENTAL_ID,
                "property_type": "Lägenhet",
                "address": "Coregatan 4",
                "code": "0201",
                "area": "61",
                "entrance": "A",
                "floor": "2",
                "has_elevator": "Nej",
                "estate_code": "2201",
                "estate": "COREN 4",
                "building_code": "220",
                "building": "COREN",
            }
        )

    def _mina_sidor_vals(self):
        """createWorkOrderRecord, for a tvättstuga fault."""
        rental = self._rental_property()
        lease = self.core_env["maintenance.lease"].create(
            {
                "name": f"{self.RENTAL_ID}/01",
                "lease_id": f"{self.RENTAL_ID}/01",
                "lease_number": "01",
                "lease_type": "Bostadskontrakt",
                "lease_start_date": "2020-01-01",
                "lease_end_date": False,
                "contract_date": False,
                "approval_date": False,
            }
        )
        tenant = self.core_env["maintenance.tenant"].create(
            {
                "name": "Testa Testsson",
                "contact_code": "P123456",
                "contact_key": "_ABC123",
                "national_registration_number": "195001011234",
                "email_address": "testa@example.com",
                "phone_number": "",
                "is_tenant": True,
            }
        )
        unit = self.core_env["maintenance.maintenance.unit"].create(
            {
                "name": "Tvättstuga",
                "caption": "Tvättstuga",
                "type": "Tvättstuga",
                "code": "TV01",
            }
        )
        vals = {
            "rental_property_id": str(rental.id),
            "lease_id": str(lease.id),
            "tenant_id": str(tenant.id),
            "maintenance_unit_id": str(unit.id),
            "hearing_impaired": False,
            "call_between": "08:00 - 17:00",
            "pet": "Nej",
            "space_code": "TV",
            "equipment_code": "TM",
            "description": "Tvättmaskinen startar inte",
            "images": [],
            "name": "Felanmäld Tvättstuga - Tvättmaskin",
            "master_key": False,
            "space_caption": "Tvättstuga",
            "maintenance_team_id": self.team.id,
            "maintenance_request_category_id": self.env.ref(
                "onecore_maintenance_extension.category_2"
            ).id,
            "creation_origin": "mimer-nu",
        }
        return vals, rental, unit

    def _besiktning_vals(self):
        """createInspectionWorkOrders, one group."""
        category = self.env["maintenance.request.category"].create(
            {"name": "Besiktning"}
        )
        rental = self._rental_property()
        vals = {
            "name": f"Besiktning INS-1 – {self.team.name}",
            "space_caption": "Lägenhet",
            "description": "<p>Byt tätningslist</p>",
            "rental_property_id": str(rental.id),
            "maintenance_team_id": self.team.id,
            "maintenance_request_category_id": category.id,
            "priority_expanded": "7",
            "search_type": "rentalObjectId",
            "search_value": self.RENTAL_ID,
        }
        return vals, rental

    def test_preset_default_sets_priority_label_and_due_date(self):
        request = self._request(self.cat_7)

        self.assertEqual(request.priority_expanded, "7")
        self.assertEqual(request.priority_label, "7 dagar")
        self.assertEqual(request.due_date, request.request_date + timedelta(days=7))

    def test_custom_default_sets_weeks_and_due_date(self):
        request = self._request(self.cat_custom)

        self.assertEqual(request.priority_expanded, "custom")
        self.assertEqual(request.priority_weeks, 3)
        self.assertEqual(request.due_date, request.request_date + timedelta(days=21))

    def test_akut_default_is_applied(self):
        request = self._request(self.cat_akut)

        self.assertEqual(request.priority_expanded, "0")
        self.assertEqual(request.priority_label, "Akut")

    def test_category_without_default_gives_no_priority(self):
        request = self._request(self.cat_none)

        self.assertIs(request.priority_expanded, False)
        self.assertIs(request.priority_label, False)

    def test_sent_priority_is_kept(self):
        request = self._request(self.cat_7, priority_expanded="5")

        self.assertEqual(request.priority_expanded, "5")

    def test_sent_due_date_is_kept_with_the_category_default(self):
        due_date = fields.Date.today() + timedelta(days=90)

        request = self._request(self.cat_7, due_date=due_date)

        self.assertEqual(request.priority_expanded, "7")
        self.assertEqual(request.due_date, due_date)

    def test_batch_create_keeps_only_the_sent_due_date(self):
        due_date = fields.Date.today() + timedelta(days=90)
        vals = {
            "maintenance_request_category_id": self.cat_7.id,
            "space_caption": "Övrigt",
        }

        dated, undated = self.env["maintenance.request"].create(
            [
                {**vals, "name": "Batch med datum", "due_date": due_date},
                {**vals, "name": "Batch utan datum"},
            ]
        )

        self.assertEqual((dated.priority_expanded, dated.due_date), ("7", due_date))
        self.assertEqual(
            (undated.priority_expanded, undated.due_date),
            ("7", undated.request_date + timedelta(days=7)),
        )

    def test_batch_create_gives_each_request_its_category_default(self):
        requests = self.env["maintenance.request"].create(
            [
                {
                    "name": f"Batch {category.name}",
                    "maintenance_request_category_id": category.id,
                    "space_caption": "Övrigt",
                }
                for category in (self.cat_7, self.cat_custom, self.cat_none)
            ]
        )

        self.assertEqual(
            [(r.priority_expanded, r.priority_weeks) for r in requests],
            [("7", 0), ("custom", 3), (False, 0)],
        )

    def test_mina_sidor_create_gets_the_category_default(self):
        """A flat fault: core sends Lägenhet, no maintenance unit and Vitvara."""
        vitvara = self.env.ref("onecore_maintenance_extension.category_1")
        vitvara.default_priority_expanded = "7"
        vals, _rental, _unit = self._mina_sidor_vals()
        vals.update(
            {
                "space_caption": "Lägenhet",
                "space_code": "LGH",
                "maintenance_unit_id": False,
                "maintenance_request_category_id": vitvara.id,
            }
        )

        request = self.core_env["maintenance.request"].create(vals)

        self.assertEqual(request.priority_expanded, "7")
        self.assertEqual(request.priority_label, "7 dagar")

    def test_besiktning_create_keeps_the_sent_priority(self):
        vals, _rental = self._besiktning_vals()
        category = self.env["maintenance.request.category"].browse(
            vals["maintenance_request_category_id"]
        )
        category.default_priority_expanded = "0"

        request = self.core_env["maintenance.request"].create(vals)

        self.assertEqual(request.priority_expanded, "7")
        self.assertEqual(request.priority_label, "7 dagar")

    def test_create_with_resource_moves_on_with_the_category_default(self):
        user = create_internal_user(self.env)

        request = self._request(self.cat_7, env=self.env(user=user), user_id=user.id)

        self.assertEqual(request.stage_id, self.env.ref("maintenance.stage_1"))

    def test_category_default_posts_no_priority_note(self):
        user = create_internal_user(self.env)

        request = self._request(self.cat_7, env=self.env(user=user))

        self.assertEqual(request.priority_expanded, "7")
        self.assertEqual(
            [body for body in request.message_ids.mapped("body") if "Prioritet" in body],
            [],
        )

    def test_existing_request_does_not_get_a_later_default(self):
        request = self._request(self.cat_none)
        self.cat_none.default_priority_expanded = "7"

        request.write({"maintenance_request_category_id": self.cat_none.id})

        self.assertIs(request.priority_expanded, False)


@tagged("onecore")
class TestCategoryDefaultPriorityForm(CategoryDefaultPriorityFixture, TransactionCase):
    """The unsaved form follows the category until someone chooses a priority."""

    def setUp(self):
        super().setUp()
        self.user_env = self.env(user=create_internal_user(self.env))

    def _new_form(self):
        form = Form(self.user_env["maintenance.request"])
        form.name = "Formtest standardprioritet"
        form.space_caption = "Övrigt"
        return form

    def test_form_shows_the_category_default_before_save(self):
        form = self._new_form()

        form.maintenance_request_category_id = self.cat_7

        self.assertEqual(form.priority_expanded, "7")
        self.assertEqual(form.save().priority_expanded, "7")

    def test_priority_chosen_after_the_category_is_saved(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7
        self.assertEqual(form.priority_expanded, "7")

        form.priority_expanded = "5"

        self.assertEqual(form.save().priority_expanded, "5")

    def test_chosen_priority_survives_a_category_change(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7
        self.assertEqual(form.priority_expanded, "7")
        form.priority_expanded = "5"

        form.maintenance_request_category_id = self.cat_custom

        self.assertEqual(form.priority_expanded, "5")
        self.assertEqual(form.save().priority_expanded, "5")

    def test_default_priority_follows_a_category_change(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7

        form.maintenance_request_category_id = self.cat_custom

        self.assertEqual(form.priority_expanded, "custom")
        self.assertEqual(form.priority_weeks, 3)
        request = form.save()
        self.assertEqual(request.priority_expanded, "custom")
        self.assertEqual(request.priority_weeks, 3)

    def test_default_priority_is_cleared_by_a_category_without_one(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7
        self.assertEqual(form.priority_expanded, "7")

        form.maintenance_request_category_id = self.cat_none

        self.assertIs(form.priority_expanded, False)
        self.assertIs(form.save().priority_expanded, False)

    def test_due_date_from_the_default_is_cleared_with_the_priority(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7
        self.assertTrue(form.due_date)

        form.maintenance_request_category_id = self.cat_none

        self.assertIs(form.due_date, False)
        self.assertIs(form.save().due_date, False)

    def test_typed_due_date_survives_a_category_without_default(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7
        typed = form.due_date + timedelta(days=30)
        form.due_date = typed

        form.maintenance_request_category_id = self.cat_none

        self.assertEqual(form.due_date, typed)
        self.assertEqual(form.save().due_date, typed)

    def test_typed_due_date_is_saved_with_the_category_default(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7
        form.priority_expanded = False
        typed = fields.Date.today() + timedelta(days=90)
        form.due_date = typed

        request = form.save()

        self.assertEqual(request.priority_expanded, "7")
        self.assertEqual(request.due_date, typed)

    def _new_form_with_resource(self):
        """A new ärende on cat_7 with a resource picked from its group."""
        user = self.user_env.user
        team = create_maintenance_team(self.env, member_ids=[(4, user.id)])
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7
        form.maintenance_team_id = team
        form.user_id = user
        self.assertEqual(form.stage_id, self.env.ref("maintenance.stage_1"))
        return form

    def test_stage_goes_back_when_the_default_priority_is_cleared(self):
        form = self._new_form_with_resource()

        form.maintenance_request_category_id = self.cat_none

        self.assertIs(form.priority_expanded, False)
        self.assertEqual(form.stage_id, self.env.ref("maintenance.stage_0"))

    def test_resource_without_priority_is_refused_on_save(self):
        form = self._new_form_with_resource()
        form.maintenance_request_category_id = self.cat_none

        with self.assertRaises(UserError) as caught:
            form.save()

        self.assertEqual(
            str(caught.exception),
            "Prioritet måste anges innan ärendet flyttas till 'Resurs tilldelad'.",
        )

    def test_priority_picked_after_the_clearing_moves_on_at_save(self):
        form = self._new_form_with_resource()
        form.maintenance_request_category_id = self.cat_none
        self.assertEqual(form.stage_id, self.env.ref("maintenance.stage_0"))

        form.priority_expanded = "5"
        request = form.save()

        self.assertEqual(request.priority_expanded, "5")
        self.assertEqual(request.user_id, self.user_env.user)
        self.assertEqual(request.stage_id, self.env.ref("maintenance.stage_1"))

    def test_priority_chosen_before_the_category_is_kept(self):
        form = self._new_form()
        form.priority_expanded = "5"

        form.maintenance_request_category_id = self.cat_7

        self.assertEqual(form.priority_expanded, "5")
        self.assertEqual(form.save().priority_expanded, "5")

    def test_category_with_default_fills_in_after_one_without(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_none

        form.maintenance_request_category_id = self.cat_7

        self.assertEqual(form.priority_expanded, "7")
        self.assertEqual(form.save().priority_expanded, "7")

    def test_saved_request_does_not_follow_a_category_change(self):
        request = self._request(self.cat_none, env=self.user_env)
        form = Form(request)

        form.maintenance_request_category_id = self.cat_7

        self.assertIs(form.priority_expanded, False)
        form.save()
        self.assertEqual(request.maintenance_request_category_id, self.cat_7)
        self.assertIs(request.priority_expanded, False)

    def test_saving_a_new_request_posts_no_note_about_the_flag(self):
        form = self._new_form()
        form.maintenance_request_category_id = self.cat_7
        self.assertTrue(form.priority_from_category_default)

        request = form.save()

        self.assertEqual(
            [
                body
                for body in request.message_ids.mapped("body")
                if "Prioritet från kategori" in body
            ],
            [],
        )
