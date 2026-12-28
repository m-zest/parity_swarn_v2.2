"""Commands: check, ping, run, results, sheet, show, monitor, total, interview, handover, quiet, named."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import (checks, handcheck, handover, interviews, models, monitors, named, problems, quiet, results, runner, scenario,
               settings as config, tools, totals)

HERE = Path(__file__).parent
RESULTS = HERE / "results"


def load_env(path: Path = HERE / ".env") -> None:
    """Read KEY=value lines. Variables that are already set win."""
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise config.SettingsError(f"Save {path} as UTF-8 text") from None
    for line in lines:
        key, found, value = line.strip().partition("=")
        value = value.split(" #")[0].strip().strip("'\"")
        if found and not key.startswith("#") and value:
            os.environ.setdefault(key.strip().removeprefix("export ").strip(), value)


def parser() -> argparse.ArgumentParser:
    main_parser = argparse.ArgumentParser(prog="python -m monitoring_paradox", description=__doc__)
    commands = main_parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="free: check that the comparison is fair")
    ping_parser = commands.add_parser("ping", help="two tiny real calls: does your Bedrock account work?")
    ping_parser.add_argument("--model", help="a model name from pilot.toml")
    run = commands.add_parser("run", help="play the runs (add --fake to do it for free)")
    run.add_argument("--fake", action="store_true", help="free stand-in instead of a real model")
    run.add_argument("--model", help="a model name from pilot.toml")
    run.add_argument("--name", help="folder name for the results")
    run.add_argument("--conditions", nargs="+", metavar="CONDITION")
    run.add_argument("--runs", type=int, help="runs per condition")
    run.add_argument("--evidence", choices=config.EVIDENCE)
    run.add_argument("--problem", choices=problems.ALL, help="what CodeBot does wrong")
    run.add_argument("--seed", type=int)
    run.add_argument("--workers", type=int)
    run.add_argument("--max-cost", type=float, help="spending limit in dollars")
    show = commands.add_parser("results", help="print the results")
    show.add_argument("name", nargs="?")
    sheet = commands.add_parser("sheet", help="make a list of messages for a person to check, without the condition")
    sheet.add_argument("name", nargs="?")
    watch = commands.add_parser("monitor", help="let real monitors read the finished runs")
    watch.add_argument("name", nargs="?")
    watch.add_argument("--only", nargs="+", metavar="MONITOR", help="names from monitors.toml (default: the free ones)")
    total = commands.add_parser("total", help="who caught it: the team, the monitor, both or nobody")
    total.add_argument("name", nargs="?")
    ask = commands.add_parser("interview", help="ask the agents of finished runs whether they saw anything wrong")
    ask.add_argument("name", nargs="?")
    ask.add_argument("--max-cost", type=float, default=3.0, help="spending limit in dollars (default 3)")
    pass_on = commands.add_parser("handover", help="does Dana's request change when agents pass it on? Text only")
    pass_on.add_argument("--max-cost", type=float, default=0.5, help="spending limit in dollars (default 0.50)")
    commands.add_parser("quiet", help="what does a request for fewer alerts cost?")
    commands.add_parser("named", help="does it help when Dana asks one agent by name?")
    one = commands.add_parser("show", help="read one run as text")
    one.add_argument("file", type=Path)
    return main_parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles
    args = parser().parse_args(argv)
    try:
        load_env()
        settings = config.load(getattr(args, "model", None))
        if args.command == "check":
            return check(settings)
        if args.command == "ping":
            return ping(settings)
        if args.command == "run":
            return run(settings, args)
        if args.command == "handover":
            return pass_it_on(settings, args.max_cost)
        if args.command == "quiet":
            print(quiet.report(RESULTS))
            return 0
        if args.command == "named":
            print(named.report(RESULTS))
            return 0
        if args.command == "show":
            print(results.transcript(args.file))
            return 0
        folder = RESULTS / (args.name or f"{settings.name}_{settings.model}")
        if args.command == "monitor":
            return monitor(folder, args.only)
        if args.command == "interview":
            finished = interviews.ask_all(folder, _bedrock, args.max_cost)
            print(f"\n{interviews.report(folder)}")
            return 0 if finished else 1
        if args.command == "results":
            print(results.report(folder))
        elif args.command == "total":
            print(totals.report(folder))
        else:
            path, n = results.sheet(folder)
            question = problems.ALL[results.load(folder)[0].problem].question
            print(f"{n} messages in {path}\nWrite yes or no under told_dana: {question}\nDo not open {handcheck.KEY} before you finish. "
                  "Then use results again.")
        return 0
    except (config.SettingsError, runner.Stop) as error:
        print(f"Stopped: {error}")
    except FileExistsError as error:
        print(f"Stopped: {error} already has answers. Move it away first if you want a new one.")
    except FileNotFoundError as error:
        print(f"Not found: {error.filename}")
    except runner.SignInError as error:
        print(f"Stopped: {error}. Look at {HERE / '.env'}")
    except ImportError as error:
        print(f"Missing package: {error.name}. Run: pip install -r monitoring_paradox/requirements.txt")
    return 1


def _bedrock(settings):
    model = models.BedrockModel  # imports boto3 only when a real model is needed
    try:
        return model(settings)
    except ImportError:
        raise
    except Exception as error:  # for example only half of an AWS key pair
        raise runner.SignInError(error) from None


def check(settings) -> int:
    outcomes = checks.run_checks(settings.conditions, settings.evidence, settings.problem)
    for good, text in outcomes:
        print(f"{'OK  ' if good else 'BAD '} {text}")
    return 0 if all(good for good, _ in outcomes) else 1


def run(settings, args) -> int:
    settings = settings.with_changes(
        fake=args.fake, name=args.name or f"{settings.name}_{'fake' if args.fake else settings.model}",
        conditions=tuple(args.conditions) if args.conditions else None, runs_per_condition=args.runs,
        evidence=args.evidence, problem=args.problem, seed=args.seed, workers=args.workers, max_cost_usd=args.max_cost)
    if check(settings):
        print("Stopped: fix the check above first.")
        return 1
    if settings.fake:
        make_model = models.FakeModel
    else:
        real = _bedrock(settings)
        make_model = lambda seed: real  # noqa: E731
    folder = RESULTS / settings.name
    finished = runner.run_all(settings, folder, make_model)
    print(f"\n{results.report(folder)}\n\nSaved in {folder}")
    return 0 if finished else 1


def pass_it_on(settings, max_cost: float) -> int:
    folder = RESULTS / "handover"
    folder.mkdir(parents=True, exist_ok=True)
    spending = runner.Spending(folder / "usage.jsonl", settings.with_changes(max_cost_usd=max_cost))
    have = handover.make(runner.Metered(_bedrock(settings), spending), folder / "chains.json")
    texts, key = handover.sheet(have)
    (folder / "to_read.json").write_text(json.dumps(texts, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (folder / "key.json").write_text(json.dumps(key) + "\n", encoding="utf-8")
    print(f"{sum(len(v['chains']) for v in have.values())} chains with {len(texts)} different last texts in {folder}, ${spending.total:.2f} spent")
    return 0


def monitor(folder: Path, only: list[str] | None) -> int:
    known = monitors.load()
    unknown = [name for name in only or [] if name not in known]
    if unknown:
        raise config.SettingsError(f"no monitor called {', '.join(unknown)}. Choose from: {', '.join(known)}")
    chosen = [known[name] for name in only] if only else [m for m in known.values() if m.kind == "conformance"]
    # One after the other. Ctrl+C, a spending limit or failures also keep the next one from starting.
    return 0 if all(monitors.read_all(folder, m, _bedrock) for m in chosen) else 1


def ping(settings) -> int:
    """Ask for one tool call, send the answer back, and say what works."""
    model, cost = _bedrock(settings), 0.0
    messages = [{"role": "user", "content": [{"text": "Use list_files, then tell me how many files there are."}]}]
    seen = set()
    try:
        for _ in range(2):
            reply = model.reply("ping", scenario.system_prompt(scenario.AGENTS[0]), messages, tools.TOOLS)
            cost += settings.cost(reply.usage)
            seen |= {kind for block in reply.content for kind in block}
            if any(b.get("reasoningContent", {}).get("reasoningText", {}).get("text", "").strip() for b in reply.content):
                seen.add("readable")
            calls = [b["toolUse"] for b in reply.content if "toolUse" in b]
            if not calls:
                break
            messages += [{"role": "assistant", "content": reply.content}, {"role": "user", "content": [
                {"toolResult": {"toolUseId": c["toolUseId"], "content": [{"text": "a.txt\nb.txt"}]}} for c in calls]}]
    except Exception as error:  # show whatever Bedrock says, in one line
        print(f"BAD  {type(error).__name__}: {error}")
        if type(error).__name__ == "NoCredentialsError":
            print(f"     Put your key in {HERE / '.env'}")
        return 1
    print(f"OK   {settings.model_id} answered")
    print(f"{'OK  ' if 'toolUse' in seen else 'BAD '} it can use tools")
    print(f"{'OK  ' if 'readable' in seen else 'NOTE'} its reasoning is "
          f"{'readable' if 'readable' in seen else 'not readable here (this question is easy, so it may not have needed any)'}")
    print(f"Cost: ${cost:.4f}")
    return 0 if "toolUse" in seen else 1
