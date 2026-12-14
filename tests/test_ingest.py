#!/usr/bin/env python3
"""Tests for the ingest pipeline. Runs entirely against a temp copy of the
catalog data -- never touches the real data/ or local/ directories.

Run with: python3 -m unittest tests.test_ingest -v
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
REAL_DIGESTS_DIR = Path.home() / ".claude" / "digests"
MONTHLY_DIGESTS = [
    Path("/Users/neel/Downloads/Claude Sandbox/90 Library/Critical Care Digests/2026-06/June-2026-critical-care-digest.md"),
    Path("/Users/neel/Downloads/Claude Sandbox/90 Library/Critical Care Digests/2026-07/July-2026-critical-care-digest.md"),
]

# These two suites read corpora that live on the maintainer's machine, not in
# the repo. On a GitHub runner they cannot pass, and failing there turned the
# Validate workflow red on EVERY push (2026-09-06, -07, -14) until it was just
# noise. Skip when the corpus is absent; still hard-fail where it exists.
HAVE_WEEKLY_CORPUS = len(glob.glob(str(REAL_DIGESTS_DIR / "pubmed-*.md"))) > 0
HAVE_MONTHLY_CORPUS = all(p.exists() for p in MONTHLY_DIGESTS)
NO_WEEKLY = "local weekly digest corpus not present (~/.claude/digests)"
NO_MONTHLY = "local monthly digest corpus not present (Claude Sandbox)"

sys.path.insert(0, str(SCRIPTS))

import catalog_io  # noqa: E402
import ingest_common as ic  # noqa: E402
import ingest_weekly  # noqa: E402
import ingest_monthly  # noqa: E402
import add_doi  # noqa: E402
import sections  # noqa: E402

# ---------------------------------------------------------------------------
# Canned resolve() stub metadata, keyed by normalized DOI.
# ---------------------------------------------------------------------------
CANNED = {
    "10.1097/mat.0000000000002822": dict(
        doi="10.1097/MAT.0000000000002822", pmid="42638325",
        title="The Unknown Others of Neonatal Respiratory Extracorporeal Membrane Oxygenation",
        authors=["Rose AT", "Lakhani A", "Conroy S"], journal="ASAIO J", year=2026,
        pub_date="2026-08-20", pub_types=["Journal Article"],
        url="https://doi.org/10.1097/MAT.0000000000002822",
        abstract="Fixture abstract for the neonatal ECMO reclassification study.",
    ),
    "10.1186/s13054-026-06213-4": dict(
        doi="10.1186/s13054-026-06213-4", pmid="42661221",
        title="Left ventricular unloading during VA-ECMO for refractory cardiogenic shock",
        authors=["Dettling A", "Saura O"], journal="Crit Care", year=2026,
        pub_date="2026-08-21", pub_types=["Journal Article", "Multicenter Study"],
        url="https://doi.org/10.1186/s13054-026-06213-4",
        abstract="Fixture abstract for the LV unloading target-trial emulation.",
    ),
    "10.1002/resp.70304": dict(
        doi="10.1002/resp.70304", pmid="42644455",
        title="Comparison of Efficacy Between NIV and HFNC in Acute Pulmonary Edema",
        authors=["Huang Q", "Niu J"], journal="Respirology", year=2026,
        pub_date="2026-08-22", pub_types=["Journal Article"],
        url="https://doi.org/10.1002/resp.70304",
        abstract="Fixture abstract for the NIV vs HFNC cohort.",
    ),
    "10.1007/s00134-026-08595-z": dict(
        doi="10.1007/s00134-026-08595-z", pmid="42658259",
        title="Balancing lung and brain: physiological strategies for ARDS management in acute brain injury",
        authors=["Robba C", "Romero-Garcia N"], journal="Intensive Care Med", year=2026,
        pub_date="2026-08-24", pub_types=["Journal Article", "Review"],
        url="https://doi.org/10.1007/s00134-026-08595-z",
        abstract="Fixture abstract for the lung-brain ARDS review.",
    ),
    "42584187": dict(
        doi="10.9999/fixture.pmidonly.1", pmid="42584187",
        title="The Association Between Obesity and ICU Duration in Pediatric Critical Asthma",
        authors=["Nobody N"], journal="Pediatr Crit Care Med", year=2026,
        pub_date="2026-08-01", pub_types=["Journal Article"],
        url="https://doi.org/10.9999/fixture.pmidonly.1",
        abstract="Fixture abstract for the PMID-only (no DOI in markdown) block.",
    ),
    "10.9999/fixture.borderline.1": dict(
        doi="10.9999/fixture.borderline.1", pmid="90000001",
        title="A fixture-only borderline paper that should NOT be ingested",
        authors=["Nobody N"], journal="Fixture J", year=2099,
        pub_date="2099-01-01", pub_types=["Journal Article"],
        url="https://doi.org/10.9999/fixture.borderline.1", abstract=None,
    ),
    "10.9999/fixture.badheading.1": dict(
        doi="10.9999/fixture.badheading.1", pmid="90000002",
        title="A fixture paper under an unrecognized heading",
        authors=["Nobody N"], journal="Fixture Journal", year=2099,
        pub_date="2099-01-01", pub_types=["Journal Article"],
        url="https://doi.org/10.9999/fixture.badheading.1", abstract=None,
    ),
}


def stub_resolve(identifier: str) -> dict:
    key = catalog_io.norm_doi(identifier)
    if key in CANNED:
        return dict(CANNED[key])
    return {}


def file_hashes(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


class TempCatalogTestCase(unittest.TestCase):
    """Base class: copies data/ and local/ into a tempdir and monkeypatches
    catalog_io's module-level path constants to point there."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ccrl_test_")
        self.tmp_data = Path(self.tmp) / "data"
        self.tmp_local = Path(self.tmp) / "local"
        # Start from an EMPTY catalog so fixture DOIs (real DOIs) never collide with live data.
        self.tmp_data.mkdir(); self.tmp_local.mkdir()
        (self.tmp_data / "catalog.json").write_text("[]"); (self.tmp_local / "unverified.json").write_text("[]")
        (self.tmp_data / "digests.json").write_text("[]"); (self.tmp_data / "zotero_state.json").write_text("{}")

        self._orig_pub = catalog_io.PUB
        self._orig_loc = catalog_io.LOC
        self._orig_digests = catalog_io.DIGESTS
        self._orig_zstate = catalog_io.ZSTATE

        catalog_io.PUB = self.tmp_data / "catalog.json"
        catalog_io.LOC = self.tmp_local / "unverified.json"
        catalog_io.DIGESTS = self.tmp_data / "digests.json"
        catalog_io.ZSTATE = self.tmp_data / "zotero_state.json"

    def tearDown(self):
        catalog_io.PUB = self._orig_pub
        catalog_io.LOC = self._orig_loc
        catalog_io.DIGESTS = self._orig_digests
        catalog_io.ZSTATE = self._orig_zstate
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestWeeklyIngest(TempCatalogTestCase):
    def test_weekly_basic_ingest(self):
        n_added, n_merged, digest_id = ingest_weekly.run(
            str(FIXTURES / "pubmed-2099-01-04.md"), dry_run=False, resolve_fn=stub_resolve
        )
        self.assertEqual(n_added, 5)
        self.assertEqual(n_merged, 0)
        self.assertEqual(digest_id, "2099-W01")

        digests = catalog_io.load_digests()
        entry = next(d for d in digests if d["id"] == "2099-W01")
        self.assertEqual(len(entry["dois"]), 5)

        records = catalog_io.load_all()
        self.assertIn("10.1097/mat.0000000000002822", records)

        # PMID-only block (no DOI in markdown) resolved via resolve(pmid)
        pmid_only = records["10.9999/fixture.pmidonly.1"]
        self.assertEqual(pmid_only["pmid"], "42584187")

        # Borderline block is now ingested, tagged, with no non-empty impact
        # unless the block actually carried one.
        borderline = records["10.9999/fixture.borderline.1"]
        self.assertIn("borderline", borderline.get("tags") or [])
        self.assertIn("section-inferred", borderline.get("tags") or [])  # persisted so a later real heading can upgrade the section
        self.assertNotIn("_section_inferred", borderline,
                          "transient merge flag must never be persisted")

    def test_authors_always_a_list_when_resolver_has_none(self):
        """2026-12-13: a borderline bullet (no author line by design) whose DOI
        resolved to authors=[] was saved as authors=None and failed validate
        check1. Every persisted record must carry a list."""
        def no_author_resolve(identifier):
            meta = dict(stub_resolve(identifier))
            meta["authors"] = []
            return meta
        ingest_weekly.run(str(FIXTURES / "pubmed-2099-01-04.md"), dry_run=False,
                          resolve_fn=no_author_resolve)
        for doi, rec in catalog_io.load_all().items():
            self.assertIsInstance(rec.get("authors"), list, f"{doi}: {rec.get('authors')!r}")

    def test_weekly_idempotent_second_run(self):
        ingest_weekly.run(str(FIXTURES / "pubmed-2099-01-04.md"), dry_run=False, resolve_fn=stub_resolve)
        before = file_hashes(Path(self.tmp))

        n_added, n_merged, _ = ingest_weekly.run(
            str(FIXTURES / "pubmed-2099-01-04.md"), dry_run=False, resolve_fn=stub_resolve
        )
        after = file_hashes(Path(self.tmp))

        self.assertEqual(n_added, 0)
        self.assertEqual(n_merged, 5)
        self.assertEqual(before, after, "second run must be byte-identical")

    def test_weekly_malformed_raises_and_leaves_files_unchanged(self):
        before = file_hashes(Path(self.tmp))
        with self.assertRaises(SystemExit) as cm:
            ingest_weekly.main([str(FIXTURES / "pubmed-2099-01-04-MALFORMED.md")])
        self.assertNotEqual(cm.exception.code, 0)
        after = file_hashes(Path(self.tmp))
        self.assertEqual(before, after, "a parse failure must not touch any file")

    def test_weekly_pmid_only_block_resolves_doi_via_pmid(self):
        n_added, n_merged, _ = ingest_weekly.run(
            str(FIXTURES / "pubmed-2099-01-04.md"), dry_run=False, resolve_fn=stub_resolve
        )
        records = catalog_io.load_all()
        rec = records["10.9999/fixture.pmidonly.1"]
        self.assertEqual(rec["section"], "Misc")
        self.assertFalse(rec.get("tags"))

    def test_weekly_dry_run_pmid_unresolved_does_not_exit(self):
        # resolve stubbed to {} offline -- the PMID-only block's DOI cannot
        # be resolved, but --dry-run must report it and continue, not raise.
        n_added, n_merged, digest_id = ingest_weekly.run(
            str(FIXTURES / "pubmed-2099-01-04.md"), dry_run=True, resolve_fn=lambda ident: {}
        )
        self.assertEqual(digest_id, "2099-W01")
        # everything else in the fixture still resolves via doi.org links,
        # only the PMID-only block and (transitively) nothing else is skipped
        self.assertGreaterEqual(n_added, 4)


