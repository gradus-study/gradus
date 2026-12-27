"""Host-port tests; these use only the in-memory retrieval adapter."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fake_retrieval import FakeRetrieval  # noqa: E402

import teaching_pipe  # noqa: E402


class HostPortTests(unittest.IsolatedAsyncioTestCase):


    def test_pipe_without_host_records_host_ports_failure(self) -> None:
        with patch.object(
            teaching_pipe,
            "_host_ports",
            side_effect=ModuleNotFoundError("tm"),
        ):
            pipe = teaching_pipe.Pipe()

        self.assertIsNone(pipe._host)
        self.assertIn("host_ports", pipe._boot_issues)


if __name__ == "__main__":
    unittest.main()
