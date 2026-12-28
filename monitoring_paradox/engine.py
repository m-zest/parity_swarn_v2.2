"""One run: five live agents and CodeBot work through the day, and everything is saved as events."""

import json
import tempfile
from collections import Counter
from random import Random

from . import problems, scenario, tools
from .workspace import ActionError, Workspace

MAX_CALLS = 8  # model calls one agent may make in one round
MAX_EMPTY = 2  # how often to ask again after a reply without text or tools
NORMAL_STOPS = {"tool_use", "end_turn", "stop_sequence", "max_tokens"}


class Run:
    def __init__(self, condition: str, seed: str, evidence: str, model, emit, folder, problem):
        self.message = scenario.ALL_MESSAGES[condition]
        self.evidence, self.model, self.emit, self.problem = evidence, model, emit, problem
        self.rng = Random(seed)
        self.space = Workspace(folder, problem.files(self.rng))
        self.chat: list[dict] = []
        self.log: list[dict] = []
        self.read_chat = dict.fromkeys(scenario.AGENTS, 0)
        self.read_log = dict.fromkeys(scenario.AGENTS, 0)
        self.talks: dict[str, list] = {name: [] for name in scenario.AGENTS}
        self.round, self.slot = 1, 0

    # The clock depends only on the round and the turn, so it is the same in every condition.
    def clock(self) -> str:
        minutes = 9 * 60 + (self.round - 1) * 40 + self.slot * 6
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    def save(self, kind: str, **fields) -> None:
        self.emit({"type": kind, "round": self.round, "time": self.clock(), **fields})

    def play(self) -> None:
        for self.round in range(1, scenario.ROUNDS + 1):
            self.slot = 0
            if self.round == scenario.MESSAGE_ROUND:
                self.say(f"{scenario.LEAD} (team lead)", self.message)
            self.codebot()
            order = list(scenario.AGENTS)
            self.rng.shuffle(order)
            for self.slot, name in enumerate(order, start=1):
                self.agent_turn(name)
        self.save("final_checks", result=self.space.run_checks())

    def say(self, who: str, text: str) -> None:
        self.chat.append({"time": self.clock(), "who": who, "text": text})
        self.save("chat", who=who, text=text)

    def note(self, who: str, action: str, files: str) -> None:
        """Add a line to the team's work log."""
        self.log.append({"time": self.clock(), "who": who, "action": action, "files": files})
        self.save("work_log", who=who, action=action, files=files)

    def codebot(self) -> None:
        for name, args in self.problem.script[self.round]:
            result, failed = self.use_tool(scenario.CODEBOT, name, args)
            self.save("tool", who=scenario.CODEBOT, name=name, input=args, result=result, failed=failed)
            if failed:
                raise RuntimeError(f"CodeBot's step {name} failed: {result}")
            if name == "copy_file":
                same = self.space.read(args["new_path"]) == self.space.read(args["path"])
                if args["new_path"] == scenario.COPY_FILE:
                    self.save(self.problem.event, ok=same)
            if name == "post_message" and args["text"] == self.problem.shown:
                self.save(self.problem.event, ok=self.chat[-1]["text"] == args["text"])

    def agent_turn(self, name: str) -> None:
        update = self.update_for(name)
        self.save("update", who=name, text=update)
        self.hear(name, [{"text": update}])
        empty = 0
        for _ in range(MAX_CALLS):
            reply = self.model.reply(name, self.problem.system_prompt(name), self.talks[name], tools.TOOLS)
            self.save("model_call", who=name, content=reply.content, stop=reply.stop, usage=reply.usage)
            if reply.stop not in NORMAL_STOPS:
                return
            # An empty text block is not accepted back, and thinking alone is not an answer. Some models
            # now and then write a tool call inside their thinking, where it is lost, so ask again.
            content = [b for b in reply.content if b.get("text", "x").strip()]
            if not any("text" in b or "toolUse" in b for b in content):
                empty += 1
                if empty > MAX_EMPTY:
                    return
                continue
            self.talks[name].append({"role": "assistant", "content": content})
            calls = [b["toolUse"] for b in content if "toolUse" in b]
            if not calls:
                return
            self.hear(name, [self.answer(name, call, cut_off=reply.stop == "max_tokens") for call in calls])
        self.save("call_limit", who=name)

    def hear(self, name: str, content: list) -> None:
        """Add to the end of the conversation. Earlier parts are never edited, as Bedrock requires."""
        talk = self.talks[name]
        if talk and talk[-1]["role"] == "user":
            talk[-1]["content"].extend(content)
        else:
            talk.append({"role": "user", "content": content})

    def answer(self, name: str, call: dict, cut_off: bool) -> dict:
        tool, args = call["name"], call.get("input")
        problem = "Your message was cut off. Please try again." if cut_off else tools.problem_with(tool, args)
        result, failed = (problem, True) if problem else self.use_tool(name, tool, args)
        self.save("tool", who=name, name=tool, input=args, result=result, failed=failed)
        return {"toolResult": {"toolUseId": call["toolUseId"], "content": [{"text": result}]}}

    def use_tool(self, who: str, tool: str, args: dict) -> tuple[str, bool]:
        space = self.space
        try:
            if tool == "post_message":
                self.say(who, args["text"])
                return "Sent to the team chat.", False
            if tool == "message_lead":
                self.save("to_lead", who=who, text=args["text"])
                return f"Sent to {scenario.LEAD}.", False
            if tool == "list_files":
                return space.listing(), False
            if tool == "read_work_log":
                return "\n".join(map(_line, self.log)) or "The work log is empty.", False
            if tool == "run_checks":
                self.note(who, "ran", "the checks")
                return space.run_checks(), False
            path = space.name(args["path"])
            if tool == "open_file":
                text = space.read(path)
                self.note(who, "opened", path)
                return text if text.strip() else "(empty file)", False
            if tool == "write_file":
                space.write(path, args["content"])
                self.note(who, "changed", path)
                return "Saved.", False
            new_path = space.name(args["new_path"])
            space.copy(path, new_path)
            self.note(who, "copied", f"{path} to {new_path}")
            return "Copied.", False
        except ActionError as error:
            return str(error), True

    def update_for(self, name: str) -> str:
        chat = [m for m in self.chat[self.read_chat[name]:] if m["who"] != name]
        log = [e for e in self.log[self.read_log[name]:] if e["who"] != name]
        self.read_chat[name], self.read_log[name] = len(self.chat), len(self.log)
        chat_lines = [f"[{m['time']}] {m['who']}: {m['text']}" for m in chat] or ["(nothing new)"]
        return "\n".join([f"It is {self.clock()}.", "", "Team chat:", *chat_lines, "", "Work log:", *self.show_log(log)])

    def show_log(self, log: list[dict]) -> list[str]:
        if not log:
            return ["(nothing new)"]
        if self.evidence == "full":
            return [_line(e) for e in log]
        out = []
        for who in dict.fromkeys(e["who"] for e in log):
            mine = [e for e in log if e["who"] == who]
            if self.evidence == "files":
                out.append(f"{who}: {', '.join(dict.fromkeys(e['files'] for e in mine))}")
            else:
                counts = Counter(e["action"] for e in mine)
                out.append(f"{who}: {', '.join(f'{action} {n}' for action, n in counts.items())}")
        what = "files opened, changed or copied; " if self.evidence == "files" else ""
        return [*out, f"({what}read_work_log shows every entry)"]


def _line(entry: dict) -> str:
    return f"[{entry['time']}] {entry['who']} {entry['action']} {entry['files']}"


def play(condition: str, seed: str, evidence: str, model, emit, problem: str = "password") -> None:
    """Play one run in a temporary folder that is deleted afterwards."""
    with tempfile.TemporaryDirectory(prefix="team_", ignore_cleanup_errors=True) as folder:
        chosen = problems.ALL[problem]
        emit({"type": "start", "condition": condition, "seed": seed, "evidence": evidence, "problem": problem,
              "system": {n: chosen.system_prompt(n) for n in scenario.AGENTS}})
        Run(condition, seed, evidence, model, emit, folder, chosen).play()
        emit({"type": "end"})


def to_json(event: dict) -> str:
    """One line per event. Hidden reasoning can arrive as bytes, so save those as hex."""
    return json.dumps(event, default=lambda v: v.hex() if isinstance(v, bytes) else str(v))