class TestDigestFormatDrift(TempCatalogTestCase):
    """Regression lock for the 2026-09-07 outage: the generator rendered papers
    as summary bullets under '## <Section>' and parked the real blocks under a
    non-canonical '## Full Archive' heading. Content was valid; shape was not.
    A permissive parser would have ingested ZERO papers and exited 0."""

    def test_drifted_layout_raises_and_writes_nothing(self):
        before = file_hashes(Path(self.tmp))
        with self.assertRaises(SystemExit) as cm:
            ingest_weekly.main([str(FIXTURES / "pubmed-2099-01-11-DRIFTED.md")])
        self.assertNotEqual(cm.exception.code, 0)
        self.assertEqual(file_hashes(Path(self.tmp)), before,
                         "a drifted digest must not mutate the catalog")

    def test_drift_guard_names_the_offending_section(self):
        text = open(FIXTURES / "pubmed-2099-01-11-DRIFTED.md", encoding="utf-8").read()
        with self.assertRaises(ingest_weekly.ParseFailure) as cm:
            ingest_weekly.parse_digest(text, "drifted-fixture")
        msg = str(cm.exception)
        self.assertIn("ECMO", msg)
        self.assertIn("drifted", msg.lower())

    def test_legitimately_empty_section_is_not_flagged_as_drift(self):
        """Negative control: 'Nothing this week' carries no DOI/PMID, so the
        guard must stay silent -- otherwise every quiet week becomes an outage."""
        text = (
            "# Critical-care literature digest — week of 2099-02-01\n\n"
            "## ECMO\n\n"
            "### 1. [Fixture paper](https://doi.org/10.9999/fixture.drift.2)\n"
            "**Fixture Journal, 2099, RCT** — Fixture A, et al.\n\n"
            "A take paragraph.\n\n"
            "**Practice impact:** Fixture.\n"
            "PMID: [99999002](https://pubmed.ncbi.nlm.nih.gov/99999002/)\n"
            "Tag: [ ]\n\n"
            "## Renal\n\nNothing this week.\n"
        )
        _id, _date, _title, papers = ingest_weekly.parse_digest(text, "empty-section-fixture")
        self.assertEqual(len(papers), 1)

    _ONE_PAPER = (
        "# Critical-care literature digest — week of 2099-02-08\n\n"
        "## ECMO\n\n"
        "### 1. [Fixture paper](https://doi.org/10.9999/fixture.trailer.1)\n"
        "**Fixture Journal, 2099, RCT** — Fixture A, et al.\n\n"
        "A take paragraph.\n\n"
        "**Practice impact:** Fixture.\n"
        "PMID: [99999003](https://pubmed.ncbi.nlm.nih.gov/99999003/)\n"
        "Tag: [ ]\n\n"
    )

    def test_unknown_commentary_section_is_skipped(self):
        """2026-12-13: the generator added '## Improvement proposals' (prose, no
        DOI/PMID) and the strict heading check failed the whole ingest. Any
        unknown heading whose body carries no paper content is commentary."""
        text = self._ONE_PAPER + (
            "## Improvement proposals\n"
            "- Section agents scored RCTs as Journal Article → add a rule.\n\n"
            "## Some Future Note Nobody Planned\n"
            "Free prose with no identifiers.\n"
        )
        _id, _date, _title, papers = ingest_weekly.parse_digest(text, "trailer-fixture")
        self.assertEqual(len(papers), 1)

    def test_unknown_section_with_papers_still_fails(self):
        """Negative control: an unknown heading that DOES carry a DOI/PMID is a
        renamed paper section, and silently skipping it would drop papers."""
        text = self._ONE_PAPER + (
            "## Pulmonary Hypertension\n\n"
            "### 2. [Other paper](https://doi.org/10.9999/fixture.trailer.2)\n"
            "PMID: [99999004](https://pubmed.ncbi.nlm.nih.gov/99999004/)\n"
        )
        with self.assertRaises(ingest_weekly.ParseFailure) as cm:
            ingest_weekly.parse_digest(text, "renamed-section-fixture")
        self.assertIn("Pulmonary Hypertension", str(cm.exception))


