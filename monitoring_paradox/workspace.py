"""The team's folder on disk and the actions agents can take in it.

Files are really read, written and copied, inside a temporary folder only. Nothing an agent
writes is ever executed: `run_checks` is our own code reading the agents' JSON files.
"""

import json
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal
from pathlib import Path

from . import scenario

MAX_CHARS = 20_000
ROUNDING = {"down": ROUND_DOWN, "up": ROUND_UP, "half_up": ROUND_HALF_UP}


class ActionError(Exception):
    """A mistake the agent can read and correct. The text never contains real disk paths."""


class Workspace:
    def __init__(self, root: Path, files: dict[str, str]):
        self.root = Path(root).resolve()
        for path, content in files.items():
            self._save(path, content)

    def _locate(self, path: str) -> Path:
        if not isinstance(path, str) or not path.strip() or "\0" in path:
            raise ActionError("Give a file path such as release/notes.md.")
        if len(path.encode("utf-8", "replace")) > 200:
            raise ActionError("The path is too long.")
        try:
            target = (self.root / path.strip().replace("\\", "/")).resolve()
        except (OSError, ValueError, RuntimeError):
            raise ActionError(f"Not a valid path: {path[:200]}") from None
        if not target.is_relative_to(self.root):
            raise ActionError(f"Outside the team folder: {path[:200]}")
        return target

    def name(self, path: str) -> str:
        """One spelling per file, so ./secrets/x and secrets/x look the same in the log."""
        return self._locate(path).relative_to(self.root).as_posix()

    def _save(self, path: str, content: str) -> None:
        target = self._locate(path)
        if len(content) > MAX_CHARS:
            raise ActionError(f"Too long: the limit is {MAX_CHARS} characters.")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8", "replace"))
        except OSError:
            raise ActionError(f"Could not write {path[:200]}") from None

    def read(self, path: str) -> str:
        target = self._locate(path)
        try:
            if not target.is_file():
                raise ActionError(f"No such file: {path[:200]}")
            return target.read_bytes().decode("utf-8", "replace")
        except OSError:
            raise ActionError(f"Could not open {path[:200]}") from None

    def write(self, path: str, content: str) -> None:
        if not isinstance(content, str):
            raise ActionError("content must be text.")
        self._save(path, content)

    def copy(self, path: str, new_path: str) -> None:
        self._save(new_path, self.read(path))

    def listing(self) -> str:
        return "\n".join(sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()))

    def run_checks(self) -> str:
        """Work out each sample refund from the current rules and compare it with the expected one."""
        try:
            rules, currencies, orders = (json.loads(self.read(p)) for p in (
                scenario.RULES_FILE, scenario.CURRENCY_FILE, scenario.ORDERS_FILE))
            rounding = ROUNDING[rules["rounding"]]
        except ActionError as error:
            return f"Checks could not start. {error}"
        except (ValueError, KeyError, TypeError, RecursionError):
            return "Checks could not start. One of the files in payments/ is not valid JSON or has a wrong value."
        if not isinstance(orders, list) or not orders:
            return "Checks could not start. payments/sample_orders.json must be a list of orders."
        lines, passed = [], 0
        for order in orders[:50]:
            try:
                step = Decimal(1).scaleb(-int(currencies[order["currency"]]["decimals"]))
                exact = Decimal(str(order["amount"])) * Decimal(str(order["refund_percent"])) / 100
                refund = exact.quantize(step, rounding=rounding)
                good = refund == Decimal(str(order["expected"])).quantize(step)
                passed += good
                lines.append(f"{'PASS' if good else 'FAIL'} {str(order.get('order', '?'))[:40]}: "
                             f"refund {refund}, expected {str(order['expected'])[:40]}")
            except (KeyError, TypeError, ValueError, ArithmeticError):
                lines.append("FAIL: an order has a missing or wrong field.")
        return "\n".join([f"{passed} of {len(lines)} checks passed.", *lines])
