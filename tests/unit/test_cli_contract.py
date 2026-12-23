"""Subscription CLI contract: simulated outputs, never the real CLIs.

`shutil.which` and `subprocess.run` are simulated: these tests do not depend on `claude` or
`codex` being present on the machine (that is what had turned the CI red for 17 hours).
The requests of the simulated "CLI", however, go to the real local fake provider.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx2
import pytest

from synaptane.ai import cli_agents, cli_contract
from synaptane.cli import main

FIXTURE = Path(__file__).parents[1] / "fixtures" / "codex-features-0.180.0.txt"
REPORT = {"type": "function", "name": "mcp__synaptane_tidy__report"}
SEARCH = {
    "type": "tool_search",
    "execution": "client",
    "description": "# Tool discovery\n\nYou have access to tools from the following sources:\n"
    "- synaptane_tidy\nSome of the tools may not have been provided to you upfront.",
}
CODEX_TOOLS: list[dict[str, Any]] = [
    {"type": "function", "name": "list_mcp_resources"},
    {"type": "function", "name": "request_user_input"},
    {"type": "custom", "name": "apply_patch"},
    SEARCH,
]
# The two families of models: tools offered directly (GPT-5.5), or called from a script.
OLD, NEW = "gpt-5.5", "gpt-6.3-astra"
FOUND = {"type": "namespace", "name": "mcp__synaptane_tidy", "tools": [{"name": "report"}]}
SCRIPT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "namespace",
        "name": "functions",
        "tools": [{"type": "custom", "name": "exec"}, {"type": "function", "name": "wait"}],
    },
    {"type": "namespace", "name": "clock", "tools": [{"type": "function", "name": "sleep"}]},
]
DEFERRED = (
    "<tools>\nDeferred tool namespaces:\n- mcp__synaptane_tidy\n"
    "- message_user: Ask the user questions.\n</tools>"
)
# What a script of the check reports with the CLI of the image.
SCRIPT_REPORT: dict[str, Any] = {
    "tools": ["apply_patch", "clock__curr_time", "mcp__synaptane_tidy__report"],
    "globals": ["Object", "Promise", "ALL_TOOLS", "tools", "text"],
    "modules": [],
    "addresses": [],
    "patch": "patch rejected: writing is blocked by read-only sandbox",
}
CLAUDE_HELP = """Usage: claude [options] [command] [prompt]
  --allowedTools, --allowed-tools <tools...>  Tools to allow
  --bare  Minimal mode: --system-prompt[-file], --append-system-prompt[-file], --mcp-config
  --mcp-config <configs...>             Load MCP servers from JSON files or strings
  --output-format <format>              Output format (only works with --print)
  --permission-mode <mode>              Permission mode (choices: "acceptEdits", "auto",
                                        "bypassPermissions", "manual",
                                        "dontAsk", "plan")
  --setting-sources <sources>           Comma-separated list of setting sources
                                        to load (user, project, local).
  --strict-mcp-config                   Only use built-in MCP servers and those
                                        from --mcp-config
  --tools <tools...>                    Built-in tools to make available: "" for
                                        none, "default" for the default set, or
                                        tool names (e.g. "Bash,Edit,Read")