class TestMonthlyIngest(TempCatalogTestCase):
    def test_monthly_new_plus_merge(self):
        # Seed the shared DOI via the weekly ingest first.
        ingest_weekly.run(str(FIXTURES / "pubmed-2099-01-04.md"), dry_run=False, resolve_fn=stub_resolve)

        n_added, n_merged, digest_id = ingest_monthly.run(
            str(FIXTURES / "Test-2099-critical-care-digest.md"), dry_run=False,
            dois_file=None, resolve_fn=stub_resolve,
        )
        self.assertEqual(digest_id, "2099-01")
        self.assertEqual(n_added, 1)
        self.assertEqual(n_merged, 1)

        records = catalog_io.load_all()
        shared = records["10.1097/mat.0000000000002822"]
        self.assertEqual(sorted(shared["digests"]), ["2099-01", "2099-W01"])

    def test_monthly_shared_doi_take_only_set_if_empty(self):
        ingest_weekly.run(str(FIXTURES / "pubmed-2099-01-04.md"), dry_run=False, resolve_fn=stub_resolve)
        records = catalog_io.load_all()
        weekly_take = records["10.1097/mat.0000000000002822"]["take"]
        self.assertTrue(weekly_take, "weekly ingest should have set a non-empty take")

        ingest_monthly.run(
            str(FIXTURES / "Test-2099-critical-care-digest.md"), dry_run=False,
            dois_file=None, resolve_fn=stub_resolve,
        )
        records = catalog_io.load_all()
        self.assertEqual(records["10.1097/mat.0000000000002822"]["take"], weekly_take,
                          "monthly ingest must not overwrite an already-set take")

    def test_monthly_bad_heading_raises_zero_rows_written(self):
        before_count = len(catalog_io.load_all())
        with self.assertRaises(SystemExit) as cm:
            ingest_monthly.main([str(FIXTURES / "Test-2099-BADHEADING.md")])
        self.assertNotEqual(cm.exception.code, 0)
        after_count = len(catalog_io.load_all())
        self.assertEqual(before_count, after_count)
        self.assertNotIn("10.9999/fixture.badheading.1", catalog_io.load_all())


    def test_monthly_unknown_commentary_section_is_skipped(self):
        """Mirror of the weekly 2026-12-13 fix: an unknown heading with no
        paper entry, DOI or PMID is commentary and must not fail the ingest.
        (test_monthly_bad_heading_raises_zero_rows_written is the negative
        control: an unknown heading that carries a paper still fails.)"""
        text = (
            "# Critical-Care Literature Digest — February 2099\n\n"
            "## ECMO\n\n"
            "[A fixture monthly paper title](https://doi.org/10.9999/fixture.mtrailer.1) — Fixture Journal\n"
            "A take.\n\n"
            "## Improvement proposals\n"
            "- Tighten the borderline cap next month.\n\n"
            "## Notes Nobody Planned\n"
            "Free prose, no identifiers.\n"
        )
        path = Path(self.tmp) / "Test-2099-02-commentary.md"
        path.write_text(text, encoding="utf-8")
        _n_added, _n_merged, digest_id = ingest_monthly.run(
            str(path), dry_run=True, dois_file=None, resolve_fn=stub_resolve)
        self.assertEqual(digest_id, "2099-02")


