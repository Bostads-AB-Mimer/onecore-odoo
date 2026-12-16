"""Session tokens of Keycloak users.

The session token is an HMAC over a set of res.users columns. Every column
in the set logs out every session of the user when it changes. A Keycloak
login writes a new oauth_access_token, so that column must not be in the set,
or a login on one device logs out the others. Archiving and a password change
must still log out everywhere.
"""
from odoo.exceptions import AccessDenied
from odoo.service.security import check_session
from odoo.tests import TransactionCase, tagged

SID = "fixed-session-id-for-tests"


class _Session(dict):
    """The parts of odoo.http.Session that check_session reads."""

    def __init__(self, uid, sid, session_token):
        super().__init__()
        self.uid = uid
        self.sid = sid
        self.session_token = session_token

    def _delete_old_sessions(self):
        pass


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

    def _session(self):
        """A session stamped the way a login stamps it."""
        token = self._token()
        self.assertTrue(token)
        return _Session(self.user.id, SID, token)

    def _is_valid(self, session):
        """What every request checks before it runs as the session's user."""
        self.env.flush_all()
        self.env.registry.clear_cache()
        return check_session(session, self.env)

    def test_a_second_login_keeps_the_first_session(self):
        self.assertEqual(self._signin("sub-session", "tok-1"), "session@mimer.nu")
        session = self._session()
        before = session.session_token

        self.assertEqual(self._signin("sub-session", "tok-2"), "session@mimer.nu")
        self.assertEqual(self.user.oauth_access_token, "tok-2")

        self.assertTrue(self._is_valid(session))
        # Accepted on the current hash, not converted from the legacy one.
        self.assertEqual(session.session_token, before)

    def test_archiving_the_user_logs_out_everywhere(self):
        self._signin("sub-session", "tok-1")
        session = self._session()

        self.user.active = False

        self.assertFalse(self._is_valid(session))

    def test_a_password_change_logs_out_everywhere(self):
        self._signin("sub-session", "tok-1")
        session = self._session()

        self.user.password = "a-new-Password-123"

        self.assertFalse(self._is_valid(session))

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