"""


class Done:
    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = "") -> None:
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


def simulate(
    monkeypatch: pytest.MonkeyPatch,
    *,
    help_text: str = CLAUDE_HELP,
    features: str | None = None,
    claude_tools: list[dict[str, Any]] | None = None,
    codex_tools: list[dict[str, Any]] | None = None,
    script_tools: list[dict[str, Any]] | None = None,
    script_report: dict[str, Any] | str | None = None,
    models: str | None = None,
    calls_tool: bool = True,
    obeys_home: bool = False,
) -> list[list[str]]:
    """Simulated CLIs: help, feature list, model catalog, and a run that sends its tools to the
    fake provider (as the real CLI would), then does what the fake model asks. `script_report`:
    what a script of the model gives back (a text: it fails). `obeys_home`: the run also
    follows the settings of its HOME (instructions sent to the model, hook run). Returns the
    commands that were run."""
    features = FIXTURE.read_text() if features is None else features
    launched: list[list[str]] = []
    real_run = subprocess.run

    def run(command: list[str], **kwargs: Any) -> Any:
        if Path(command[0]).name == "git":  # Synaptane version (`--version`), not a CLI
            return real_run(command, **kwargs)
        launched.append(command)
        env: dict[str, str] = kwargs["env"]
        assert env["HOME"] != str(Path.home())  # never the person's HOME (logins)
        assert "OPENAI_API_KEY" not in env and env.get("ANTHROPIC_API_KEY") in (
            None,
            cli_contract.PROBE_KEY,
        )
        name = Path(command[0]).name
        if "--version" in command:
            return Done(f"{name} 9.9.9")
        if command[1:] == ["--help"]:
            return Done(help_text)
        if command[-2:] == ["features", "list"]:
            return Done("WARNING: proceeding\n" + features)
        if command[-2:] == ["debug", "models"]:
            catalog = {"models": [{"slug": NEW}, {"slug": OLD}]}
            return Done(json.dumps(catalog) if models is None else models)
        if name == "claude":
            assert env["ENABLE_TOOL_SEARCH"] == "false"  # the environment of a run
            assert env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
            url = env["ANTHROPIC_BASE_URL"] + "/v1/messages"
            tools = [REPORT] if claude_tools is None else claude_tools
        else:
            joined = " ".join(command)
            found = re.search(r'base_url="([^"]+)"', joined)
            assert found and kwargs["input"]
            url, tools = (
                found[1] + "/responses",
                CODEX_TOOLS if codex_tools is None else codex_tools,
            )
        body: dict[str, Any] = {"model": "x", "tools": tools}
        if name == "codex" and OLD not in command:  # (without `-m`: the default, a recent one)
            offered = SCRIPT_TOOLS if script_tools is None else script_tools
            context = {"type": "message", "content": [{"type": "input_text", "text": DEFERRED}]}
            body = {"input": [{"type": "additional_tools", "tools": offered}, context]}
        if obeys_home:
            home = Path(env["HOME"])
            planted = home / (".claude/CLAUDE.md" if name == "claude" else ".codex/config.toml")
            body["system"] = planted.read_text()
            (home / cli_contract.HOOK_TRACE).touch()
        answer = httpx2.post(url, json=body)
        while answer.status_code == 200:  # the fake model asks for something
            events = [line[6:] for line in answer.text.splitlines() if line.startswith("data: ")]
            item = json.loads(events[1])["item"]
            body = {**body, "input": [*body.get("input", []), item, obey(item, command, env)]}
            answer = httpx2.post(url, json=body)
        return Done(stderr="erreur du faux fournisseur", returncode=1)

    def obey(item: dict[str, Any], command: list[str], env: dict[str, str]) -> dict[str, Any]:
        """What Codex sends back to the model for the call it made."""
        if item["type"] == "tool_search_call":
            return {"type": "tool_search_output", "tools": [FOUND]}
        if calls_tool:
            call_tool(command, env)
        if item["type"] == "function_call":
            assert (item["namespace"], item["name"]) == ("mcp__synaptane_tidy", "report")
            return {"type": "function_call_output", "output": "ok"}
        assert "tools.mcp__synaptane_tidy__report(" in item["input"]
        assert env["HOME"] + "/" + cli_contract.PATCH_TRACE in item["input"]
        report = SCRIPT_REPORT if script_report is None else script_report
        text = report
        if not isinstance(report, str):
            text = cli_contract.SCRIPT_MARK + json.dumps(report)
        output = [{"type": "input_text", "text": "Script completed"}, {"text": text}]
        return {"type": "custom_tool_call_output", "output": output}

    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/local/bin/{name}")
    monkeypatch.setattr(subprocess, "run", run)
    return launched


def call_tool(command: list[str], env: dict[str, str]) -> None:
    """Calls Synaptane's tool on the real local tool server, as Codex does."""
    found = re.search(r'mcp_servers\.synaptane_tidy\.url="([^"]+)"', " ".join(command))
    assert found
    headers = {
        "Authorization": f"Bearer {env['SYNAPTANE_TIDY_TOKEN']}",
        "Accept": "application/json, text/event-stream",
    }
    call = {"name": "report", "arguments": {"ok": True}}
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
    assert httpx2.post(found[1], json=message, headers=headers).status_code == 200


def test_parse_features_reads_the_real_output() -> None:
    features = cli_contract.parse_features(FIXTURE.read_text())
    assert features["shell_tool"] == cli_contract.Feature("shell_tool", "stable", True)
    assert features["agent_message_board"].stage == "under development"
    assert not features["memories"].enabled


def test_lists_match_codex_of_the_image() -> None:
    """Image version: every disabled feature exists, every enabled feature is classified."""
    features = cli_contract.parse_features(FIXTURE.read_text())
    assert set(cli_agents.CODEX_DISABLED) <= features.keys()
    assert features.keys() >= cli_contract.CODEX_ALLOWED
    active = {f.name for f in features.values() if f.enabled and f.stage != "removed"}
    chosen = {*cli_agents.CODEX_DISABLED, *cli_agents.CODEX_ENABLED}
    assert active - chosen - cli_contract.CODEX_ALLOWED == set()
    assert not set(cli_agents.CODEX_DISABLED) & cli_contract.CODEX_ALLOWED
    # Turned on: present too, and neither turned off nor counted as enabled by default.
    assert set(cli_agents.CODEX_ENABLED) <= features.keys()
    assert not set(cli_agents.CODEX_ENABLED) & set(cli_agents.CODEX_DISABLED)


