"""Quota logic: limits, per-user accounting, exceeding, and how quota is freed.

The portal's quota is not a calendar-period allowance: it is the live sum of a
user's *active* request sizes (pending/approved/grabbed/downloading/completed).
Quota is "reset" when rows leave those statuses: an admin deny, a failed grab,
or the retention cleanup after RETENTION_DAYS. These tests pin all of that down.
"""
import unittest
from unittest import mock

import plex_download_portal.background as background
import plex_download_portal.config as config
import plex_download_portal.handlers as handlers
from plex_download_portal.quota import ACTIVE_STATUSES, user_active_bytes

from support import MEMBER_ID, OTHER_ID, PortalTestCase, request, session

GB = config.GB


class QuotaAccountingTests(PortalTestCase):
    def test_empty_user_has_zero_usage(self):
        self.assertEqual(user_active_bytes(MEMBER_ID), 0)
        self.assertEqual(user_active_bytes("nobody"), 0)

    def test_active_statuses_all_count(self):
        for i, status in enumerate(ACTIVE_STATUSES):
            self.insert_request(MEMBER_ID, 100, status=status, title=f"t{i}")
        self.assertEqual(user_active_bytes(MEMBER_ID), 100 * len(ACTIVE_STATUSES))

    def test_inactive_statuses_do_not_count(self):
        self.insert_request(MEMBER_ID, 500, status="pending")
        for status in ("denied", "failed", "deleted"):
            self.insert_request(MEMBER_ID, 10_000, status=status, title=status)
        self.assertEqual(user_active_bytes(MEMBER_ID), 500)

    def test_accounting_is_per_user(self):
        self.insert_request(MEMBER_ID, 300, status="completed")
        self.insert_request(OTHER_ID, 7_000, status="downloading")
        self.assertEqual(user_active_bytes(MEMBER_ID), 300)
        self.assertEqual(user_active_bytes(OTHER_ID), 7_000)
        # int and str ids resolve to the same user (rows store TEXT plex_id)
        self.assertEqual(user_active_bytes(int(MEMBER_ID)), 300)

    def test_quota_bytes_derived_from_quota_gb(self):
        self.assertEqual(config.QUOTA_BYTES, int(config.QUOTA_GB * GB))


