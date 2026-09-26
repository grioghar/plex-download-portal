"""Admin approval flow: pending -> approved/denied, admin gating, grab hand-off."""
import unittest
from unittest import mock

import plex_download_portal.config as config
import plex_download_portal.grab as grab
import plex_download_portal.handlers as handlers

from support import MEMBER_ID, OTHER_ID, PortalTestCase, request, session


class ApprovalTests(PortalTestCase):
    def setUp(self):
        super().setUp()
        self.patch(handlers, "REQUIRE_APPROVAL", True)
        self.do_grab = self.patch(handlers, "do_grab", mock.Mock(return_value=True))
        self.admin = session(config.ADMIN_PLEX_ID, name="admin")
        self.member = session(MEMBER_ID, name="bob")
        self.rid = self.insert_request(MEMBER_ID, 123, status="pending", title="Some.Release")

    # -- creation --
    def test_member_request_lands_pending_when_approval_required(self):
        r = request("POST", "/api/request",
                    {"guid": "g", "indexerId": 3, "title": "T", "size": 10, "protocol": "usenet"},
                    sess=self.member)
        self.assertEqual(r.status, 200)
        body = r.json()
        self.assertEqual(body["status"], "pending")
        row = self.row(body["id"])
        self.assertEqual((row["status"], row["plex_id"], row["protocol"], row["category"]),
                         ("pending", MEMBER_ID, "usenet", f"dlp-{MEMBER_ID}"))
        self.do_grab.assert_not_called()
        self.assertIn("request", self.audit_events(MEMBER_ID))

    def test_request_auto_grabs_when_approval_not_required(self):
        self.patch(handlers, "REQUIRE_APPROVAL", False)
        r = request("POST", "/api/request", {"guid": "g", "indexerId": 3, "title": "T", "size": 10},
                    sess=self.member)
        self.assertEqual(r.json()["status"], "approved")
        self.assertEqual(self.row(r.json()["id"])["status"], "approved")
        self.do_grab.assert_called_once()
        self.assertEqual(self.do_grab.call_args[0][0]["id"], r.json()["id"])

    # -- listing --
    def test_pending_queue_lists_only_pending_and_is_admin_only(self):
        self.insert_request(OTHER_ID, 5, status="denied", title="nope")
        self.assertEqual(request("GET", "/api/pending", sess=self.member).status, 403)
        self.assertEqual(request("GET", "/api/pending").status, 401)
        r = request("GET", "/api/pending", sess=self.admin)
        self.assertEqual(r.status, 200)
        self.assertEqual([p["id"] for p in r.json()["pending"]], [self.rid])

    # -- transitions --
    def test_admin_approve_moves_pending_to_approved_and_grabs(self):
        r = request("POST", "/api/approve", {"id": self.rid}, sess=self.admin)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json(), {"ok": True, "status": "approved"})
        row = self.row(self.rid)
        self.assertEqual(row["status"], "approved")
        self.assertEqual(row["decided_by"], "admin")
        self.assertIsNotNone(row["decided_at"])
        self.do_grab.assert_called_once()
        handed = self.do_grab.call_args[0][0]
        self.assertEqual((handed["id"], handed["status"]), (self.rid, "approved"),
                         "grab must receive the re-read, already-approved row")
        self.assertEqual(self.audit_events(config.ADMIN_PLEX_ID), ["approve"])
        self.notify.assert_called()

    def test_admin_deny_moves_pending_to_denied_without_grab(self):
        r = request("POST", "/api/deny", {"id": self.rid}, sess=self.admin)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json(), {"ok": True, "status": "denied"})
        row = self.row(self.rid)
        self.assertEqual((row["status"], row["decided_by"]), ("denied", "admin"))
        self.do_grab.assert_not_called()
        self.assertEqual(self.audit_events(config.ADMIN_PLEX_ID), ["deny"])

    def test_decision_is_final(self):
        request("POST", "/api/deny", {"id": self.rid}, sess=self.admin)
        r = request("POST", "/api/approve", {"id": self.rid}, sess=self.admin)
        self.assertEqual(r.status, 409)
        self.assertIn("already denied", r.json()["error"])
        self.assertEqual(self.row(self.rid)["status"], "denied")
        self.do_grab.assert_not_called()

    def test_approve_twice_is_conflict(self):
        request("POST", "/api/approve", {"id": self.rid}, sess=self.admin)
        r = request("POST", "/api/approve", {"id": self.rid}, sess=self.admin)
        self.assertEqual(r.status, 409)
        self.assertEqual(self.do_grab.call_count, 1)

    def test_only_pending_rows_can_be_decided(self):
        rid = self.insert_request(MEMBER_ID, 1, status="downloading", title="dl")
        self.assertEqual(request("POST", "/api/deny", {"id": rid}, sess=self.admin).status, 409)
        self.assertEqual(self.row(rid)["status"], "downloading")

    def test_unknown_or_missing_id(self):
        self.assertEqual(request("POST", "/api/approve", {"id": 99999}, sess=self.admin).status, 404)
        self.assertEqual(request("POST", "/api/approve", {}, sess=self.admin).status, 400)
        self.assertEqual(request("POST", "/api/approve", {"id": "abc"}, sess=self.admin).status, 400)
        self.assertEqual(request("POST", "/api/approve", b"not json", sess=self.admin).status, 400)

    # -- gating --
    def test_non_admin_cannot_approve_or_deny(self):
        for path in ("/api/approve", "/api/deny"):
            r = request("POST", path, {"id": self.rid}, sess=self.member)
            self.assertEqual(r.status, 403)
            self.assertEqual(r.json()["error"], "admin only")
        # even the requester themselves
        r = request("POST", "/api/approve", {"id": self.rid}, sess=session(MEMBER_ID, name="bob"))
        self.assertEqual(r.status, 403)
        self.assertEqual(self.row(self.rid)["status"], "pending")
        self.do_grab.assert_not_called()

    def test_admin_flag_in_cookie_is_not_enough_without_valid_signature(self):
        forged = session(OTHER_ID, name="mallory", admin=True)
        # a self-asserted admin=True *inside a validly signed cookie* is honoured by the
        # server only because sign() is server-side; a tampered token must be rejected.
        from plex_download_portal.auth import sign
        tok = sign(forged)
        tampered = tok[:-4] + ("AAAA" if not tok.endswith("AAAA") else "BBBB")
        r = request("POST", "/api/approve", {"id": self.rid},
                    headers={"Cookie": f"{config.COOKIE_NAME}={tampered}"})
        self.assertEqual(r.status, 401)
        self.assertEqual(self.row(self.rid)["status"], "pending")

    def test_expired_admin_session_is_rejected(self):
        r = request("POST", "/api/approve", {"id": self.rid},
                    sess=session(config.ADMIN_PLEX_ID, name="admin", exp_offset=-10))
        self.assertEqual(r.status, 401)

    def test_unauthenticated_cannot_decide(self):
        self.assertEqual(request("POST", "/api/approve", {"id": self.rid}).status, 401)
        self.assertEqual(request("POST", "/api/deny", {"id": self.rid}).status, 401)

    def test_blocked_admin_is_rejected(self):
        # _require() checks the block list before the admin flag
        with mock.patch.object(handlers, "is_blocked", lambda pid: str(pid) == config.ADMIN_PLEX_ID):
            r = request("POST", "/api/approve", {"id": self.rid}, sess=self.admin)
        self.assertEqual(r.status, 403)
        self.assertEqual(self.row(self.rid)["status"], "pending")

    def test_approve_over_quota_is_allowed_but_audited(self):
        self.patch(handlers, "QUOTA_BYTES", 100)
        rid = self.insert_request(MEMBER_ID, 500, status="pending", title="big")
        r = request("POST", "/api/approve", {"id": rid}, sess=self.admin)
        self.assertEqual(r.status, 200)
        self.assertEqual(self.row(rid)["status"], "approved")
        self.assertEqual(self.audit_events(config.ADMIN_PLEX_ID), ["approve_overquota", "approve"])


