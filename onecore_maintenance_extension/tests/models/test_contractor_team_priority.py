"""An ärende can't reach, be created on, or lose its Prioritet on a
contractor's resursgrupp: a team with an active member in
group_external_contractor (ExternalContractorService.contractor_teams).
Kundcenter never counts. Makulerade and closed ärenden and superuser writes
are exempt, and only a real change is refused, so a legacy ärende without a
priority that already sits on such a team stays editable
(MaintenanceStageManager.needs_team_priority). The form marks Prioritet
required by the same rule (priority_required_by_team).
"""
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ...models.services import management_area_service as mas_module
from ...models.services import onecore_flag_sync_service as sync_module
from ...models.services.record_management_service import RecordManagementService
from ..utils.test_utils import (
    create_external_contractor_user,
    create_internal_user,
    create_maintenance_request,
    create_maintenance_team,
)

CONTRACTOR_TEAM_NAME = "Entreprenör AB"
OTHER_CONTRACTOR_TEAM_NAME = "Bygg Entreprenad"
REQUIRED_FIELD = r"'?priority_expanded'? is a required field"


def send_message(request_id, team_name):
    return f"Sätt prioritet på od-{request_id} innan det skickas till {team_name}."


def create_message(team_name):
    return f"Sätt prioritet innan ärendet skapas på {team_name}."


class ContractorTeamPriorityFixture:
    """A handläggare, an internal, a contractor's and an empty resursgrupp."""

    def setUp(self):
        super().setUp()
        self.handlaggare = create_internal_user(self.env)
        self.user_env = self.env(user=self.handlaggare)
        self.internal_team = create_maintenance_team(
            self.env, member_ids=[(4, self.handlaggare.id)]
        )
        self.contractor = create_external_contractor_user(self.env)
        self.colleague = create_internal_user(self.env)
        self.contractor_team = create_maintenance_team(
            self.env,
            name=CONTRACTOR_TEAM_NAME,
            member_ids=[(4, self.contractor.id), (4, self.colleague.id)],
        )
        self.empty_team = create_maintenance_team(self.env)
        self.kundcenter = self.env.ref("onecore_maintenance_extension.7")
        self.cat_none = self.env["maintenance.request.category"].create(
            {"name": "Test utan standardprioritet"}
        )
        self.cat_7 = self.env["maintenance.request.category"].create(
            {"name": "Test 7 dagar", "default_priority_expanded": "7"}
        )
        self.stage_vantar = self.env.ref("maintenance.stage_0")
        self.stage_tilldelad = self.env.ref("maintenance.stage_1")
        self.stage_avslutad = self.env.ref("maintenance.stage_6")
        self.stage_atersand = self.env.ref(
            "onecore_maintenance_extension.stage_atersand"
        )

    def _request(self, team, priority=False, env=None, **kwargs):
        """An ärende on ``team``, created as the superuser (no guard)."""
        vals = {
            "maintenance_team_id": team.id,
            "maintenance_request_category_id": self.cat_none.id,
            "priority_expanded": priority,
        }
        vals.update(kwargs)
        return create_maintenance_request(self.env if env is None else env, **vals)


