"""Coverage for skills/verify-sources/scripts/resolve_citation.py.

NO NETWORK. Every test patches urllib.request.urlopen inside the module, so an
unmocked code path raises rather than quietly reaching the internet — that turns
"the suite makes no requests" from a convention into an enforced property.

Standard library only.
"""
from __future__ import annotations

import io
import json
import pathlib
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _load import load  # noqa: E402

rc = load("skills/verify-sources/scripts/resolve_citation.py")


class FakeResponse(io.BytesIO):
    """Minimal stand-in for the urlopen context manager."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def responder(mapping, default=None):
    """Return a urlopen replacement dispatching on a substring of the URL."""
    def _open(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        for needle, payload in mapping.items():
            if needle in url:
                if isinstance(payload, Exception):
                    raise payload
                return FakeResponse(json.dumps(payload).encode("utf-8"))
        if default is None:
            raise AssertionError(f"unexpected request to {url}")
        if isinstance(default, Exception):
            raise default
        return FakeResponse(json.dumps(default).encode("utf-8"))
    return _open


OPENALEX_OK = {
    "title": "Ileal-lymphoid-nodular hyperplasia",
    "authorships": [{"author": {"display_name": "A Wakefield"}}],
    "publication_year": 1998,
    "primary_location": {"source": {"display_name": "The Lancet"}},
    "is_retracted": True,
}
CROSSREF_CLEAN = {"message": {"title": ["A perfectly fine paper"]}}
OPENALEX_CLEAN = dict(OPENALEX_OK, is_retracted=False, title="A perfectly fine paper")


class TestCleanDoi(unittest.TestCase):
    def test_strips_url_prefixes(self):
        for form in ("https://doi.org/10.1/abc", "http://dx.doi.org/10.1/abc", "doi:10.1/abc"):
            with self.subTest(form=form):
                self.assertEqual(rc._clean_doi(form), "10.1/abc")

    def test_prefix_not_character_set(self):
        """'doi:' is stripped as a PREFIX — a DOI containing those letters survives."""
        self.assertEqual(rc._clean_doi("10.1/void-index"), "10.1/void-index")

    def test_empty(self):
        self.assertEqual(rc._clean_doi(None), "")


class TestResolveDoi(unittest.TestCase):
    def test_retracted_paper_flagged(self):
        with mock.patch.object(rc.urllib.request, "urlopen",
                               responder({"api.openalex.org": OPENALEX_OK})):
            out = rc.resolve_doi("10.1016/S0140-6736(97)11096-0", "")
        self.assertEqual(out["status"], "RETRACTED")
        self.assertTrue(out["is_retracted"])
        self.assertEqual(out["retraction_source"], "openalex:is_retracted")
        self.assertEqual(out["backend"], "openalex")

    def test_clean_paper_verified(self):
        with mock.patch.object(rc.urllib.request, "urlopen",
                               responder({"api.openalex.org": OPENALEX_CLEAN, "api.crossref.org": CROSSREF_CLEAN})):
            out = rc.resolve_doi("10.1/ok", "")
        self.assertEqual((out["status"], out["note"]), ("VERIFIED", ""))
        self.assertFalse(out["is_retracted"])
        self.assertEqual(out["journal"], "The Lancet")
        self.assertEqual(out["year"], 1998)

    def test_falls_back_to_crossref_when_openalex_misses(self):
        crossref = {"message": {"title": ["A CrossRef paper"],
                                "author": [{"given": "Ada", "family": "Smith"}],
                                "published": {"date-parts": [[2021, 3]]},
                                "container-title": ["Journal of Things"]}}
        with mock.patch.object(rc.urllib.request, "urlopen", responder({
                "api.openalex.org": urllib.error.HTTPError("u", 404, "nf", None, None),
                "api.crossref.org": crossref})):
            out = rc.resolve_doi("10.1/xref", "")
        self.assertEqual(out["backend"], "crossref")
        self.assertEqual(out["status"], "VERIFIED")
        self.assertEqual(out["year"], 2021)
        self.assertEqual(out["authors"], ["Ada Smith"])

    def test_crossref_retraction_detected(self):
        crossref = {"message": {"title": ["Retracted via CrossRef"],
                                "updated-by": [{"type": "retraction", "DOI": "10.1/notice"}]}}
        with mock.patch.object(rc.urllib.request, "urlopen", responder({
                "api.openalex.org": urllib.error.HTTPError("u", 404, "nf", None, None),
                "api.crossref.org": crossref})):
            out = rc.resolve_doi("10.1/retracted", "")
        self.assertEqual(out["status"], "RETRACTED")
        self.assertIn("crossref:updated-by", out["retraction_source"])

    def test_crossref_retraction_overrides_a_clean_openalex_record(self):
        crossref = {"message": {"updated-by": [{"type": "retraction", "DOI": "10.1/notice"}]}}
        with mock.patch.object(rc.urllib.request, "urlopen", responder({
                "api.openalex.org": OPENALEX_CLEAN, "api.crossref.org": crossref})):
            self.assertEqual(rc.resolve_doi("10.1/x", "")["status"], "RETRACTED")

    def test_correction_and_notice_are_flagged(self):
        """`update-to` sits on the notice and points at the work; it is not a retraction OF this DOI."""
        for update in ({"updated-by": [{"type": "correction", "DOI": "10.1/fix"}]},
                       {"update-to": [{"type": "retraction", "DOI": "10.1/old"}]}):
            with self.subTest(update=update), mock.patch.object(rc.urllib.request, "urlopen", responder({
                    "api.openalex.org": OPENALEX_CLEAN, "api.crossref.org": {"message": update}})):
                self.assertEqual(rc.resolve_doi("10.1/x", "")["status"], "FLAGGED")

    def test_doi_of_a_different_work_is_unverified(self):
        with mock.patch.object(rc.urllib.request, "urlopen", responder({
                "api.openalex.org": OPENALEX_CLEAN, "api.crossref.org": CROSSREF_CLEAN})):
            for wrong in ({"title": "Coral reef recovery"}, {"author": "Santos"}, {"year": 2015}):
                with self.subTest(wrong=wrong):
                    self.assertEqual(rc.resolve_doi("10.1/x", "", **wrong)["status"], "UNVERIFIED")
            right = rc.resolve_doi("10.1/x", "", title="A perfectly fine paper", author="Wakefield", year=1998)
            self.assertEqual(right["status"], "VERIFIED")

    def test_retraction_check_that_did_not_run_is_not_a_pass(self):
        """A 404 is an answer (a DataCite DOI, say); a failed request is not."""
        for crossref, record, status in (
                (OSError("timed out"), OPENALEX_CLEAN, "ERROR"),
                (urllib.error.HTTPError("u", 503, "busy", None, None), OPENALEX_CLEAN, "ERROR"),
                (urllib.error.HTTPError("u", 404, "nf", None, None), OPENALEX_CLEAN, "VERIFIED"),
                (OSError("timed out"), OPENALEX_OK, "RETRACTED")):
            with self.subTest(crossref=crossref, status=status), mock.patch.object(rc.urllib.request, "urlopen", responder({
                    "api.openalex.org": record, "api.crossref.org": crossref})):
                self.assertEqual(rc.resolve_doi("10.1/x", "")["status"], status)

    def test_empty_doi_is_not_verified(self):
        """Crossref answers /works/ with a list of works, not a 404."""
        with mock.patch.object(rc.urllib.request, "urlopen", responder({}, default={"message": {"items": []}})):
            self.assertEqual(rc.resolve_doi("https://doi.org/", "")["status"], "UNVERIFIED")

    def test_unresolvable_doi_stays_unverified(self):
        """A fabricated DOI must not come back VERIFIED."""
        err = urllib.error.HTTPError("u", 404, "not found", None, None)
        with mock.patch.object(rc.urllib.request, "urlopen", responder({}, default=err)):
            out = rc.resolve_doi("10.9999/definitely-made-up", "")
        self.assertEqual(out["status"], "UNVERIFIED")
        self.assertIn("unresolved", out["note"])
        self.assertIn("HTTP 404", out["note"])

    def test_network_failure_is_reported_not_raised(self):
        with mock.patch.object(rc.urllib.request, "urlopen",
                               responder({}, default=OSError("connection reset"))):
            out = rc.resolve_doi("10.1/x", "")
        self.assertEqual(out["status"], "ERROR", "a failed request says nothing about the citation")
        self.assertIn("connection reset", out["note"])


class TestCitationMatch(unittest.TestCase):
    def test_author_is_matched_as_a_whole_name(self):
        for cited in ("Hawking", "Hawking, Stephen", "Hawking, S. W.", "S. Hawking", "Hawking SW", "Stephen Hawking", "Hawking et al."):
            with self.subTest(cited=cited):
                self.assertTrue(rc.same_author(cited, ["Alice Smith", "Stephen W. Hawking"]))
        for cited in ("King", "Hawk", "Li", "Jane Hawking", "S. King"):
            with self.subTest(cited=cited):
                self.assertFalse(rc.same_author(cited, ["Alice Smith", "Stephen W. Hawking"]))
        self.assertTrue(rc.same_author("van der Berg", ["Jan van der Berg"]))

    def test_year_with_a_letter_or_no_digits(self):
        rec = {"resolved_title": "T", "authors": [], "year": 2020}
        self.assertEqual(rc.mismatch(rec, "", "", "2020a"), "")
        self.assertEqual(rc.mismatch(rec, "", "", "n.d."), "year")


class TestReverseLookup(unittest.TestCase):
    MATCH = dict(OPENALEX_CLEAN, publication_year=2024, authorships=[{"author": {"display_name": "Ada Smith"}}])

    def test_title_match_resolves_via_doi(self):
        search = {"results": [{"title": "A perfectly fine paper", "publication_year": 2024, "doi": "https://doi.org/10.1/found",
                               "authorships": [{"author": {"display_name": "Ada Smith"}}]}]}
        with mock.patch.object(rc.urllib.request, "urlopen", responder({
                "works?search=": search, "works/doi:": self.MATCH, "api.crossref.org": CROSSREF_CLEAN})):
            out = rc.reverse_lookup("A perfectly fine paper", "smith", 2024, "")
        self.assertEqual(out["status"], "VERIFIED")
        self.assertIn("matched via title reverse-lookup", out["note"])

    def test_the_record_behind_the_doi_must_match_too(self):
        search = {"results": [dict(self.MATCH, doi="10.1/found")]}
        with mock.patch.object(rc.urllib.request, "urlopen", responder({
                "works?search=": search, "works/doi:": dict(self.MATCH, title="Coral reef recovery"), "api.crossref.org": CROSSREF_CLEAN})):
            self.assertEqual(rc.reverse_lookup("A perfectly fine paper", "smith", 2024, "")["status"], "UNVERIFIED")

    def test_first_hit_with_another_title_is_not_accepted(self):
        """Without author or year, the title is the only evidence there is."""
        search = {"results": [{"title": "Fusarium Wilt of Banana", "publication_year": 2015, "doi": "10.1/banana",
                               "authorships": []}]}
        with mock.patch.object(rc.urllib.request, "urlopen", responder({
                "works?search=": search, "works/doi:": OPENALEX_CLEAN})):
            out = rc.reverse_lookup("Array programming with bananas", "", None, "")
        self.assertEqual(out["status"], "UNVERIFIED")
        self.assertIn("Fusarium", out["note"])

    def test_failed_search_is_an_error_not_a_fabrication(self):
        with mock.patch.object(rc.urllib.request, "urlopen", responder({}, default=OSError("reset"))):
            out = rc.reverse_lookup("Any title", "", None, "")
        self.assertEqual(out["status"], "ERROR")
        self.assertNotIn("fabricated", out["note"])

    def test_missing_subtitle_still_matches(self):
        self.assertTrue(rc.same_title("Attention Is Enough", "Attention is enough: a study of sequence models"))
        self.assertTrue(rc.same_title("深度学习在医学中的应用", "深度学习在医学中的应用：系统综述"))
        self.assertFalse(rc.same_title("Attention", "Attention deficit in adults"))
        self.assertFalse(rc.same_title("Effects of carbon", "Effects of carbonation in soft drinks"))
        self.assertFalse(rc.same_title("Deep learning", "Deep learning: a systematic review"), "too short to identify a work")

    def test_candidates_but_no_author_match_is_unverified(self):
        search = {"results": [{"title": "Some title", "publication_year": 2024, "doi": "10.1/other",
                               "authorships": [{"author": {"display_name": "Bo Jones"}}]}]}
        with mock.patch.object(rc.urllib.request, "urlopen",
                               responder({"works?search=": search})):
            out = rc.reverse_lookup("Some title", "smith", 2024, "")
        self.assertEqual(out["status"], "UNVERIFIED")
        self.assertIn("review manually", out["note"])

    def test_no_record_suggests_fabrication(self):
        """The headline failure mode this repository exists to catch."""
        with mock.patch.object(rc.urllib.request, "urlopen",
                               responder({"works?search=": {"results": []}})):
            out = rc.reverse_lookup("A title nobody ever wrote", "", "", "")
        self.assertEqual(out["status"], "UNVERIFIED")
        self.assertIn("likely fabricated", out["note"])

    def test_year_tolerance_of_one(self):
        search = {"results": [{"title": "A paper", "publication_year": 2023, "doi": "10.1/found",
                               "authorships": [{"author": {"display_name": "Ada Smith"}}]}]}
        with mock.patch.object(rc.urllib.request, "urlopen", responder({
                "works?search=": search, "works/doi:": dict(self.MATCH, title="A paper", publication_year=2023),
                "api.crossref.org": CROSSREF_CLEAN})):
            out = rc.reverse_lookup("A paper", "smith", 2024, "")
        self.assertEqual(out["status"], "VERIFIED")


class TestNoNetworkLeak(unittest.TestCase):
    """Proves the mocking strategy actually isolates the network.

    Note `_get` catches `Exception` broadly and converts every failure into an
    error tuple — by design, since any failure is a resolution miss. That means an
    AssertionError raised by the responder is swallowed rather than propagated, so
    the isolation is asserted on the returned error instead of on a raise.
    """

    def test_unexpected_url_is_intercepted_not_fetched(self):
        with mock.patch.object(rc.urllib.request, "urlopen", responder({})):
            data, err = rc._get("https://example.invalid/x", "")
        self.assertIsNone(data)
        self.assertIn("unexpected request", err)

    def test_no_contact_address_unless_given(self):
        self.assertNotIn("@", rc.user_agent(""))
        self.assertNotIn("mailto", rc._url("https://x", "", search="t"))

    def test_title_lookup_does_not_read_stdin(self):
        """Agents run this with stdin open; waiting on it hung the gate."""
        class Stdin(io.StringIO):
            def isatty(self):
                return False

            def __iter__(self):
                raise AssertionError("read stdin")

        with mock.patch.object(sys, "argv", ["x", "--title", "Any title"]), \
                mock.patch.object(sys, "stdin", Stdin()), mock.patch.object(sys, "stdout", io.StringIO()), \
                mock.patch.object(rc.urllib.request, "urlopen", responder({"works?search=": {"results": []}})):
            self.assertEqual(rc.main(), 1)

    def test_every_request_goes_through_get(self):
        """One patch point covers the module: all traffic funnels through _get."""
        import inspect
        source = inspect.getsource(rc)
        # urlopen appears exactly once — inside _get.
        self.assertEqual(source.count("urlopen("), 1)


if __name__ == "__main__":
    unittest.main()