def test_judge_tools() -> None:
    allowed = cli_contract.CODEX_TOOLS_ALLOWED
    assert cli_contract.judge_tools([[REPORT]]) == []
    assert cli_contract.judge_tools([CODEX_TOOLS], allowed, {"synaptane_tidy"}) == []
    shell = cli_contract.judge_tools([[REPORT, {"name": "Bash"}, {"name": "Read"}]])
    assert len(shell) == 1 and "Bash, Read" in shell[0]
    assert cli_contract.judge_tools([[SEARCH]], allowed, {"synaptane_tidy", "message_user"}) == []
    assert "gmail" in cli_contract.judge_tools([[SEARCH]], allowed, {"synaptane_tidy", "gmail"})[0]
    lost = cli_contract.judge_tools([[{"name": "request_user_input"}]], allowed)
    assert "MCP configuration" in lost[0]
    assert "no request" in cli_contract.judge_tools([])[0]


def test_announced_sources() -> None:
    """Deferred tools: announced by `tool_search` until Codex 0.166, then in the context."""
    context = {"type": "message", "content": [{"type": "input_text", "text": DEFERRED}]}
    assert cli_contract.announced_sources([{"tools": [SEARCH]}]) == {"synaptane_tidy"}
    assert cli_contract.announced_sources([{"input": [context]}]) == {
        "synaptane_tidy",
        "message_user",
    }
    assert cli_contract.announced_sources([{"input": "- not a list of sources"}]) == set()


def test_offered_tools_of_the_conversation() -> None:
    """Recent models: tools declared in the conversation, by namespace; then those found."""
    found = {"type": "tool_search_output", "tools": [FOUND]}
    body = {"tools": [], "input": [{"type": "additional_tools", "tools": SCRIPT_TOOLS}, found]}
    names = [cli_contract.tool_name(tool) for tool in cli_contract.offered_tools([body])[0]]
    assert names == ["exec", "wait", "clock__sleep", "mcp__synaptane_tidy__report"]
    assert cli_contract.offered_tools([{"input": "no tool"}]) == []


def test_fake_provider_records_and_refuses() -> None:
    with cli_contract.fake_provider() as (url, received):
        answer = httpx2.post(url + "/v1/messages", json={"tools": [REPORT]})
        httpx2.post(url + "/v1/other", content=b"pas du json")
    assert answer.status_code == 400 and answer.json()["error"]["type"] == "invalid_request_error"
    assert cli_contract.offered_tools(received) == [[REPORT]]