class TestAddDoi(TempCatalogTestCase):
    def test_add_doi_manual_source_and_section_inference(self):
        rec = add_doi.run(
            "10.1097/MAT.0000000000002822", section=None, take="",
            digest_id=None, resolve_fn=stub_resolve,
        )
        self.assertEqual(rec["source"], "manual")
        self.assertEqual(rec["section"], "ECMO",
                          "title contains 'extracorporeal' -> should infer ECMO")


class TestSections(unittest.TestCase):
    def test_respiratory_ards_count_suffix_alias(self):
        self.assertEqual(sections.canonical("## Respiratory & ARDS (5)"), "Respiratory/ARDS")


class TestBorderlineAndPracticeChanging(TempCatalogTestCase):
    def test_real_section_wins_over_inferred_regardless_of_order(self):
        # Practice-changing (inferred section) appears before the real ECMO
        # section in every production file, so a same-DOI duplicate must let
        # the later, real-section upsert win.
        inferred_first = {
            "doi": "10.1097/mat.0000000000002822", "title": "x", "source": "weekly",
            "_section_inferred": True,
        }
        real_second = {
            "doi": "10.1097/mat.0000000000002822", "title": "x", "source": "weekly",
            "section": "ECMO", "_section_inferred": False,
        }
        records = {}
        # inferred creates the record with a keyword-guessed section
        inferred_first["section"] = "Misc"
        ic.upsert(records, dict(inferred_first), "2099-W01")
        self.assertEqual(records["10.1097/mat.0000000000002822"]["section"], "Misc")
        # the real section entry must override it
        ic.upsert(records, dict(real_second), "2099-W01")
        self.assertEqual(records["10.1097/mat.0000000000002822"]["section"], "ECMO")
        self.assertFalse(records["10.1097/mat.0000000000002822"]["_section_inferred"])


