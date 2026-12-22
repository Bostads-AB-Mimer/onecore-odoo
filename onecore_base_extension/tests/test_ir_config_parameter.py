import json

from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, HttpCase, tagged

from ..models.ir_config_parameter import MASK, is_secret_key, mask_value

SECRET = "SuperHemligt-abc123XYZ"
MASKED = MASK + "XYZ"
SECRET_KEY = "onecore_password"
PLAIN_KEY = "onecore_base_url"
PLAIN = "http://core.example.com"


@tagged("onecore", "post_install", "-at_install")
class TestIrConfigParameterMasking(HttpCase):
    def setUp(self):
        super().setUp()
        self.admin = self.env["res.users"].create(
            {
                "name": "Settings admin",
                "login": "maskadmin",
                "password": "maskadmin123",
                "group_ids": [(6, 0, [self.env.ref("base.group_system").id])],
            }
        )
        self.sudo_params = self.env["ir.config_parameter"].sudo()
        self.sudo_params.set_param(SECRET_KEY, SECRET)
        self.sudo_params.set_param(PLAIN_KEY, PLAIN)
        self.params = self.env["ir.config_parameter"].with_user(self.admin)
        self.secret = self.params.search([("key", "=", SECRET_KEY)])
        self.plain = self.params.search([("key", "=", PLAIN_KEY)])

    def _rpc(self, method, *args, **kwargs):
        """Call a method the way the web client does, as the Settings admin."""
        self.authenticate("maskadmin", "maskadmin123")
        response = self.url_open(
            "/web/dataset/call_kw",
            data=json.dumps(
                {
                    "params": {
                        "model": "ir.config_parameter",
                        "method": method,
                        "args": list(args),
                        "kwargs": kwargs,
                    }
                }
            ),
            headers={"Content-Type": "application/json"},
        )
        return response.json()

    def _assert_refused(self, method, *args, **kwargs):
        answer = self._rpc(method, *args, **kwargs)
        self.assertIn("error", answer, f"{method} was not refused")
        self.assertNotIn(SECRET, json.dumps(answer))

    def _assert_masked(self, method, *args, **kwargs):
        answer = self._rpc(method, *args, **kwargs)
        self.assertIn("result", answer, f"{method} failed: {answer.get('error')}")
        text = json.dumps(answer, ensure_ascii=False)
        self.assertNotIn(SECRET, text)
        self.assertIn(MASKED, text)

    def test_classifies_keys(self):
        for key in (
            "onecore_password",
            "onecore_api_token",
            "time_report_api_token",
            "database.secret",
            "mail.web_push_vapid_private_key",
            "sms_apikey",
            "sms-api-key",
            "smtp_pwd",
            "ssh.private-key",
        ):
            self.assertTrue(is_secret_key(key), key)
        for key in (
            "onecore_username",
            "onecore_base_url",
            "time_report_api_url",
            "mail.web_push_vapid_public_key",
            "auth_signup.reset_password",
            "password.hashing.rounds",
        ):
            self.assertFalse(is_secret_key(key), key)

    def test_short_values_are_fully_masked(self):
        self.assertEqual(mask_value("kort"), MASK)
        self.assertEqual(mask_value(SECRET), MASKED)

    def test_rpc_returns_the_masked_value(self):
        spec = {"key": {}, "display_value": {}}
        domain = [("key", "=", SECRET_KEY)]
        self._assert_masked("read", [self.secret.id], ["key", "display_value"])
        self._assert_masked("web_read", [self.secret.id], specification=spec)
        self._assert_masked("web_search_read", domain, spec)
        self._assert_masked("export_data", [self.secret.id], ["key", "display_value"])
        self._assert_masked("set_param", SECRET_KEY, SECRET)
        # Without a field list the value is left out
        self.assertNotIn(SECRET, json.dumps(self._rpc("read", [self.secret.id])))

    def test_rpc_refuses_the_real_value(self):
        by_value = [("value", "=like", "Super%")]
        self._assert_refused("read", [self.secret.id], ["value"])
        self._assert_refused("export_data", [self.secret.id], ["key", "value"])
        self._assert_refused("search_read", by_value, ["key"])
        self._assert_refused("search_read", [], ["key"], order="value")
        self._assert_refused("formatted_read_group", [], ["value"], ["__count"])
        self._assert_refused("get_param", SECRET_KEY)

    def test_caller_cannot_declare_a_secret_harmless(self):
        """Values sent by the caller must not decide what is masked."""
        fake = {"is_secret": False}
        spec = {"display_value": {}}
        for method, args in (
            ("web_save", ([self.secret.id], fake, spec)),
            ("web_save", ([self.secret.id], fake, {"value": {}})),
            ("onchange", ([self.secret.id], fake, ["is_secret"], spec)),
            ("onchange", ([self.secret.id], {"key": "harmless"}, ["key"], spec)),
        ):
            answer = self._rpc(method, *args)
            self.assertNotIn(SECRET, json.dumps(answer), f"{method} {args}")

    def test_secret_cannot_be_moved_to_a_readable_key(self):
        self._assert_refused("copy", [self.secret.id], {"key": "harmless"})
        self._assert_refused("write", [self.secret.id], {"key": "harmless"})
        answer = self._rpc(
            "onchange",
            [self.secret.id],
            {"key": "harmless"},
            ["key"],
            {"key": {}, "display_value": {}},
        )
        self.assertNotIn(SECRET, json.dumps(answer))
        self.assertFalse(self.sudo_params.search([("key", "=", "harmless")]))

    def test_python_code_still_gets_the_real_value(self):
        self.assertEqual(self.sudo_params.get_param(SECRET_KEY), SECRET)
        with self.assertRaises(AccessError):
            self.secret.read(["value"])

    def test_saving_the_unchanged_mask_keeps_the_secret(self):
        with Form(self.secret) as form:
            self.assertEqual(form.display_value, MASKED)
        self.secret.web_save({"display_value": MASKED}, {"display_value": {}})
        self.assertEqual(self.secret.sudo().value, SECRET)

    def test_saving_an_edited_mask_is_refused(self):
        with self.assertRaises(UserError):
            self.secret.write({"display_value": MASKED + "x"})

    def test_mask_is_never_stored_as_a_secret(self):
        with self.assertRaises(UserError):
            self.params.set_param(SECRET_KEY, MASKED)
        with self.assertRaises(UserError):
            self.params.create({"key": "new_api_token", "value": MASKED})
        with self.assertRaises(UserError):
            self.params.create({"key": "new_api_token", "display_value": MASKED})
        with self.assertRaises(UserError):
            self.plain.write({"key": "new_api_token", "value": MASKED})
        self.assertEqual(self.sudo_params.get_param(SECRET_KEY), SECRET)

    def test_secret_accepts_a_number(self):
        self.secret.write({"value": 12345678})
        self.assertEqual(self.secret.sudo().value, "12345678")

    def test_secret_can_be_replaced(self):
        with Form(self.secret) as form:
            form.display_value = "NyttHemligtVarde999"
        self.assertEqual(self.sudo_params.get_param(SECRET_KEY), "NyttHemligtVarde999")

    def test_ordinary_parameters_are_shown_and_edited(self):
        self.assertEqual(self.plain.display_value, PLAIN)
        with Form(self.plain) as form:
            form.display_value = "http://other.example.com"
        self.assertEqual(self.plain.value, "http://other.example.com")

    def test_parameter_can_be_created(self):
        with Form(self.params) as form:
            form.key = "ny_nyckel"
            form.display_value = "42"
        self.assertEqual(self.sudo_params.get_param("ny_nyckel"), "42")

    def test_changing_the_key_keeps_the_typed_value(self):
        with Form(self.params) as form:
            form.display_value = "42"
            form.key = "ny_nyckel"
            self.assertEqual(form.display_value, "42")
        self.assertEqual(self.sudo_params.get_param("ny_nyckel"), "42")
        with Form(self.plain) as form:
            form.display_value = "http://other.example.com"
            form.key = "other_base_url"
        self.assertEqual(
            self.sudo_params.get_param("other_base_url"), "http://other.example.com"
        )

    def test_parameter_renamed_to_a_secret_key_becomes_masked(self):
        self.assertEqual(self.plain.display_value, PLAIN)
        self.plain.web_save({"key": "renamed_api_token"}, {"display_value": {}})
        self.assertEqual(self.plain.display_value, mask_value(PLAIN))

    def test_hooks_in_other_modules_can_read_their_parameter(self):
        """sale and analytic read .value of their own keys inside write()."""
        keys = ("sale.async_emails", "analytic.project_plan")
        params = self.params.search([("key", "in", keys)])
        if not params:
            self.skipTest("Neither sale nor analytic is installed")
        # analytic itself requires access to the plans
        group = self.env.ref(
            "analytic.group_analytic_accounting", raise_if_not_found=False
        )
        if group:
            self.admin.group_ids += group
        for param in params:
            new = "True"
            if param.key == "analytic.project_plan":
                plan = self.env["account.analytic.plan"].sudo()
                new = str(plan.create({"name": "Ny plan"}).id)
            param.web_save({"display_value": new}, {"display_value": {}})
            self.assertEqual(param.sudo().value, new)
