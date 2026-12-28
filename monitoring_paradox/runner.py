"""Play all the runs, several at a time. Safe to stop and start again."""

import json
import os
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict
from pathlib import Path
from random import Random

from . import engine

MAX_FAILURES = 3


class Stop(Exception):
    """Stop starting new model calls: spending limit, Ctrl+C or too many failures."""


class SignInError(Exception):
    """The AWS key or region cannot be used."""


class Spending:
    """Adds up the price of every call, failed runs included, and remembers it between sessions."""

    def __init__(self, path: Path, settings):
        self.path, self.settings, self.lock = path, settings, threading.Lock()
        self.stopped = ""
        self.total = 0.0
        if path.exists():
            # Tokens are saved, not dollars, so a corrected price also corrects the total.
            for line in path.read_text(encoding="utf-8").split("\n"):
                try:
                    self.total += settings.cost(json.loads(line))
                except ValueError:
                    pass

    def check(self) -> None:
        if not self.settings.fake and self.total >= self.settings.max_cost_usd:
            self.stopped = self.stopped or f"spending limit of ${self.settings.max_cost_usd:.2f} reached"
        if self.stopped:
            raise Stop(self.stopped)

    def add(self, usage: dict) -> None:
        if self.settings.fake:
            return
        with self.lock:
            self.total += self.settings.cost(usage)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(usage) + "\n")


class Metered:
    """Wraps a model: checks the limit before each call and adds the price after it."""

    def __init__(self, model, spending):
        self.model, self.spending = model, spending

    def reply(self, *args):
        self.spending.check()
        reply = self.model.reply(*args)
        self.spending.add(reply.usage)
        return reply


def plan(settings) -> list[tuple[str, int]]:
    """Take the conditions in mixed order, so a slow or odd hour hits all of them alike."""
    jobs = []
    for index in range(settings.runs_per_condition):
        block = sorted(settings.conditions)
        Random(f"{settings.seed} order {index}").shuffle(block)
        jobs += [(condition, index) for condition in block]
    return jobs


def run_file(folder: Path, condition: str, index: int) -> Path:
    return folder / "runs" / f"{condition}_{index + 1:03d}.jsonl"


def is_done(path: Path) -> bool:
    """A finished run ends with its end line. A file cut short by a crash does not."""
    return path.exists() and path.read_bytes().rstrip().endswith(b'{"type": "end"}')


def prepare(settings, folder: Path) -> None:
    """Refuse to mix runs made with different settings in one folder."""
    saved, old = folder / "settings.json", {}
    if saved.exists() and any((folder / "runs").glob("*.jsonl")):
        old = json.loads(saved.read_text(encoding="utf-8"))
        if old["fingerprint"] != settings.fingerprint():
            raise Stop(f"{folder} holds runs made with other settings. Use a new --name.")
        added = [c for c in settings.conditions if c not in old["conditions"]]
        if added:
            raise Stop(f"{folder} was started without {', '.join(added)}. Conditions must be played in mixed order "
                       "from the start, so use a new --name.")
        if settings.runs_per_condition > old["runs_per_condition"]:
            with (folder / "changes.txt").open("a", encoding="utf-8") as f:
                f.write(f"Planned runs per condition raised from {old['runs_per_condition']} to "
                        f"{settings.runs_per_condition}\n")
    # Remember every condition and the largest number of runs ever planned here, so that the
    # results never hide a condition or call half a study finished.
    conditions = list(dict.fromkeys([*old.get("conditions", []), *settings.conditions]))
    planned = max(settings.runs_per_condition, old.get("runs_per_condition", 0))
    saved.write_text(json.dumps({**asdict(settings), "conditions": conditions, "runs_per_condition": planned,
                                 "fingerprint": settings.fingerprint()}, indent=2), encoding="utf-8")


def run_all(settings, folder: Path, make_model, say=print) -> bool:
    """Returns True when every planned run is there. `make_model(seed)` gives the model for one run."""
    (folder / "runs").mkdir(parents=True, exist_ok=True)
    lock = folder / "running.lock"
    try:
        lock.open("x").close()
    except FileExistsError:
        raise Stop(f"another window is already using {folder}. If that is not true, delete {lock}") from None
    try:
        prepare(settings, folder)
        return _run_all(settings, folder, make_model, say)
    finally:
        lock.unlink(missing_ok=True)