@tagged("onecore")
class TestContractorTeamPriorityWrite(ContractorTeamPriorityFixture, TransactionCase):
    def _write(self, requests, vals, user=None):
        requests.with_user(user or self.handlaggare).write(vals)

    def _assert_move_refused(self, request, team):
        """A move of priority-less ``request`` to ``team`` is refused."""
        team_before = request.maintenance_team_id
        with self.assertRaises(UserError) as caught:
            self._write(request, {"maintenance_team_id": team.id})
        self.assertEqual(str(caught.exception), send_message(request.id, team.name))
        self.assertEqual(request.maintenance_team_id, team_before)

    # Refused -------------------------------------------------------------

    def test_move_without_priority_to_contractor_team_is_refused(self):
        request = self._request(self.internal_team)

        self._assert_move_refused(request, self.contractor_team)

    def test_move_with_priority_to_contractor_team_is_allowed(self):
        with_priority = self._request(self.internal_team, priority="7")
        without_priority = self._request(self.internal_team)

        self._write(with_priority, {"maintenance_team_id": self.contractor_team.id})

        self.assertEqual(with_priority.maintenance_team_id, self.contractor_team)
        self._assert_move_refused(without_priority, self.contractor_team)

    def test_move_together_with_a_priority_is_allowed(self):
        request = self._request(self.internal_team)
        self._assert_move_refused(request, self.contractor_team)

        self._write(
            request,
            {"maintenance_team_id": self.contractor_team.id, "priority_expanded": "7"},
        )

        self.assertEqual(request.maintenance_team_id, self.contractor_team)
        self.assertEqual(request.priority_expanded, "7")

    def test_multi_write_names_every_request_without_priority(self):
        first = self._request(self.internal_team)
        with_priority = self._request(self.internal_team, priority="7")
        second = self._request(self.internal_team)
        requests = first | with_priority | second

        with self.assertRaises(UserError) as caught:
            self._write(
                second | with_priority | first,
                {"maintenance_team_id": self.contractor_team.id},
            )

        self.assertEqual(
            str(caught.exception),
            f"Sätt prioritet på od-{first.id}, od-{second.id} innan de skickas "
            f"till {CONTRACTOR_TEAM_NAME}.",
        )
        self.assertEqual(
            requests.mapped("maintenance_team_id"), self.internal_team
        )

    def test_clearing_priority_on_contractor_team_is_refused(self):
        request = self._request(self.contractor_team, priority="7")

        with self.assertRaises(UserError) as caught:
            self._write(request, {"priority_expanded": False})

        self.assertEqual(
            str(caught.exception),
            f"Prioriteten på od-{request.id} kan inte tas bort medan ärendet "
            f"ligger hos {CONTRACTOR_TEAM_NAME}.",
        )
        self.assertEqual(request.priority_expanded, "7")

    def test_resending_the_team_while_clearing_priority_names_the_clearing(self):
        request = self._request(self.contractor_team, priority="7")

        with self.assertRaises(UserError) as caught:
            self._write(
                request,
                {
                    "maintenance_team_id": self.contractor_team.id,
                    "priority_expanded": False,
                },
            )

        self.assertEqual(
            str(caught.exception),
            f"Prioriteten på od-{request.id} kan inte tas bort medan ärendet "
            f"ligger hos {CONTRACTOR_TEAM_NAME}.",
        )
        self.assertEqual(request.priority_expanded, "7")

    def test_assign_district_team_reports_a_missing_priority(self):
        self.contractor_team.cost_center_code = "61999"
        request = self._request(self.internal_team)
        self.assertFalse(request.cost_center_code)
        service = mas_module.ManagementAreaService(self.user_env)

        def fetch_district(target, force=False):
            target.sudo().write({"cost_center_code": "61999"})

        with patch.object(
            mas_module.ManagementAreaService, "populate", side_effect=fetch_district
        ):
            result = service.assign_team(request.with_user(self.handlaggare))

        self.assertEqual(
            result["error"], send_message(request.id, CONTRACTOR_TEAM_NAME)
        )
        self.assertFalse(result["changed"])
        self.assertEqual(request.maintenance_team_id, self.internal_team)
        self.assertEqual(request.cost_center_code, "61999")

    def test_contractor_clearing_priority_on_own_team_is_refused(self):
        request = self._request(self.contractor_team, priority="7")

        with self.assertRaises(UserError) as caught:
            self._write(request, {"priority_expanded": False}, user=self.contractor)

        self.assertEqual(
            str(caught.exception),
            f"Prioriteten på od-{request.id} kan inte tas bort medan ärendet "
            f"ligger hos {CONTRACTOR_TEAM_NAME}.",
        )
        self.assertEqual(request.priority_expanded, "7")

    def test_clearing_priority_on_several_contractor_teams_names_each_team(self):
        other_team = create_maintenance_team(
            self.env,
            name=OTHER_CONTRACTOR_TEAM_NAME,
            member_ids=[(4, self.contractor.id)],
        )
        first = self._request(self.contractor_team, priority="7")
        second = self._request(other_team, priority="5")

        with self.assertRaises(UserError) as caught:
            self._write(second | first, {"priority_expanded": False})

        self.assertEqual(
            str(caught.exception),
            f"Prioriteten på od-{first.id}, od-{second.id} kan inte tas bort medan "
            f"ärendena ligger hos {OTHER_CONTRACTOR_TEAM_NAME}, {CONTRACTOR_TEAM_NAME}.",
        )
        self.assertEqual(first.priority_expanded, "7")
        self.assertEqual(second.priority_expanded, "5")

    # Allowed, each next to a refused write that shows the guard is on ------

    def test_legacy_request_without_priority_on_contractor_team_stays_editable(self):
        legacy = self._request(self.contractor_team)

        self._write(legacy, {"maintenance_team_id": self.contractor_team.id})
        self._write(legacy, {"priority_expanded": False})
        self._write(legacy, {"description": "x"})

        self.assertEqual(legacy.maintenance_team_id, self.contractor_team)
        self.assertEqual(legacy.description, "<p>x</p>")
        self._assert_move_refused(self._request(self.internal_team), self.contractor_team)

    def test_move_to_kundcenter_without_priority_is_allowed(self):
        self.kundcenter.member_ids = [(4, self.contractor.id)]
        request = self._request(self.internal_team)

        self._write(request, {"maintenance_team_id": self.kundcenter.id})

        self.assertEqual(request.maintenance_team_id, self.kundcenter)
        self._assert_move_refused(self._request(self.internal_team), self.contractor_team)

    def test_move_to_internal_or_empty_team_without_priority_is_allowed(self):
        request = self._request(self.kundcenter)

        self._write(request, {"maintenance_team_id": self.internal_team.id})
        self.assertEqual(request.maintenance_team_id, self.internal_team)
        self._write(request, {"maintenance_team_id": self.empty_team.id})
        self.assertEqual(request.maintenance_team_id, self.empty_team)

        self._assert_move_refused(request, self.contractor_team)

    def test_clearing_priority_on_internal_team_is_allowed(self):
        request = self._request(self.internal_team, priority="7")
        guarded = self._request(self.contractor_team, priority="7")

        self._write(request, {"priority_expanded": False})

        self.assertIs(request.priority_expanded, False)
        with self.assertRaises(UserError):
            self._write(guarded, {"priority_expanded": False})
        self.assertEqual(guarded.priority_expanded, "7")

    def test_makulerat_request_moves_to_contractor_team_without_priority(self):
        request = self._request(self.internal_team)
        request.sudo().write({"archive": True})

        self._write(request, {"maintenance_team_id": self.contractor_team.id})

        self.assertEqual(request.maintenance_team_id, self.contractor_team)
        self._assert_move_refused(self._request(self.internal_team), self.contractor_team)

    def test_avslutad_request_moves_to_contractor_team_without_priority(self):
        request = self._request(self.internal_team, stage_id=self.stage_avslutad.id)

        self._write(request, {"maintenance_team_id": self.contractor_team.id})

        self.assertEqual(request.maintenance_team_id, self.contractor_team)
        self._assert_move_refused(self._request(self.internal_team), self.contractor_team)

    def test_closing_and_clearing_priority_together_is_allowed(self):
        request = self._request(
            self.contractor_team,
            priority="7",
            user_id=self.contractor.id,
            stage_id=self.stage_tilldelad.id,
        )
        guarded = self._request(
            self.contractor_team,
            priority="7",
            user_id=self.contractor.id,
            stage_id=self.stage_tilldelad.id,
        )

        self._write(
            request,
            {"stage_id": self.stage_avslutad.id, "priority_expanded": False},
        )

        self.assertEqual(request.stage_id, self.stage_avslutad)
        self.assertIs(request.priority_expanded, False)
        with self.assertRaises(UserError):
            self._write(guarded, {"priority_expanded": False})
        self.assertEqual(guarded.priority_expanded, "7")

    def test_superuser_moves_to_contractor_team_without_priority(self):
        request = self._request(self.internal_team)

        request.with_user(self.handlaggare).sudo().write(
            {"maintenance_team_id": self.contractor_team.id}
        )

        self.assertEqual(request.maintenance_team_id, self.contractor_team)
        self._assert_move_refused(self._request(self.internal_team), self.contractor_team)

    def test_atersand_hands_back_to_a_contractor_team_without_priority(self):
        orderer = create_internal_user(self.env)
        orderer_team = create_maintenance_team(
            self.env,
            name="Beställarlaget",
            member_ids=[(4, orderer.id), (4, self.contractor.id)],
        )
        request = self._request(self.internal_team, owner_user_id=orderer.id)

        self._write(request, {"stage_id": self.stage_atersand.id})

        self.assertEqual(request.stage_id, self.stage_atersand)
        self.assertEqual(request.maintenance_team_id, orderer_team)
        self._assert_move_refused(self._request(self.internal_team), orderer_team)


