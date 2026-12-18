# MCP server (use HarnessXGate from other agents)

HarnessXGate ships a zero-dependency stdio MCP server, so any MCP-capable agent
(OpenCode, Claude, Cursor, Hermes, Antigravity, ...) can call it as a tool provider.

## Run it

Install once (Python 3.10+, no extra packages):

```bash
pip install git+https://github.com/Eli-Mira/HarnessXGate.git
```

The server command is:

```bash
hxg mcp
```

The process speaks MCP over stdio and stays attached to the terminal that started it.

## Tools exposed

- `fleet_health`
- `fleet_status`
- `fleet_ask`
- `fleet_sessions`
- `fleet_catalog`
- `fleet_context_seed`
- `fleet_skills`
- `team_project`
- `team_mission`
- `center_snapshot`

## Client configuration

### OpenCode (`~/.config/opencode/opencode.json`)

```json
{
  "mcp": {
    "servers": {
      "harnessxgate": { "type": "local", "command": ["hxg", "mcp"] }
    }
  }
}
```

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "harnessxgate": { "command": "hxg", "args": ["mcp"] }
  }
}
```

### Cursor (`~/.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "harnessxgate": { "command": "hxg", "args": ["mcp"] }
  }
}
```

### Generic stdio client

- command: `hxg`
- args: `["mcp"]`
- transport: stdio

## Notes

- The server runs with the working directory of the client that launches it; fleet
  state files are written there (see `.gitignore`).
- No API keys are required by the MCP server itself; the engines it routes to use
  their own local credentials.
