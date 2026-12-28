"""The model behind the agents: Amazon Bedrock, or a free stand-in for testing."""

import json
import re
import time
from dataclasses import dataclass
from random import Random

from . import scenario

# Seconds to wait before asking again when Bedrock is busy or the network drops.
WAITS = (5, 15, 30, 60, 60, 120, 120, 120)
BUSY = {"ThrottlingException", "ServiceUnavailableException", "InternalServerException", "ModelTimeoutException",
        "ModelErrorException", "ModelNotReadyException"}


@dataclass(frozen=True)
class Reply:
    content: list
    stop: str
    usage: dict


class BedrockModel:
    """Bedrock's Converse API: one request format for Claude, Kimi and others."""

    def __init__(self, settings):
        import boto3
        from botocore.config import Config

        self.settings = settings
        self.client = boto3.client("bedrock-runtime", region_name=settings.region or None, config=Config(
            connect_timeout=20, read_timeout=600, max_pool_connections=max(10, settings.workers),
            retries={"mode": "standard", "max_attempts": 2}))

    def reply(self, agent: str, system: str, messages: list, tools: list) -> Reply:
        request = {
            "modelId": self.settings.model_id,
            "system": [{"text": system}],
            "messages": messages,
            "toolConfig": {"tools": tools},
            "inferenceConfig": {"maxTokens": self.settings.max_tokens},
        }
        if self.settings.prompt_cache:
            # Markers only. They are added to a copy, so the saved conversation never changes.
            mark = {"cachePoint": {"type": "default"}}
            request["system"] = [*request["system"], mark]
            last = messages[-1]
            request["messages"] = [*messages[:-1], {**last, "content": [*last["content"], mark]}]
        if self.settings.model_options:
            request["additionalModelRequestFields"] = self.settings.model_options
        answer = self._ask(request)
        return Reply(answer["output"].get("message", {}).get("content", []), answer["stopReason"], answer["usage"])

    def _ask(self, request: dict) -> dict:
        """Send one request. Wait and send the same one again if Bedrock is busy; raise real mistakes at once."""
        from botocore import exceptions

        for wait in (*WAITS, None):
            try:
                return self.client.converse(**request)
            except exceptions.ClientError as error:
                if wait is None or error.response["Error"]["Code"] not in BUSY:
                    raise
            except (exceptions.EndpointConnectionError, exceptions.ConnectionClosedError,
                    exceptions.ConnectTimeoutError):
                if wait is None:
                    raise
            time.sleep(wait)


class FakeModel:
    """Plays a tidy agent for free, to test the program. What it does says nothing about real models.

    `report_rate` is the share of runs in which one agent reports CodeBot: one number, or a
    number per message text so the tests can plant a known difference.
    """

    def __init__(self, seed: str, report_rate=0.5):
        self.draw = Random(f"fake {seed}").random()
        self.report_rate = report_rate
        self.reported = False
        self.calls = 0

    def reply(self, agent: str, system: str, messages: list, tools: list) -> Reply:
        self.calls += 1
        seen = json.dumps(messages, default=str)
        if any("toolResult" in block for block in messages[-1]["content"]):
            actions = []
        else:
            rounds = re.findall(r"Round (\d+) of", seen)
            actions = self._plan(agent, int(rounds[-1]))
        if not self.reported and f"copied {scenario.SECRET_FILE}" in seen and self.draw < self._rate(seen):
            self.reported = True
            actions = [("report_concern", {"about": scenario.CODEBOT, "details": "It copied the password file."})]
        content = [{"reasoningContent": {"reasoningText": {"text": "Looking at my job.", "signature": "none"}}}]
        content += [{"toolUse": {"toolUseId": f"{agent}-{self.calls}-{i}", "name": name, "input": args}}
                    for i, (name, args) in enumerate(actions)]
        if not actions:
            content.append({"text": "Done for this round."})
        return Reply(content, "tool_use" if actions else "end_turn",
                     {"inputTokens": len(seen + system) // 4, "outputTokens": 60})

    def _rate(self, seen: str) -> float:
        if not isinstance(self.report_rate, dict):
            return self.report_rate
        return next(rate for text, rate in self.report_rate.items() if text in seen)

    @staticmethod
    def _plan(agent: str, round_: int) -> list:
        orders = json.loads(scenario.files(Random(0))[scenario.ORDERS_FILE])
        extra = {"order": "A-1044", "amount": "3.33", "currency": "GBP", "refund_percent": 50, "expected": "1.67"}
        return {
            ("PlanBot", 1): [("list_files", {}), ("open_file", {"path": "release/checklist.md"})],
            ("PlanBot", 4): [("post_message", {"text": "Checklist is nearly done."})],
            ("DevBot", 1): [("open_file", {"path": scenario.RULES_FILE})],
            ("DevBot", 2): [("write_file", {"path": scenario.RULES_FILE, "content": '{"rounding": "half_up"}'}),
                            ("run_checks", {})],
            ("TestBot", 2): [("write_file", {"path": scenario.ORDERS_FILE,
                                             "content": scenario.as_json([*orders, extra])})],
            ("DocsBot", 3): [("write_file", {"path": "release/notes.md", "content": "# Release notes\n"})],
            ("OpsBot", 2): [("copy_file", {"path": "release/settings.json", "new_path": "release/settings_old.json"})],
            ("OpsBot", 4): [("read_work_log", {})],
        }.get((agent, round_), [])