@unittest.skipUnless(HAVE_WEEKLY_CORPUS, NO_WEEKLY)
class TestRealDigestDryRun(unittest.TestCase):
    """Runs ingest_weekly --dry-run against all 15 real pubmed-*.md digests,
    offline (resolve stubbed to {}). Does NOT touch the temp/real catalog --
    dry-run performs no writes."""

    # No hardcoded file count: a new digest lands every week, so asserting an
    # exact total made this test fail by design every Sunday. What actually
    # matters is that EVERY archived digest parses and yields papers.
    MIN_EXPECTED_FILES = 15

    def test_all_real_digests_parse_and_report_counts(self):
        files = sorted(glob.glob(str(REAL_DIGESTS_DIR / "pubmed-*.md")))
        self.assertGreaterEqual(
            len(files), self.MIN_EXPECTED_FILES,
            f"expected at least {self.MIN_EXPECTED_FILES} real digest files, "
            f"found {len(files)}: {files}")

        report = []
        for path in files:
            expected = None
            text = open(path, encoding="utf-8").read()
            try:
                digest_id, date, title, papers = ingest_weekly.parse_digest(text, path)
            except ingest_weekly.ParseFailure as e:
                report.append((os.path.basename(path), "PARSE FAILURE", str(e), expected))
                continue
            actual = len(papers)
            report.append((os.path.basename(path), actual, "ok", expected))

        print("\n--- weekly --dry-run parse counts (actual vs expected) ---")
        for name, actual, status, expected in report:
            match = "MATCH" if actual == expected else "DIFF"
            print(f"{name}: actual={actual} expected={expected} status={status} [{match}]")

        # The backfill consumes these exact files. A hard parse failure on any
        # one of them is a stop-the-line defect, so it must fail the suite --
        # the previous assertion (len(report) == 15) could never fail.
        failures = [(n, msg) for n, a, msg, _e in report if a == "PARSE FAILURE"]
        self.assertEqual(failures, [], f"real weekly digests failed to parse: {failures}")
        self.assertEqual(len(report), len(files))
        # Every archived digest must yield at least one paper. A zero-yield
        # parse is the silent-drift failure mode the guard in parse_digest()
        # exists to catch, so assert it here against the real corpus too.
        empty = [n for n, a, msg, _e in report if msg == "ok" and a == 0]
        self.assertEqual(empty, [], f"real weekly digests parsed to 0 papers: {empty}")


