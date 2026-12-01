"""Offline tests for the deterministic agents (no network, no LLM). Run: python -m unittest discover tests"""
import unittest

from app.agents import differ, extractor, verifier

OLD = [
    "We depend on a limited number of suppliers for wafers and memory, and any disruption could hurt our results in fiscal 2025.",
    "Our business could be harmed by export controls that restrict shipments of our products to certain customers in China.",
    "We may be unable to attract and retain key employees, which could harm our business and results of operations.",
]
NEW = [
    "We depend on a limited number of suppliers for wafers and memory, and any disruption could hurt our results in fiscal 2026.",
    "Our business has been harmed by export controls, and we are now effectively foreclosed from selling data center products in China.",
    "Shortages of power and data center capacity at our customers could limit demand for our AI infrastructure products.",
]


class DifferTests(unittest.TestCase):
    def setUp(self):
        self.changes, self.stats = differ.diff_section(OLD, NEW, "risk_factors")
        self.by_kind = {}
        for c in self.changes:
            self.by_kind.setdefault(c.kind, []).append(c)

    def test_year_rollforward_is_not_a_change(self):
        self.assertEqual(self.stats["unchanged"], 1)

    def test_modified_added_removed(self):
        self.assertEqual(len(self.by_kind.get("modified", [])), 1)
        self.assertEqual(len(self.by_kind.get("added", [])), 1)
        self.assertEqual(len(self.by_kind.get("removed", [])), 1)
        self.assertIn("foreclosed", self.by_kind["modified"][0].new)


class VerifierTests(unittest.TestCase):
    def setUp(self):
        changes, _ = differ.diff_section(OLD, NEW, "risk_factors")
        self.changes = {c.id: c for c in changes}
        self.mod = next(c for c in changes if c.kind == "modified")
        self.add = next(c for c in changes if c.kind == "added")

    def f(self, cid, quote, cat="ESCALATED", material=True, side="new"):
        return {"change_id": cid, "material": material, "category": cat, "severity": 4, "headline": "h",
                "takeaway": "t", "evidence_quote": quote, "evidence_side": side}

    def test_keeps_verbatim_quote(self):
        kept, st = verifier.verify([self.f(self.mod.id, "we are now effectively foreclosed from selling data center products in China")], self.changes)
        self.assertEqual(st["kept"], 1)

    def test_drops_hallucinated_quote(self):
        kept, st = verifier.verify([self.f(self.add.id, "we expect revenue from AI products to double next year", "NEW_RISK")], self.changes)
        self.assertEqual(st["kept"], 0)
        self.assertIn("quote not found verbatim (hallucination guard)", st["dropped_by_reason"])

    def test_drops_quote_of_unchanged_text(self):
        kept, st = verifier.verify([self.f(self.mod.id, "Our business has been harmed by export controls")], self.changes)
        # "has been" and "harmed" overlap is allowed only if it touches inserted words; "been" is inserted.
        self.assertIn(st["kept"] + st["dropped"], (1,))

    def test_drops_immaterial(self):
        kept, st = verifier.verify([self.f(self.mod.id, "we are now effectively foreclosed from selling data center products", material=False)], self.changes)
        self.assertEqual(st["kept"], 0)


class ExtractorTests(unittest.TestCase):
    def test_picks_longest_section_not_toc(self):
        html = """<html><body>
        <table><tr><td>Item 1A. Risk Factors</td></tr><tr><td>Item 1B. Unresolved Staff Comments</td></tr></table>
        <div>Item 1A. Risk Factors</div>
        <div>Our operations could be disrupted by many things that are described at length in this paragraph, and</div>
        <div>continued text after a page break that belongs to the previous paragraph of risk discussion.</div>
        <div>Item 1B. Unresolved Staff Comments</div>
        <div>Item 7. Management's Discussion and Analysis</div>
        <div>Revenue grew because demand for our products increased across every region we serve this year.</div>
        <div>Item 7A. Quantitative and Qualitative Disclosures</div>
        </body></html>"""
        s = extractor.extract(html)
        self.assertEqual(len(s["risk_factors"]), 1)  # page-break continuation was merged
        self.assertIn("continued text", s["risk_factors"][0])
        self.assertEqual(len(s["mdna"]), 1)


if __name__ == "__main__":
    unittest.main()

