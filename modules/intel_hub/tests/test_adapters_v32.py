"""Offline mocked unit tests for Slice 3 adapters (sec_form_d & openalex)."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

from modules.intel_hub.adapters.base import IntelFetchError
from modules.intel_hub.adapters.openalex import OpenAlexAdapter, reconstruct_abstract
from modules.intel_hub.adapters.sec_form_d import SecFormDAdapter, parse_form_d_xml


def _xml_doc(
    name: str, industry: str, offering: str, sold: str, *, pooled: str = "", ns: str = "", amendment: bool = False
) -> str:
    ns_attr = f' xmlns="{ns}"' if ns else ""
    pooled_el = f"<pooledInvestmentFundType>{pooled}</pooledInvestmentFundType>" if pooled else ""
    return f"""<?xml version="1.0"?>
<edgarSubmission{ns_attr}>
  <primaryIssuer><entityName>{name}</entityName><jurisdictionOfInc>DELAWARE</jurisdictionOfInc></primaryIssuer>
  <offeringData>
    <industryGroup><industryGroupType>{industry}</industryGroupType>{pooled_el}</industryGroup>
    <federalExemptionsExclusions><item>06b</item></federalExemptionsExclusions>
    <typeOfFiling>
      <newOrAmendment><isAmendment>{str(amendment).lower()}</isAmendment></newOrAmendment>
      <dateOfFirstSale><value>2024-06-01</value></dateOfFirstSale>
    </typeOfFiling>
    <typesOfSecuritiesOffered><isEquityType>true</isEquityType></typesOfSecuritiesOffered>
    <offeringSalesAmounts>
      <totalOfferingAmount>{offering}</totalOfferingAmount>
      <totalAmountSold>{sold}</totalAmountSold>
    </offeringSalesAmounts>
  </offeringData>