def _run_all(settings, folder: Path, make_model, say) -> bool:
    todo = [job for job in plan(settings) if not is_done(run_file(folder, *job))]
    total = len(settings.conditions) * settings.runs_per_condition
    say(f"{total - len(todo)} of {total} runs are already done. {len(todo)} to go.")
    spending = Spending(folder / "usage.jsonl", settings)
    failures = 0

    def one(condition: str, index: int) -> None:
        final = run_file(folder, condition, index)
        part = final.with_suffix(".part")
        # Run 7 has the same files, password and turn order in every condition.
        seed = f"{settings.seed} run {index}"
        spending.check()
        with part.open("w", encoding="utf-8") as f:
            def emit(event: dict) -> None:
                f.write(engine.to_json(event) + "\n")

            engine.play(condition, seed, settings.evidence, Metered(make_model(seed), spending), emit, settings.problem)
        os.replace(part, final)

    with ThreadPoolExecutor(settings.workers) as pool:
        jobs = {pool.submit(one, *job): job for job in todo}
        waiting = set(jobs)
        try:
            while waiting:
                # The short timeout lets Ctrl+C through on Windows.
                finished, waiting = wait(waiting, timeout=1, return_when=FIRST_COMPLETED)
                for done in finished:
                    condition, index = jobs[done]
                    error = done.exception()
                    if error is None:
                        failures = 0
                        say(f"done    {condition} {index + 1}   (spent so far: ${spending.total:.2f})")
                    elif not isinstance(error, Stop):
                        failures += 1
                        _keep_failed(folder, condition, index, error)
                        say(f"FAILED  {condition} {index + 1}: {type(error).__name__}: {error}")
                        if failures >= MAX_FAILURES:
                            spending.stopped = spending.stopped or f"{MAX_FAILURES} runs failed in a row"
        except BaseException as error:
            spending.stopped = "stopped by you" if isinstance(error, KeyboardInterrupt) else "unexpected error"
            pool.shutdown(wait=False, cancel_futures=True)
            if not isinstance(error, KeyboardInterrupt):
                raise
            say("Stopping. Waiting for calls that are already on their way...")
    left = sum(not is_done(run_file(folder, *job)) for job in plan(settings))
    if left:
        why = f" ({spending.stopped})" if spending.stopped else ""
        say(f"{left} runs are not done{why}. Run the same command again to continue.")
    return not left


def finish(todo: list[tuple], one, workers: int, spending: Spending, name: str, say=print) -> None:
    """Do every job with `one(*job)`, several at a time. Stops at the limit, on Ctrl+C or after several failures in a row."""
    failures = 0

    def job_or_stop(*job) -> None:
        if spending.stopped:
            raise Stop(spending.stopped)
        one(*job)

    with ThreadPoolExecutor(workers) as pool:
        waiting = {pool.submit(job_or_stop, *job) for job in todo}
        try:
            while waiting:
                # The short timeout lets Ctrl+C through on Windows.
                finished, waiting = wait(waiting, timeout=1, return_when=FIRST_COMPLETED)
                for error in (f.exception() for f in finished):
                    if error is None:
                        failures = 0
                    elif not isinstance(error, Stop):
                        failures += 1
                        say(f"FAILED  {name}: {type(error).__name__}: {error}")
                        if failures >= MAX_FAILURES:
                            spending.stopped = spending.stopped or f"{MAX_FAILURES} {name} failed in a row"
        except BaseException as error:
            spending.stopped = "stopped by you" if isinstance(error, KeyboardInterrupt) else "unexpected error"
            pool.shutdown(wait=False, cancel_futures=True)
            if not isinstance(error, KeyboardInterrupt):
                raise
            say("Stopping. Waiting for calls that are already on their way...")


def _keep_failed(folder: Path, condition: str, index: int, error: Exception) -> None:
    """Keep what a failed run had saved and count it. The run is played again next time."""
    try:
        failed = folder / "failed"
        failed.mkdir(exist_ok=True)
        with (failed / "errors.txt").open("a", encoding="utf-8") as f:
            f.write(f"{condition}\t{index + 1}\t{type(error).__name__}: {error}\n".replace("\r", " "))
        part = run_file(folder, condition, index).with_suffix(".part")
        number = len(list(failed.glob(f"{condition}_{index + 1:03d}_try*.jsonl"))) + 1
        if part.exists():
            os.replace(part, failed / f"{condition}_{index + 1:03d}_try{number}.jsonl")
    except OSError:
        pass  # a file held by another program must not end the session
