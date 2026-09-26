"""Signed-cookie auth, Plex/Tautulli membership (mocked), and the Prowlarr client (mocked)."""
import io
import json
import unittest
from unittest import mock

import plex_download_portal.auth as auth
import plex_download_portal.handlers as handlers
import plex_download_portal.prowlarr as prowlarr
from plex_download_portal.config import ADMIN_PLEX_ID

from support import MEMBER_ID, PortalTestCase, request, session


def _fake_urlopen(payload, code=200):
    """urlopen stand-in: every call gets a fresh file-like object with the given JSON body."""
    def _open(*a, **k):
        resp = io.BytesIO(json.dumps(payload).encode())
        resp.getcode = lambda: code
        resp.headers = {}
        return resp
    return mock.Mock(side_effect=_open)


class CookieTests(unittest.TestCase):
    def test_sign_verify_roundtrip(self):
        s = session(MEMBER_ID, name="bob")
        self.assertEqual(auth.verify(auth.sign(s)), s)

    def test_expired_token_is_rejected(self):
        self.assertIsNone(auth.verify(auth.sign(session(MEMBER_ID, exp_offset=-1))))

    def test_tampered_or_garbage_token_is_rejected(self):
        tok = auth.sign(session(MEMBER_ID))
        raw, sig = tok.rsplit(".", 1)
        self.assertIsNone(auth.verify(raw + ".AAAA"))
        self.assertIsNone(auth.verify(raw[:-2] + "zz." + sig))
        self.assertIsNone(auth.verify(""))
        self.assertIsNone(auth.verify("not-a-token"))


class MembershipTests(unittest.TestCase):
    def test_admin_is_member_without_tautulli(self):
        with mock.patch.object(auth.urllib.request, "urlopen", mock.Mock(side_effect=AssertionError("no net"))):
            self.assertTrue(auth.is_member({"id": int(ADMIN_PLEX_ID)}))

    def test_member_matched_by_id_or_email(self):
        users = {"response": {"data": [{"user_id": 42, "email": "Bob@Example.com"},
                                       {"user_id": 9, "email": ""}]}}
        with mock.patch.object(auth.urllib.request, "urlopen", _fake_urlopen(users)):
            self.assertTrue(auth.is_member({"id": 42, "email": "x@y"}))
            self.assertTrue(auth.is_member({"id": 1, "email": "bob@example.com"}))
            self.assertFalse(auth.is_member({"id": 1, "email": "nobody@example.com"}))
            self.assertFalse(auth.is_member({"id": 1, "email": ""}), "empty email never matches")

    def test_tautulli_failure_means_not_a_member(self):
        with mock.patch.object(auth.urllib.request, "urlopen", mock.Mock(side_effect=OSError("down"))):
            self.assertFalse(auth.is_member({"id": 42}))


class ProwlarrClientTests(unittest.TestCase):
    def test_search_normalises_results(self):
        raw = [{"guid": "g1", "indexerId": 2, "indexer": "idx", "title": "T", "size": "123",
                "seeders": 4, "leechers": 1, "protocol": "Torrent",
                "categories": [{"id": 2000, "name": "Movies"}, {"id": 5}, {"name": ""}], "infoUrl": "u"}]
        with mock.patch.object(prowlarr.urllib.request, "urlopen", _fake_urlopen(raw)) as uo:
            out = prowlarr.prowlarr_search("the query")
        self.assertEqual(out, [{"guid": "g1", "indexerId": 2, "indexer": "idx", "title": "T", "size": 123,
                                "seeders": 4, "leechers": 1, "protocol": "torrent",
                                "categories": ["Movies", "5"], "infoUrl": "u"}])
        req = uo.call_args[0][0]
        self.assertIn("query=the+query", req.full_url)
        self.assertEqual(req.get_header("X-api-key"), prowlarr.PROWLARR_KEY)

    def test_grab_posts_guid_and_indexer(self):
        with mock.patch.object(prowlarr.urllib.request, "urlopen", _fake_urlopen({}, code=201)) as uo:
            self.assertTrue(prowlarr.prowlarr_grab("g1", "7"))
        req = uo.call_args[0][0]
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), {"guid": "g1", "indexerId": 7})
        with mock.patch.object(prowlarr.urllib.request, "urlopen", _fake_urlopen({}, code=500)):
            self.assertFalse(prowlarr.prowlarr_grab("g1", 7))


class SearchRouteTests(PortalTestCase):
    def test_search_requires_auth_and_query(self):
        self.assertEqual(request("GET", "/api/search?q=x").status, 401)
        self.assertEqual(request("GET", "/api/search?q=", sess=session(MEMBER_ID)).status, 400)

    def test_search_returns_prowlarr_results_and_audits(self):
        with mock.patch.object(handlers, "prowlarr_search", mock.Mock(return_value=[{"guid": "g"}])) as ps:
            r = request("GET", "/api/search?q=hello+world", sess=session(MEMBER_ID))
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json(), {"results": [{"guid": "g"}], "count": 1})
        ps.assert_called_once_with("hello world")
        self.assertEqual(self.audit_events(MEMBER_ID), ["search"])

    def test_prowlarr_error_is_502(self):
        with mock.patch.object(handlers, "prowlarr_search", mock.Mock(side_effect=OSError("boom"))):
            r = request("GET", "/api/search?q=x", sess=session(MEMBER_ID))
        self.assertEqual(r.status, 502)
        self.assertIn("Prowlarr search failed", r.json()["error"])

    def test_healthz(self):
        r = request("GET", "/healthz")
        self.assertEqual(r.status, 200)
        self.assertTrue(r.json()["ok"])


if __name__ == "__main__":
    unittest.main()