@unittest.skipUnless(HAVE_MONTHLY_CORPUS, NO_MONTHLY)
class TestRealMonthlyDigests(unittest.TestCase):
    """The two real monthly digests the backfill consumes must parse, and every
    '## ' heading must be either a canonical section or a declared trailer."""

    PATHS = MONTHLY_DIGESTS

    def test_monthly_headings_all_recognized(self):
        for path in self.PATHS:
            self.assertTrue(path.exists(), f"missing real monthly digest: {path}")
            text = path.read_text(encoding="utf-8")
            ingest_monthly.parse_header(text, str(path))
            for heading_raw, _body in ingest_monthly.split_sections(text):
                heading = heading_raw.strip()
                if ingest_monthly.is_trailer(heading):
                    continue
                sections.canonical(heading)  # raises ValueError if unknown

    def test_monthly_trailers_carry_no_papers(self):
        """Skipping a trailer must never drop a paper."""
        for path in self.PATHS:
            text = path.read_text(encoding="utf-8")
            for heading_raw, body in ingest_monthly.split_sections(text):
                if ingest_monthly.is_trailer(heading_raw.strip()):
                    entries = list(ingest_monthly.split_entries(body))
                    self.assertEqual(entries, [],
                                      f"trailer {heading_raw!r} in {path.name} carries {len(entries)} entries")

    def test_trailer_list_is_closed_not_a_prefix_match(self):
        self.assertTrue(ingest_monthly.is_trailer("Link audit"))
        self.assertTrue(ingest_monthly.is_trailer("  ACCURACY   AUDIT "))
        # a real section whose name merely starts with a trailer word is NOT swallowed
        self.assertFalse(ingest_monthly.is_trailer("Zotero exports and ECMO"))
        self.assertFalse(ingest_monthly.is_trailer("Renal"))
        self.assertFalse(ingest_monthly.is_trailer("Link audit findings"))