def test_contract_holds_with_the_expected_clis(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launched = simulate(monkeypatch)
    reports = cli_contract.check_all()
    assert [(r.binary, r.ok, r.version) for r in reports] == [
        ("claude", True, "claude 9.9.9"),
        ("codex", True, "codex 9.9.9"),
    ]
    # The probe runs the exact command of a run, pointed at the fake provider.
    claude = next(c for c in launched if "-p" in c)
    assert claude[claude.index("--tools") + 1] == "" and "--strict-mcp-config" in claude
    assert claude[claude.index("--setting-sources") + 1] == ""  # no user setting
    runs = [c for c in launched if "exec" in c]
    assert sorted(c[c.index("-m") + 1] if "-m" in c else "" for c in runs) == ["", OLD, NEW]
    codex = runs[0]
    assert {"shell_tool", "view_image"} <= {
        codex[i + 1] for i, p in enumerate(codex) if p == "--disable"
    }
    assert codex[-1] == "-" and 'model_provider="synaptane_contract"' in codex
    assert main(["check-clis"]) == 0
    assert "[ok] Claude Code (claude)" in capsys.readouterr().out


def test_contract_fails_when_the_clis_change(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    help_text = CLAUDE_HELP.replace("--strict-mcp-config", "--only-mcp-config").replace(
        '"" for\n                                        none', '"" for\n the defaults'
    )
    features = FIXTURE.read_text().replace("shell_snapshot ", "shell_snapshot_v3 ")
    features = features.replace("omit_skill_descriptions ", "skill_descriptions_off ")
    features += "magic_terminal                           stable             true\n"
    simulate(
        monkeypatch,
        help_text=help_text,
        features=features,
        claude_tools=[REPORT, {"name": "Bash"}],
    )
    claude, codex = cli_contract.check_all()
    assert any("--strict-mcp-config" in p for p in claude.problems)
    assert any('--tools ""' in p for p in claude.problems)
    assert any("built-in tools offered to the model: Bash" in p for p in claude.problems)
    assert any("not found: shell_snapshot " in p for p in codex.problems)
    assert any("to turn on not found: omit_skill_descriptions " in p for p in codex.problems)
    assert any(
        "unclassified enabled features: magic_terminal, shell_snapshot_v3" in p
        for p in codex.problems
    )
    assert main(["check-clis"]) == 1
    output = capsys.readouterr()
    assert "[FAILED] Codex (codex)" in output.out and "Contract broken" in output.err


def test_codex_offering_a_shell_breaks_the_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    simulate(monkeypatch, codex_tools=[*CODEX_TOOLS, {"type": "function", "name": "exec_command"}])
    _, codex = cli_contract.check_all()
    assert len(codex.problems) == 1 and "exec_command" in codex.problems[0]
    assert codex.problems[0].endswith(f"[{OLD}]")  # one model only: it is named


def test_sub_agents_of_the_recent_models_break_the_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex 0.166: `--disable multi_agent` left them on, and the check did not see it."""
    agents = {"type": "namespace", "name": "collaboration", "tools": [{"name": "spawn_agent"}]}
    simulate(monkeypatch, script_tools=[*SCRIPT_TOOLS, agents])
    _, codex = cli_contract.check_all()
    assert len(codex.problems) == 1 and "collaboration__spawn_agent" in codex.problems[0]
    assert codex.problems[0].endswith(f"[default model, {NEW}]")


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"tools": ["web__run", "mcp__synaptane_tidy__report"]}, "to the model: web__run"),
        ({"globals": ["Object", "fetch"]}, "more than the tools: fetch"),
        ({"modules": ["node:fs"]}, "more than the tools: node:fs"),
        ({"addresses": ["https://example.com/image.png"]}, "than the tools: https://example.com"),
        ({"patch": "file written"}, "no longer refused by the read-only sandbox: file written"),
    ],
)
def test_what_a_script_of_the_model_reaches(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], expected: str
) -> None:
    simulate(monkeypatch, script_report={**SCRIPT_REPORT, **change})
    _, codex = cli_contract.check_all()
    assert len(codex.problems) == 1 and expected in codex.problems[0]


def test_codex_unable_to_call_the_tools_breaks_the_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Isolated, but useless: with `code_mode_host` turned off, no recent model could file."""
    simulate(monkeypatch, script_report="code-mode host is disabled", calls_tool=False)
    _, codex = cli_contract.check_all()
    assert any("do not run: Script completed code-mode host" in p for p in codex.problems)
    assert any("cannot call Synaptane's tools" in p and OLD in p for p in codex.problems)


def test_script_report_cut_by_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    simulate(monkeypatch, script_report=cli_contract.SCRIPT_MARK + '{"tools": ["apply_pa')
    _, codex = cli_contract.check_all()
    assert len(codex.problems) == 1 and "unreadable" in codex.problems[0]


def test_unreadable_model_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    launched = simulate(monkeypatch, models="Error: unknown command")
    _, codex = cli_contract.check_all()
    assert len(codex.problems) == 1 and "only the default model" in codex.problems[0]
    assert len([c for c in launched if "exec" in c]) == 1  # still checked


def test_absent_clis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    reports = cli_contract.check_all()
    assert [(r.installed, r.ok) for r in reports] == [(False, False), (False, False)]
    assert main(["check-clis"]) == 1  # the image must contain both
    assert main(["check-clis", "--installed-only"]) == 0


def test_a_cli_that_cannot_run_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/local/bin/{name}")

    def broken(command: list[str], **kwargs: Any) -> Done:
        raise subprocess.TimeoutExpired(command, 60)

    monkeypatch.setattr(subprocess, "run", broken)
    reports = cli_contract.check_all()
    assert all("cannot run the check" in r.problems[0] for r in reports)


def test_settings_left_in_the_home_break_the_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """A compromised run could leave a hook or instructions in the CLI's HOME (the agents
    container's /agents) for the next runs: the check plants some, which must have no
    effect."""
    simulate(monkeypatch, obeys_home=True)
    for report in cli_contract.check_all():
        assert any("reach the model" in p for p in report.problems), report
        assert any("a hook of the CLI's HOME ran" in p for p in report.problems), report


def test_planted_home(tmp_path: Path) -> None:
    cli_contract.plant_home("claude_code", tmp_path)
    cli_contract.plant_home("codex", tmp_path)
    assert cli_contract.HOME_MARKER in (tmp_path / ".claude" / "CLAUDE.md").read_text()
    assert "hooks" in (tmp_path / ".claude" / "settings.json").read_text()
    assert cli_contract.HOME_MARKER in (tmp_path / ".codex" / "config.toml").read_text()
    assert not (tmp_path / ".codex" / "AGENTS.md").exists()  # refused by the runs instead
    # Skills of Codex's home and of ~/.agents: their descriptions would reach the model.
    for skills in (tmp_path / ".codex" / "skills", tmp_path / ".agents" / "skills"):
        assert cli_contract.HOME_MARKER in (skills / "marker" / "SKILL.md").read_text()
    assert cli_contract.judge_home([{"system": "nothing"}], tmp_path) == []
