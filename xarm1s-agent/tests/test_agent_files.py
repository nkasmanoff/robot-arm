"""Guards for the Claude Code subagent, skill and CLAUDE.md files in the repo root: the subagents
must stay read-only, and every tool they name must exist in the MCP server. Needs no hardware."""
import asyncio
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AGENTS = REPO / ".claude" / "agents"
SKILL = REPO / ".claude" / "skills" / "arm-task" / "SKILL.md"

EXPECTED_AGENTS = {"scene-analyst", "arm-planner", "plan-critic", "step-verifier"}
# Tools a subagent may use. None of these moves the arm (dry_run_plan only checks a plan).
READ_ONLY = {"look", "arm_status", "recent_actions", "list_poses", "dry_run_plan"}
MCP_PREFIX = "mcp__xarm1s__"


def frontmatter(path: Path) -> dict:
    text = path.read_text()
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not match:
        raise AssertionError(f"{path.name}: no frontmatter")
    out = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        out[key.strip()] = value.strip()
    return out


class AgentFileTests(unittest.TestCase):
    def test_all_four_agents_exist_and_are_named_after_their_files(self):
        found = {p.stem for p in AGENTS.glob("*.md")}
        self.assertEqual(found, EXPECTED_AGENTS)
        for name in EXPECTED_AGENTS:
            fm = frontmatter(AGENTS / f"{name}.md")
            self.assertEqual(fm["name"], name)
            self.assertGreater(len(fm["description"]), 40, name)

    def test_agents_list_tools_explicitly_and_cannot_move_the_arm(self):
        for name in EXPECTED_AGENTS:
            tools = [t.strip() for t in frontmatter(AGENTS / f"{name}.md")["tools"].split(",")]
            self.assertTrue(tools, name)
            for tool in tools:
                if tool.startswith(MCP_PREFIX):
                    self.assertIn(tool[len(MCP_PREFIX):], READ_ONLY, f"{name} may not use {tool}")
                else:
                    self.assertEqual(tool, "Read", f"{name}: unexpected tool {tool}")
                self.assertNotIn("*", tool, name)

    def test_every_named_mcp_tool_exists_in_the_server(self):
        from xarm_agent import server
        registered = {t.name for t in asyncio.run(server.mcp.list_tools())}
        self.assertTrue(READ_ONLY <= registered, READ_ONLY - registered)
        for name in EXPECTED_AGENTS:
            for tool in frontmatter(AGENTS / f"{name}.md")["tools"].split(","):
                tool = tool.strip()
                if tool.startswith(MCP_PREFIX):
                    self.assertIn(tool[len(MCP_PREFIX):], registered, f"{name}: {tool}")

    def test_agents_that_look_use_the_cheaper_model(self):
        self.assertEqual(frontmatter(AGENTS / "scene-analyst.md")["model"], "sonnet")
        self.assertEqual(frontmatter(AGENTS / "step-verifier.md")["model"], "sonnet")

    def test_planners_can_dry_run_but_nobody_but_the_orchestrator_can_run(self):
        for name in ("arm-planner", "plan-critic"):
            self.assertIn(f"{MCP_PREFIX}dry_run_plan", frontmatter(AGENTS / f"{name}.md")["tools"])
        for name in EXPECTED_AGENTS:
            tools = {t.strip() for t in frontmatter(AGENTS / f"{name}.md")["tools"].split(",")}
            self.assertNotIn(f"{MCP_PREFIX}run_plan", tools, name)

    def test_skill_and_claude_md_refer_to_the_real_agents(self):
        fm = frontmatter(SKILL)
        self.assertEqual(fm["name"], "arm-task")
        self.assertIn("argument-hint", fm)
        body = SKILL.read_text()
        self.assertIn("$ARGUMENTS", body)
        claude_md = (REPO / "CLAUDE.md").read_text()
        for name in EXPECTED_AGENTS:
            self.assertIn(name, body, f"skill does not mention {name}")
            self.assertIn(name, claude_md + body)


if __name__ == "__main__":
    unittest.main()
