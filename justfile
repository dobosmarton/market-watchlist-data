set dotenv-load := true

default: check

# Install dependencies (including dev tools) from the lockfiles
sync:
    uv sync --locked --all-extras
    pnpm --dir ui install --frozen-lockfile

# Format code
fmt:
    uv run ruff format .
    uv run ruff check --fix .
    pnpm --dir ui fmt

# Everything CI runs, in the same order
check:
    uv run ruff format --check .
    uv run ruff check .
    uv run basedpyright
    -uv run ty check
    uv run pytest
    pnpm --dir ui check

# Build the chart views (ui/) into src/wl/ui, where the MCP server serves them
ui:
    pnpm --dir ui build

test *args:
    uv run pytest {{args}}

# Fetch fresh data: fx, prices, financials (or one of them)
refresh *what="all":
    uv run wl refresh {{what}}

# Refresh everything daily at `hour` (local time) with launchd on macOS; logs in ~/Library/Logs
schedule hour="7":
    #!/usr/bin/env bash
    set -euo pipefail
    label=local.watchlist-data.refresh
    plist="$HOME/Library/LaunchAgents/$label.plist"
    logs="$HOME/Library/Logs/watchlist-data"
    uv="$(command -v uv)"
    mkdir -p "$logs" "$(dirname "$plist")"
    sed -e "s|@LABEL@|$label|" -e "s|@UV@|$uv|" -e "s|@REPO@|{{justfile_directory()}}|" \
        -e "s|@PATH@|$(dirname "$uv"):/usr/bin:/bin|" -e "s|@HOUR@|{{hour}}|" \
        -e "s|@LOGS@|$logs|g" launchd/refresh.plist > "$plist"
    plutil -lint -s "$plist"
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$plist"
    echo "wl refresh runs daily at {{hour}}:00; log: $logs/refresh.log"
    echo "run it now: launchctl kickstart gui/$(id -u)/$label"

# Stop the daily refresh
unschedule:
    #!/usr/bin/env bash
    set -euo pipefail
    label=local.watchlist-data.refresh
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    rm -f "$HOME/Library/LaunchAgents/$label.plist"
    echo "daily refresh stopped"

# Create or update the SQL marts (SQLMesh models in src/wl/transform)
build:
    uv run wl build

# Write the dashboard JSON files
export:
    uv run wl export

# Concepts missing from each company's latest fiscal year
gaps:
    uv run wl gaps

# Serve the data to Claude over MCP (stdio; Claude Code starts it from .mcp.json)
mcp:
    uv run wl mcp

# Resolve missing LEIs from GLEIF
resolve-ids:
    uv run wl resolve-ids
