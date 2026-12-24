"""Make the repo root (for `service`) and `plugin/` (the package root) importable for `tm` / `teaching_pipe` (same entry the service adds).

`tests/support` (contract helpers) and `tests/integration` (the service harness in test_tm_service /
test_tm_bridge, reused by the contract and review-fix tests) are importable by module name.
"""

import sys
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
for _p in (str(_TESTS.parent), str(_TESTS.parent / "plugin"), str(_TESTS / "support"), str(_TESTS / "integration")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
