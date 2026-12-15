"""Session tokens of Keycloak users.

The session token is an HMAC over a set of res.users columns. Every column
in the set logs out every session of the user when it changes. A Keycloak
login writes a new oauth_access_token, so that column must not be in the set,
or a login on one device logs out the others. Archiving and a password change
must still log out everywhere.
"""
from odoo.exceptions import AccessDenied
from odoo.tests import TransactionCase, tagged

SID = "fixed-session-id-for-tests"


@tagged("onecore", "post_install", "-at_install")
class TestSessionToken(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = cls.env["auth.oauth.provider"].create(
            {
                "name": "Test Keycloak",
                "auth_endpoint": "https://auth.example/auth",
                "validation_endpoint": "https://auth.example/token",
                "data_endpoint": "https://auth.example/userinfo",
                "body": "Test login",
                "enabled": True,
            }
        )
        cls.user = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Session Person",
                    "login": "session@mimer.nu",
                    "email": "session@mimer.nu",
                    "group_ids": [(6, 0, [cls.env.ref("base.group_user").id])],
                    "oauth_provider_id": cls.provider.id,
                    "oauth_uid": "sub-session",
                }
            )
        )

    def _signin(self, subject, access_token):
        validation = {
            "user_id": subject,
            "email_verified": True,
            "email": "session@mimer.nu",
        }
        return self.env["res.users"]._auth_oauth_signin(
            self.provider.id,
            validation,
            {"access_token": access_token, "state": "{}"},
        )

    def _token(self):
        self.env.flush_all()
        self.env.registry.clear_cache()
        return self.user._compute_session_token(SID)

    def test_a_second_login_keeps_the_first_session(self):
        self.assertEqual(self._signin("sub-session", "tok-1"), "session@mimer.nu")
        before = self._token()
        self.assertTrue(before)

        self.assertEqual(self._signin("sub-session", "tok-2"), "session@mimer.nu")
        self.assertEqual(self.user.oauth_access_token, "tok-2")

        self.assertEqual(self._token(), before)

    def test_archiving_the_user_logs_out_everywhere(self):
        self._signin("sub-session", "tok-1")
        before = self._token()
        self.assertTrue(before)

        self.user.active = False

        self.assertNotEqual(self._token(), before)

    def test_a_password_change_logs_out_everywhere(self):
        self._signin("sub-session", "tok-1")
        before = self._token()
        self.assertTrue(before)

        self.user.password = "a-new-Password-123"

        self.assertNotEqual(self._token(), before)

    def test_login_checks_only_the_newest_access_token(self):
        self._signin("sub-session", "tok-1")
        self._signin("sub-session", "tok-2")
        as_user = self.user.with_user(self.user)

        result = as_user._check_credentials(
            {"type": "oauth_token", "token": "tok-2"}, {"interactive": True}
        )
        self.assertEqual(result["auth_method"], "oauth")
        self.assertEqual(result["uid"], self.user.id)

        with self.assertRaises(AccessDenied):
            as_user._check_credentials(
                {"type": "oauth_token", "token": "tok-1"}, {"interactive": True}
            )

    def test_session_token_fields_leave_out_the_access_token(self):
        fields = self.env["res.users"]._get_session_token_fields()

        self.assertLessEqual({"id", "login", "password", "active"}, fields)
        self.assertNotIn("oauth_access_token", fields)
