"""Offline unit tests for RFC-014 Slice 3: GET /api/ui/forward-ledger/report."""

from __future__ import annotations

import json
import tempfile
import unittest

from modules.web_console.api import WebUiError, dispatch_ui_get_api
from test_pipelines_console import _make_server_cfg


class ForwardLedgerApiTest(unittest.TestCase):
    def test_report_endpoint_empty_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = _make_server_cfg(tmp)
            res = dispatch_ui_get_api("/api/ui/forward-ledger/report", {}, config=cfg, jobs=jobs)
            self.assertEqual(res["summary"]["total"], 0)
            self.assertEqual(res["summary"]["integrity_failed"], 0)
            self.assertNotIn(str(tmp), json.dumps(res))

            with self.assertRaises(WebUiError):
                dispatch_ui_get_api(
                    "/api/ui/forward-ledger/report",
                    {"scope": "invalid_scope"},
                    config=cfg,
                    jobs=jobs,
                )


if __name__ == "__main__":
    unittest.main()