class QuotaEnforcementTests(PortalTestCase):
    """POST /api/request enforces `used + size > QUOTA_BYTES` server-side."""

    def setUp(self):
        super().setUp()
        self.patch(handlers, "QUOTA_GB", 1.0)
        self.patch(handlers, "QUOTA_BYTES", 1 * GB)
        self.patch(handlers, "REQUIRE_APPROVAL", True)
        self.member = session(MEMBER_ID, name="bob")

    def req(self, size, sess=None, title="item"):
        return request("POST", "/api/request",
                       {"guid": f"magnet:{title}", "indexerId": 1, "title": title, "size": size},
                       sess=sess or self.member)

    def test_under_limit_is_accepted_and_counted(self):
        r = self.req(600 * 1024 ** 2)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json()["status"], "pending")
        self.assertEqual(user_active_bytes(MEMBER_ID), 600 * 1024 ** 2)

    def test_exactly_at_limit_is_accepted(self):
        self.req(GB // 2)
        r = self.req(GB - GB // 2)
        self.assertEqual(r.status, 200)
        self.assertEqual(user_active_bytes(MEMBER_ID), GB)

    def test_one_byte_over_limit_is_rejected(self):
        self.req(GB // 2)
        r = self.req(GB - GB // 2 + 1)
        self.assertEqual(r.status, 403)
        self.assertIn("Over quota", r.json()["error"])
        self.assertIn("1 GB limit", r.json()["error"])
        self.assertEqual(user_active_bytes(MEMBER_ID), GB // 2, "rejected request must not be stored")

    def test_single_item_larger_than_quota_is_rejected(self):
        r = self.req(2 * GB)
        self.assertEqual(r.status, 403)
        self.assertEqual(user_active_bytes(MEMBER_ID), 0)

    def test_other_users_usage_does_not_count_against_me(self):
        self.insert_request(OTHER_ID, 5 * GB, status="completed")
        r = self.req(GB)
        self.assertEqual(r.status, 200)

    def test_denied_request_frees_quota(self):
        self.req(GB, title="a")
        self.assertEqual(self.req(1, title="b").status, 403)
        rid = self.row(1)["id"]
        admin = session(config.ADMIN_PLEX_ID, name="admin")
        self.assertEqual(request("POST", "/api/deny", {"id": rid}, sess=admin).status, 200)
        self.assertEqual(user_active_bytes(MEMBER_ID), 0)
        self.assertEqual(self.req(GB, title="c").status, 200)

    def test_failed_grab_frees_quota(self):
        rid = self.insert_request(MEMBER_ID, GB, status="failed")
        self.assertIsNotNone(self.row(rid))
        self.assertEqual(self.req(GB).status, 200)

    def test_api_me_and_my_report_usage(self):
        self.req(100)
        me = request("GET", "/api/me", sess=self.member).json()
        self.assertEqual((me["quota_gb"], me["used_bytes"]), (1.0, 100))
        my = request("GET", "/api/my", sess=self.member).json()
        self.assertEqual((my["quota_gb"], my["used_bytes"]), (1.0, 100))
        self.assertEqual([d["status"] for d in my["downloads"]], ["pending"])

    def test_unauthenticated_request_is_rejected_before_quota(self):
        r = request("POST", "/api/request", {"guid": "g", "indexerId": 1, "size": 1})
        self.assertEqual(r.status, 401)

    def test_admin_users_view_reports_active_bytes(self):
        request("GET", "/api/me", sess=self.member)  # upserts the users row
        self.req(250)
        self.insert_request(MEMBER_ID, 9_999, status="denied")
        admin = session(config.ADMIN_PLEX_ID, name="admin")
        users = request("GET", "/api/users", sess=admin).json()
        me = [u for u in users["users"] if u["plex_id"] == MEMBER_ID][0]
        self.assertEqual((me["active_bytes"], me["req_count"]), (250, 2))


class _Stop(Exception):
    pass


class RetentionCleanupTests(PortalTestCase):
    """cleanup_loop() expires completed rows older than RETENTION_DAYS and frees quota."""

    def run_cleanup_once(self, now):
        fake_time = mock.Mock()
        fake_time.time.return_value = now
        fake_time.sleep.side_effect = _Stop
        with mock.patch.object(background, "time", fake_time), \
             mock.patch.object(background, "notify_async", mock.Mock()), \
             mock.patch.object(background, "QBIT_USER", ""):
            with self.assertRaises(_Stop):
                background.cleanup_loop()

    def test_old_completed_rows_are_deleted_and_quota_freed(self):
        now = 1_800_000_000
        old = now - (background.RETENTION_DAYS * 86400 + 1)
        fresh = now - (background.RETENTION_DAYS * 86400 - 3600)
        r_old = self.insert_request(MEMBER_ID, 400, status="completed", title="old",
                                    completed_at=old, updated_at=old)
        r_new = self.insert_request(MEMBER_ID, 300, status="completed", title="new",
                                    completed_at=fresh, updated_at=fresh)
        r_pend = self.insert_request(MEMBER_ID, 200, status="pending", title="pend",
                                     created_at=old, updated_at=old)
        self.assertEqual(user_active_bytes(MEMBER_ID), 900)
        self.run_cleanup_once(now)
        self.assertEqual(self.row(r_old)["status"], "deleted")
        self.assertEqual(self.row(r_new)["status"], "completed")
        self.assertEqual(self.row(r_pend)["status"], "pending", "only completed rows expire")
        self.assertEqual(user_active_bytes(MEMBER_ID), 500)
        self.assertIn("cleanup", self.audit_events(MEMBER_ID))

    def test_cleanup_falls_back_to_updated_at(self):
        now = 1_800_000_000
        old = now - (background.RETENTION_DAYS * 86400 + 10)
        rid = self.insert_request(MEMBER_ID, 1, status="completed", completed_at=None, updated_at=old)
        self.run_cleanup_once(now)
        self.assertEqual(self.row(rid)["status"], "deleted")


if __name__ == "__main__":
    unittest.main()