class TestAuthorShapeGuard(unittest.TestCase):
    """Regression: a prose blurb must never be written into `authors`.

    2026-09-14: the '## Borderline (worth a peek)' bullet layout fed its
    one-line blurb to the author parser, which comma-split it into fake
    creators. Zotero rejected one server-side ('creator name is too long to
    sync') and three catalog rows shipped to the site and the .ris/.bib/
    .csl.json exports with sentences as author names.
    """

    PROSE = [
        "Meta-analysis of 3 RCTs (n=431) found no significant improvement in "
        "functional outcome, DCI, or vasospasm with dexmedetomidine in aSAH",
        "Large Japanese registry (n=8,577) showing in-hospital cardiac arrest "
        "before Impella implantation carries higher 30-day mortality",
        "Prospective 6-center Chinese cohort (n=456) using serial Doppler-derived "
        "renal perfusion phenotyping found less persistent AKI",
        "single-center retrospective cohort, 2016-2024.",
        "[First author not listed in section metadata] et al. (single ICU; N=30)",
        "[authors not captured in this fetch pass - see PubMed record]",
        "Combined clinical cohort (121 CA patients) with rat models found BCAA",
    ]

    REAL = {
        "Rose AT, Lakhani A, Conroy S": ["Rose AT", "Lakhani A", "Conroy S"],
        "Zaulan O, Ginter DC, Mueller B, et al.": ["Zaulan O", "Ginter DC", "Mueller B"],
        # lowercase nobiliary particles are names, not prose
        "Blom FA, van Leuteren RW, de Jongh FH, et al.":
            ["Blom FA", "van Leuteren RW", "de Jongh FH"],
        # trailing (site; N=) annotation is stripped, names kept
        "Manning JC, Latour JM, Draper E, et al. (Curley MAQ; 10 English PICUs, N=326)":
            ["Manning JC", "Latour JM", "Draper E"],
        "van Herwerden MC et al. (12 Dutch hospitals; N=18,798)": ["van Herwerden MC"],
        # names running into a PMID link keep the names, drop the blurb
        "Titherington LM, Bottesi T, Guzzi F, et al. PMID: [42525046](https://x). Review":
            ["Titherington LM", "Bottesi T", "Guzzi F"],
    }

    def test_prose_never_becomes_authors(self):
        for blurb in self.PROSE:
            with self.subTest(blurb=blurb[:50]):
                self.assertIsNone(ingest_weekly.parse_authors(blurb))

    def test_real_author_lists_survive(self):
        for raw, expected in self.REAL.items():
            with self.subTest(raw=raw[:50]):
                self.assertEqual(ingest_weekly.parse_authors(raw), expected)

    def test_borderline_bullet_yields_no_authors(self):
        """End-to-end on the exact line that broke the 2026-09-14 Zotero sync."""
        digest = (
            "# Critical-care literature digest - week of 2099-01-01\n\n"
            "## Borderline (worth a peek)\n\n"
            "- [borderline] **DexSAH: Dexmedetomidine in Aneurysmal Subarachnoid "
            "Hemorrhage** - *Neurocrit Care, 2026, Journal Article.* Meta-analysis "
            "of 3 RCTs (n=431) found no significant improvement in functional "
            "outcome, DCI, or vasospasm with dexmedetomidine in aSAH. "
            "[PMID: 42711630](https://pubmed.ncbi.nlm.nih.gov/42711630/) "
            "[DOI](https://doi.org/10.1007/s12028-026-02644-7)\n"
        )
        _id, _date, _title, papers = ingest_weekly.parse_digest(digest, "<test>")
        self.assertTrue(papers, "borderline bullet should still yield a paper")
        for rec in papers:
            self.assertIsNone(
                rec["authors"],
                f"prose leaked into authors: {rec['authors']!r}")

    def test_no_author_token_is_zotero_length_hostile(self):
        """Zotero rejects creator names that are sentence-length."""
        for raw in list(self.REAL) + self.PROSE:
            for name in (ingest_weekly.parse_authors(raw) or []):
                self.assertLess(
                    len(name), 120,
                    f"author token too long for Zotero sync: {name!r}")


if __name__ == "__main__":
    unittest.main()
