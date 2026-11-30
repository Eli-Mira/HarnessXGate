# Media Capture Steps

No existing screenshots or GIFs found in the repository. Use the steps below to capture real media.

## Dashboard Screenshot

1. Install HarnessXGate and at least one engine (e.g., Ollama with `qwen2.5-coder`):
   ```bash
   pip install git+https://github.com/Eli-Mira/HarnessXGate.git
   ollama pull qwen2.5-coder
   ```

2. Start the dashboard:
   ```bash
   hxg
   ```

3. Open `http://127.0.0.1:7878` in a browser.

4. Capture screenshot:
   - **macOS**: `Cmd+Shift+4` → select window → save as `docs/media/dashboard.png`
   - **Windows**: `Win+Shift+S` → select window → save as `docs/media/dashboard.png`
   - **Linux**: `gnome-screenshot -w` → save as `docs/media/dashboard.png`

## Terminal CLI Demo GIF

1. Ensure at least one engine is ready (`hxg health` should show one `healthy`).

2. Record terminal session:
   - **asciinema** (recommended):
     ```bash
     asciinema rec docs/media/cli-demo.cast
     # Run: hxg ask "Write a Python function to parse CSV safely"
     # Exit with Ctrl+D
     asciinema2gif docs/media/cli-demo.cast docs/media/cli-demo.gif
     ```
   - **ttygif** (alternative):
     ```bash
     ttygif --in docs/media/cli-demo.cast --out docs/media/cli-demo.gif
     ```

3. Optimize GIF (optional):
   ```bash
   gifsicle -O3 --colors 256 docs/media/cli-demo.gif -o docs/media/cli-demo.gif
   ```

## MCP Integration Screenshot

1. Configure MCP in Claude Desktop / Cursor / Hermes:
   ```json
   {
     "mcpServers": {
       "harnessxgate": {
         "command": "hxg",
         "args": ["mcp"]
       }
     }
   }
   ```

2. Restart the AI client, invoke `fleet_health` tool.

3. Capture the tool result panel as `docs/media/mcp-health.png`.

## Architecture Diagram

The architecture diagram is at `docs/architecture.html` (self-contained dark-themed HTML with inline SVG). Open in browser and capture if needed:
```bash
# macOS
open docs/architecture.html
# Linux
xdg-open docs/architecture.html
```

## Commit Media

After capturing, commit files:
```bash
git add docs/media/
git commit -m "docs: add dashboard screenshot and CLI demo GIF"
```