@tagged("onecore")
class TestContractorTeamPriorityCreate(ContractorTeamPriorityFixture, TransactionCase):
    """create() and copy(), including OneCore's creates with the vals its
    odoo-adapter sends (work-order service, adapters/odoo-adapter/index.ts)."""

    RENTAL_ID = "705-022-04-0201"

    def setUp(self):
        super().setUp()
        self.integration_user = create_internal_user(
            self.env, name="Integration Testsson"
        )
        self.core_env = self.env(user=self.integration_user)
        mas_module._district_cache.clear()
        sync_module._pest_set_cache.clear()
        self.addCleanup(mas_module._district_cache.clear)
        self.addCleanup(sync_module._pest_set_cache.clear)
        # A besiktning ärende has no lease, so reading it would ask OneCore
        # for one (RecordManagementService.handle_empty_tenant_logic).
        patcher = patch.object(
            RecordManagementService, "_create_missing_lease_and_tenant"
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _vals(self, team, priority=False, **kwargs):
        vals = {
            "name": "Prioritetstest",
            "maintenance_team_id": team.id,
            "maintenance_request_category_id": self.cat_none.id,
            "priority_expanded": priority,
            "space_caption": "Övrigt",
        }
        vals.update(kwargs)
        return vals

    def _count(self):
        return self.env["maintenance.request"].search_count(
            [("name", "=", "Prioritetstest")]
        )

    def _assert_create_refused(self, env=None, **kwargs):
        """A handläggare's create without priority on the contractor's team
        is refused and leaves nothing behind."""
        env = self.user_env if env is None else env
        before = self._count()
        with self.assertRaises(UserError) as caught:
            env["maintenance.request"].create(self._vals(self.contractor_team, **kwargs))
        self.assertEqual(str(caught.exception), create_message(CONTRACTOR_TEAM_NAME))
        self.assertEqual(self._count(), before)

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
        return {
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
            "maintenance_team_id": self.kundcenter.id,
            "maintenance_request_category_id": self.env.ref(
                "onecore_maintenance_extension.category_2"
            ).id,
            "creation_origin": "mimer-nu",
        }

    def _besiktning_vals(self, team):
        """createInspectionWorkOrders, one group."""
        category = self.env["maintenance.request.category"].create(
            {"name": "Besiktning"}
        )
        rental = self._rental_property()
        return {
            "name": f"Besiktning INS-1 – {team.name}",
            "space_caption": "Lägenhet",
            "description": "<p>Byt tätningslist</p>",
            "rental_property_id": str(rental.id),
            "maintenance_team_id": team.id,
            "maintenance_request_category_id": category.id,
            "priority_expanded": "7",
            "search_type": "rentalObjectId",
            "search_value": self.RENTAL_ID,
        }

    # Refused -------------------------------------------------------------

    def test_create_without_priority_on_contractor_team_is_refused(self):
        self._assert_create_refused()

    def test_batch_create_with_one_request_without_priority_creates_none(self):
        before = self._count()

        with self.assertRaises(UserError) as caught:
            self.user_env["maintenance.request"].create(
                [
                    self._vals(self.contractor_team, priority="7"),
                    self._vals(self.contractor_team),
                ]
            )

        self.assertEqual(str(caught.exception), create_message(CONTRACTOR_TEAM_NAME))
        self.assertEqual(self._count(), before)

    def test_refused_create_sends_no_sms(self):
        with patch.object(
            type(self.env["maintenance.request"]), "_send_creation_sms"
        ) as send_sms:
            self._assert_create_refused()

        send_sms.assert_not_called()

    def test_copy_without_priority_on_contractor_team_is_refused(self):
        source = self._request(self.contractor_team)
        with_priority = self._request(self.contractor_team, priority="7")

        copy = with_priority.with_user(self.handlaggare).copy()

        self.assertEqual(copy.maintenance_team_id, self.contractor_team)
        self.assertEqual(copy.priority_expanded, "7")
        with self.assertRaises(UserError) as caught:
            source.with_user(self.handlaggare).copy()
        self.assertEqual(
            str(caught.exception),
            f"Ärendet od-{source.id} saknar prioritet. Sätt prioritet på "
            f"od-{source.id} innan du duplicerar det till {CONTRACTOR_TEAM_NAME}.",
        )

    def test_copy_without_priority_gets_the_category_default(self):
        source = self._request(self.contractor_team)
        source.sudo().write({"maintenance_request_category_id": self.cat_7.id})
        self.assertIs(source.priority_expanded, False)

        copy = source.with_user(self.handlaggare).copy()

        self.assertEqual(copy.maintenance_team_id, self.contractor_team)
        self.assertEqual(copy.priority_expanded, "7")

    def test_copy_of_makulerat_request_without_priority_names_the_source(self):
        source = self._request(self.contractor_team)
        source.sudo().write({"archive": True})

        with self.assertRaises(UserError) as caught:
            source.with_user(self.handlaggare).copy()

        self.assertEqual(
            str(caught.exception),
            f"Ärendet od-{source.id} saknar prioritet. Sätt prioritet på "
            f"od-{source.id} innan du duplicerar det till {CONTRACTOR_TEAM_NAME}.",
        )

    def test_onecore_create_on_contractor_team_without_priority_is_refused(self):
        vals = self._besiktning_vals(self.contractor_team)
        vals["priority_expanded"] = False

        with self.assertRaises(UserError) as caught:
            self.core_env["maintenance.request"].create(vals)

        self.assertEqual(str(caught.exception), create_message(CONTRACTOR_TEAM_NAME))

    # Allowed, each next to a refused create that shows the guard is on -----

    def test_category_default_priority_satisfies_the_guard(self):
        request = self.user_env["maintenance.request"].create(
            self._vals(self.contractor_team, maintenance_request_category_id=self.cat_7.id)
        )

        self.assertEqual(request.maintenance_team_id, self.contractor_team)
        self.assertEqual(request.priority_expanded, "7")
        self._assert_create_refused()

    def test_custom_priority_satisfies_the_guard(self):
        request = self.user_env["maintenance.request"].create(
            self._vals(self.contractor_team, priority="custom", priority_weeks=2)
        )

        self.assertEqual(request.priority_expanded, "custom")
        self.assertEqual(request.priority_weeks, 2)
        self._assert_create_refused()

    def test_create_on_internal_team_without_priority_is_allowed(self):
        request = self.user_env["maintenance.request"].create(
            self._vals(self.internal_team)
        )

        self.assertEqual(request.maintenance_team_id, self.internal_team)
        self.assertIs(request.priority_expanded, False)
        self._assert_create_refused()

    def test_mina_sidor_create_on_kundcenter_with_a_contractor_member(self):
        self.kundcenter.member_ids = [(4, self.contractor.id)]

        request = self.core_env["maintenance.request"].create(self._mina_sidor_vals())

        self.assertEqual(request.maintenance_team_id, self.kundcenter)
        self.assertIs(request.priority_expanded, False)
        self._assert_create_refused(env=self.core_env)

    def test_inspection_create_on_contractor_team_with_priority(self):
        request = self.core_env["maintenance.request"].create(
            self._besiktning_vals(self.contractor_team)
        )

        self.assertEqual(request.maintenance_team_id, self.contractor_team)
        self.assertEqual(request.priority_expanded, "7")
        self._assert_create_refused(env=self.core_env)


@tagged("onecore")
class TestContractorTeamPriorityForm(ContractorTeamPriorityFixture, TransactionCase):
    def _new_form(self, team):
        form = Form(self.user_env["maintenance.request"])
        form.name = "Formtest resursgruppsprioritet"
        form.space_caption = "Övrigt"
        form.maintenance_request_category_id = self.cat_none
        form.maintenance_team_id = team
        return form

    def test_new_form_on_contractor_team_requires_priority(self):
        form = self._new_form(self.contractor_team)

        self.assertTrue(form.priority_required_by_team)
        with self.assertRaisesRegex(AssertionError, REQUIRED_FIELD):
            form.save()

    def test_new_form_on_contractor_team_with_priority_saves(self):
        form = self._new_form(self.contractor_team)
        form.priority_expanded = "7"

        self.assertTrue(form.priority_required_by_team)
        request = form.save()
        self.assertEqual(request.maintenance_team_id, self.contractor_team)
        self.assertEqual(request.priority_expanded, "7")

    def test_new_form_on_internal_team_saves_without_priority(self):
        form = self._new_form(self.internal_team)

        self.assertFalse(form.priority_required_by_team)
        request = form.save()
        self.assertIs(request.priority_expanded, False)

    def test_clearing_priority_on_contractor_team_is_required(self):
        request = self._request(self.contractor_team, priority="7")
        form = Form(request.with_user(self.handlaggare))

        form.priority_expanded = False

        self.assertTrue(form.priority_required_by_team)
        with self.assertRaisesRegex(AssertionError, REQUIRED_FIELD):
            form.save()

    def test_picking_contractor_team_without_priority_is_required(self):
        request = self._request(self.internal_team)
        form = Form(request.with_user(self.handlaggare))
        self.assertFalse(form.priority_required_by_team)

        form.maintenance_team_id = self.contractor_team

        self.assertTrue(form.priority_required_by_team)
        with self.assertRaisesRegex(AssertionError, REQUIRED_FIELD):
            form.save()

    def test_legacy_request_on_contractor_team_saves_without_priority(self):
        request = self._request(self.contractor_team)
        form = Form(request.with_user(self.handlaggare))

        form.description = "Ändrad beskrivning"

        self.assertFalse(form.priority_required_by_team)
        form.save()
        self.assertEqual(request.description, "<p>Ändrad beskrivning</p>")

    def test_kundcenter_with_contractor_member_does_not_require_priority(self):
        self.kundcenter.member_ids = [(4, self.contractor.id)]
        request = self._request(self.kundcenter)

        self.assertFalse(request.with_user(self.handlaggare).priority_required_by_team)
        unsaved = self.user_env["maintenance.request"].new(
            {"maintenance_team_id": self.contractor_team.id}
        )
        self.assertTrue(unsaved.priority_required_by_team)