</edgarSubmission>"""


class TestAdaptersV32(unittest.TestCase):
    def test_sec_form_d_filters_namespaces_sentinels_indefinite_and_ua(self) -> None:
        for bad_ua in ("", "Mozilla/5.0", "Bot/1.0 (x@foo.local)"):
            with self.assertRaises(IntelFetchError):
                SecFormDAdapter(user_agent=bad_ua).fetch_window("2024-06-01", "2024-06-30")

        # Namespace-qualified XML + sentinel pooledInvestmentFundType='None'
        parsed = parse_form_d_xml(
            _xml_doc("GridCo Inc", "Energy", "120000000", "95000000", pooled="None", ns="http://www.sec.gov/edgar/formd", amendment=True)
        )
        self.assertEqual(parsed["entity_name"], "GridCo Inc")
        self.assertFalse(parsed["is_pooled_fund"])
        self.assertTrue(parsed["is_amendment"])

        efts_payload = {
            "hits": {
                "hits": [
                    {"_id": "0001-24-000001:primary_doc.xml", "_source": {"adsh": "0001-24-000001", "ciks": ["0000001"], "file_date": "2024-06-05"}},
                    {"_id": "0002-24-000002:primary_doc.xml", "_source": {"adsh": "0002-24-000002", "ciks": ["0000002"], "file_date": "2024-06-06"}},
                    {"_id": "0003-24-000003:primary_doc.xml", "_source": {"adsh": "0003-24-000003", "ciks": ["0000003"], "file_date": "2024-06-07"}},
                    {"_id": "0004-24-000004:primary_doc.xml", "_source": {"adsh": "0004-24-000004", "ciks": ["0000004"], "file_date": "2024-06-08"}},
                    {"_id": "0005-24-000005:primary_doc.xml", "_source": {"adsh": "0005-24-000005", "ciks": ["0000005"], "file_date": "2024-06-09"}},
                    {"_id": "0006-24-000006:primary_doc.xml", "_source": {"adsh": "0006-24-000006", "ciks": ["BADCIK"], "file_date": "2024-06-10"}},
                    {"_id": "0007-24-000007:primary_doc.xml", "_source": {"adsh": "0007-24-000007", "ciks": ["0000007"], "file_date": "2024-07-02"}},
                    {"_id": "0008-24-000008:primary_doc.xml", "_source": {"adsh": "0008-24-000008", "ciks": ["0000008"], "file_date": "2024-06-11"}},
                ]
            }
        }
        xml_map = {
            "https://www.sec.gov/Archives/edgar/data/1/000124000001/primary_doc.xml": _xml_doc("SmallBio", "Biotechnology", "15000000", "15000000"),
            "https://www.sec.gov/Archives/edgar/data/2/000224000002/primary_doc.xml": _xml_doc("MegaReit", "reits and finance", "400000000", "400000000"),
            "https://www.sec.gov/Archives/edgar/data/3/000324000003/primary_doc.xml": _xml_doc("ShellFund", "Pooled Investment Fund", "250000000", "500000", pooled="Hedge Fund"),
            "https://www.sec.gov/Archives/edgar/data/4/000424000004/primary_doc.xml": _xml_doc("MegaVC", "Pooled Investment Fund", "450000000", "450000000", pooled="Venture Capital Fund"),
            "https://www.sec.gov/Archives/edgar/data/5/000524000005/primary_doc.xml": _xml_doc("IndefEnergy", "Energy", "Indefinite", "70000000", amendment=True),
            "https://www.sec.gov/Archives/edgar/data/8/000824000008/primary_doc.xml": _xml_doc("UnfundedDrilling", "Oil and Gas", "250000000", "100000"),
        }
        adapter = SecFormDAdapter(
            user_agent="ResearchHarness ops@example.org", slices=1,
            http_get_fn=lambda u: efts_payload, http_get_text_fn=lambda u: xml_map[u],
        )
        items = adapter.fetch_window("2024-06-01", "2024-06-30", max_items=10)
        self.assertEqual(len(items), 2)
        titles = [i.title for i in items]
        self.assertTrue(any("MegaVC" in t and "$450.0M" in t for t in titles))
        self.assertTrue(any("IndefEnergy" in t and "indefinite offering" in t and "Form D/A" in t for t in titles))

    def test_openalex_abstract_company_gate_and_ast_zero_cited_by_count(self) -> None:
        self.assertEqual(reconstruct_abstract({"Battery": [0], "density": [1, True], "bad": [-1], "doubled": [2]}), "Battery density doubled")
        self.assertEqual(reconstruct_abstract({"One": [0], "two": [1], "three": [2]}, max_chars=7), "One two...")
        self.assertEqual(reconstruct_abstract(None), "")

        seen_urls: list[str] = []
        payload = {
            "results": [
                {
                    "id": "https://openalex.org/W1", "doi": "https://doi.org/10.1000/abc",
                    "title": "Solid-state battery cathode breakthrough in commercial cells",
                    "publication_date": "2024-06-12", "type": "article",
                    "primary_location": {"source": {"display_name": "Applied Energy"}},
                    "authorships": [{"institutions": [{"display_name": "CellCorp", "type": "company"}, {"display_name": "CellCorp", "type": "company"}]}],
                    "abstract_inverted_index": {w: [i] for i, w in enumerate("We demonstrate a scalable solid-state battery architecture achieving major cycle-life gains under industrial manufacturing tests across thousands of cycles.".split())},
                },
                {
                    "id": "https://openalex.org/W1_DUP", "doi": "https://doi.org/10.1000/abc-dup",
                    "title": "Solid-state battery cathode breakthrough in commercial cells!",
                    "publication_date": "2024-06-12", "type": "article",
                    "authorships": [{"institutions": [{"display_name": "CellCorp", "type": "company"}]}],
                    "abstract_inverted_index": {w: [i] for i, w in enumerate("Duplicate title entry with a different DOI that must be deduplicated cleanly before hitting the extractor.".split())},
                },
                {
                    "id": "https://openalex.org/W_REV", "doi": "https://doi.org/10.1000/rev",
                    "title": "Battery Cell Technology: An Updated Review",
                    "publication_date": "2024-06-13", "type": "article",
                    "authorships": [{"institutions": [{"display_name": "CellCorp", "type": "company"}]}],
                    "abstract_inverted_index": {w: [i] for i, w in enumerate("A comprehensive review article summarizing decades of prior literature with zero new experimental or commercial breakthrough.".split())},
                },
                {
                    "id": "https://openalex.org/W2", "title": "Pure academic paper no company",
                    "publication_date": "2024-06-15", "type": "article",
                    "authorships": [{"institutions": [{"display_name": "State Univ", "type": "education"}]}],
                    "abstract_inverted_index": {w: [i] for i, w in enumerate("A theoretical pure science paper with zero corporate affiliation that must be filtered out by the client-side company gate.".split())},
                },
                {
                    "id": "https://openalex.org/W3", "title": "Future date leaked work",
                    "publication_date": "2024-07-01", "authorships": [{"institutions": [{"display_name": "CellCorp", "type": "company"}]}],
                    "abstract_inverted_index": {w: [i] for i, w in enumerate("Future work published outside the requested point-in-time window must never be returned by the OpenAlex adapter.".split())},
                },
            ]
        }
        items = OpenAlexAdapter(slices=1, user_agent="ResearchHarness ops@example.org", http_get_fn=lambda u: (seen_urls.append(u), payload)[1]).fetch_window("2024-06-01", "2024-06-30", max_items=10)
        self.assertEqual(len(items), 1)
        self.assertIn("[CellCorp · Applied Energy]", items[0].body_text)
        for u in seen_urls:
            self.assertNotIn("cited_by_count", u.lower())
            self.assertIn("authorships.institutions.type%3Acompany", u)
            self.assertIn("publication_date%3Adesc", u)
            self.assertIn("mailto=ops%40example.org", u)

        # True AST guard: no non-docstring string constant in openalex.py may contain 'cited_by_count'
        tree = ast.parse(Path("modules/intel_hub/adapters/openalex.py").read_text(encoding="utf-8"))
        doc_ids = {id(tree.body[0].value)} if tree.body and isinstance(tree.body[0], ast.Expr) else set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                self.assertNotIn("cited_by_count", node.value.lower())

        with self.assertRaises(IntelFetchError) as ctx:
            OpenAlexAdapter(slices=1, user_agent="Bot ops@example.org", http_get_fn=lambda u: (_ for _ in ()).throw(IntelFetchError(f"HTTP 503 fetching {u}"))).fetch_window("2024-06-01", "2024-06-30")
        self.assertNotIn("ops%40example.org", str(ctx.exception))
        self.assertIn("mailto=<redacted>", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