class ApprovedRequestProceedsTests(PortalTestCase):
    """After approval the real do_grab() runs: Prowlarr grab mocked, statuses checked."""

    def setUp(self):
        super().setUp()
        self.patch(grab, "notify_async", mock.Mock())
        self.admin = session(config.ADMIN_PLEX_ID, name="admin")
        self.rid = self.insert_request(MEMBER_ID, 10, status="pending", title="R", guid="guid-R", indexer_id=7)

    def test_approve_then_grab_succeeds_via_prowlarr(self):
        pg = self.patch(grab, "prowlarr_grab", mock.Mock(return_value=True))
        with mock.patch.object(handlers, "do_grab", grab.do_grab):
            r = request("POST", "/api/approve", {"id": self.rid}, sess=self.admin)
        self.assertEqual(r.status, 200)
        pg.assert_called_once_with("guid-R", 7)
        row = self.row(self.rid)
        self.assertEqual((row["status"], row["client"]), ("grabbed", "prowlarr"))
        self.assertEqual(self.audit_events(MEMBER_ID), ["grab"])

    def test_approve_then_grab_fails_marks_failed(self):
        self.patch(grab, "prowlarr_grab", mock.Mock(side_effect=OSError("prowlarr down")))
        self.patch(grab, "SAB_KEY", "")
        self.patch(grab, "QBIT_USER", "")
        with mock.patch.object(handlers, "do_grab", grab.do_grab):
            r = request("POST", "/api/approve", {"id": self.rid}, sess=self.admin)
        self.assertEqual(r.status, 200, "the approval itself succeeds; the grab is reported separately")
        self.assertEqual(self.row(self.rid)["status"], "failed")
        self.assertEqual(self.audit_events(MEMBER_ID), ["grab_error", "grab_failed"])

    def test_grab_falls_back_to_direct_qbit_add(self):
        self.patch(grab, "prowlarr_grab", mock.Mock(return_value=False))
        self.patch(grab, "QBIT_USER", "admin")
        add = self.patch(grab, "qbit_add_url", mock.Mock(return_value=True))
        with mock.patch.object(handlers, "do_grab", grab.do_grab):
            request("POST", "/api/approve", {"id": self.rid}, sess=self.admin)
        add.assert_called_once_with("guid-R", f"dlp-{MEMBER_ID}")
        row = self.row(self.rid)
        self.assertEqual((row["status"], row["client"]), ("grabbed", "qbit"))


if __name__ == "__main__":
    unittest.main()
