"""Adversarial regression tests for failure modes found in review (offline, no API key).

Run: python -m unittest discover tests
"""
import unittest

from app.agents import analyst, differ, verifier

PAD = ("Our results depend on many factors described in this report, including general economic "
       "conditions, the timing of customer orders and the pricing of our products. ")


def diff1(old, new, section="risk_factors"):
    ch, st = differ.diff_section([old], [new], section)
    return ch, st


class DifferSmallHighSignalEdits(unittest.TestCase):
    def test_negation_flip_is_a_candidate(self):
        ch, _ = diff1(PAD + "We do not expect a material adverse impact on our liquidity.",
                      PAD + "We expect a material adverse impact on our liquidity.")
        self.assertEqual(len(ch), 1)
        self.assertIn("signal", ch[0].flags)

    def test_may_to_will_is_a_candidate(self):
        ch, _ = diff1(PAD + "We may breach the financial covenants in our credit agreement.",
                      PAD + "We will breach the financial covenants in our credit agreement.")
        self.assertEqual(len(ch), 1)
        self.assertIn("signal", ch[0].flags)

    def test_capex_guidance_change_in_mdna(self):
        ch, _ = diff1(PAD + "We expect capital expenditures of approximately $10 billion in fiscal 2026.",
                      PAD + "We expect capital expenditures of approximately $20 billion in fiscal 2027.", "mdna")
        self.assertEqual(len(ch), 1)
        self.assertIn("numeric_guidance", ch[0].flags)

    def test_historical_mdna_figures_are_not_changes(self):
        ch, st = diff1(PAD + "Revenue was $50.1 billion in fiscal 2025, up 12% from the prior year.",
                       PAD + "Revenue was $61.2 billion in fiscal 2026, up 22% from the prior year.", "mdna")
        self.assertEqual(ch, [])
        self.assertEqual(st["unchanged"], 1)

    def test_deadline_slip_is_flagged(self):
        ch, _ = diff1(PAD + "Construction of the new facility is scheduled to finish by 2027.",
                      PAD + "Construction of the new facility is scheduled to finish by 2030.")
        self.assertEqual(len(ch), 1)
        self.assertIn("date_shift", ch[0].flags)

    def test_pure_year_rollforward_is_not_a_change(self):
        ch, st = diff1(PAD + "In fiscal 2025 we relied on third-party foundries.",
                       PAD + "In fiscal 2026 we relied on third-party foundries.")
        self.assertEqual(ch, [])

    def test_small_signal_edit_outranks_long_boilerplate(self):
        old = [PAD + "We may breach the financial covenants in our credit agreement.",
               "We describe our human capital programs in this section of the report in general terms."]
        new = [PAD + "We will breach the financial covenants in our credit agreement.",
               "We describe our human capital programs in this section of the report in general terms. " +
               "Our programs include training, mentoring, wellness offerings, team events, volunteering days, "
               "internal communities, recognition awards and regular engagement surveys for all employees worldwide."]
        ch, _ = differ.diff_section(old, new, "risk_factors")
        self.assertIn("covenants", ch[0].new)

    def test_budget_reallocates_unused_slots(self):
        mk = lambda s, n: [differ.Change(f"{s}{i}", s, "added", "", "x") for i in range(n)]
        out = differ.select_candidates({"risk_factors": mk("risk_factors", 50), "mdna": mk("mdna", 3)},
                                       {"risk_factors": 30, "mdna": 12})
        self.assertEqual(len(out), 42)
        self.assertEqual(sum(1 for c in out if c.section == "mdna"), 3)


class VerifierSpanChecks(unittest.TestCase):
    OLD = ("Our business depends on customer demand across all markets. We may face competition from new "
           "entrants in our data center business.")
    NEW = ("Our business depends on customer demand across all markets. We face intense competition from new "
           "entrants and lost a major data center customer this year.")

    def setUp(self):
        ch, _ = diff1(self.OLD, self.NEW)
        self.c = ch[0]
        self.changes = {self.c.id: self.c}

    def f(self, quote, cat="ESCALATED", side="new", **kw):
        return {"change_id": self.c.id, "material": True, "category": cat, "severity": 4, "impact": "REVENUE",
                "headline": "h", "takeaway": "t", "evidence_quote": quote, "evidence_side": side, **kw}

    def test_unchanged_quote_rejected_even_if_it_shares_words_with_an_insertion(self):
        # "business" and "customer" also appear in inserted text; the span itself is unchanged.
        kept, st = verifier.verify([self.f("Our business depends on customer demand across all markets")], self.changes)
        self.assertEqual(st["kept"], 0)
        self.assertIn("quote cites unchanged text", st["dropped_by_reason"])

    def test_old_side_unchanged_quote_cannot_bypass(self):
        kept, st = verifier.verify([self.f("Our business depends on customer demand across all markets",
                                           cat="REMOVED_RISK", side="old")], self.changes)
        self.assertEqual(st["kept"], 0)

    def test_changed_span_kept_and_literal_text_returned(self):
        kept, st = verifier.verify([self.f("we face intense competition from new entrants and lost a major data center customer")], self.changes)
        self.assertEqual(st["kept"], 1)
        self.assertTrue(kept[0]["evidence_quote"].startswith("We face intense"))  # original casing recovered

    def test_old_quote_attached_when_it_cites_deleted_words(self):
        kept, _ = verifier.verify([self.f("We face intense competition from new entrants and lost a major data center customer",
                                          old_quote="We may face competition from new entrants")], self.changes)
        self.assertEqual(kept[0]["old_quote"], "We may face competition from new entrants")

    def test_bad_severity_does_not_crash(self):
        kept, st = verifier.verify([self.f("We face intense competition from new entrants and lost a major", severity="high")], self.changes)
        self.assertEqual(kept[0]["severity"], 1)

    def test_dropped_items_are_listed_for_audit(self):
        _, st = verifier.verify([self.f("we expect revenue from AI products to double next year")], self.changes)
        self.assertEqual(st["dropped_items"][0]["reason"], "quote not found verbatim (hallucination guard)")


class AnalystWindowing(unittest.TestCase):
    def test_edit_near_end_of_long_paragraph_is_visible(self):
        words = [f"word{i}" for i in range(2000)]
        old = " ".join(words)
        new = " ".join(words[:1990] + ["foreclosed"] + words[1990:])
        ch, _ = diff1(old, new)
        marked, old_x, new_x = analyst.excerpts(ch[0])
        self.assertIn("foreclosed", new_x)
        self.assertIn("{+foreclosed+}", marked)
        self.assertLess(len(new_x.split()), 400)


if __name__ == "__main__":
    unittest.main()
