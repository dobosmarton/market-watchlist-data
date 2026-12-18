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

# On macOS, with launchd: `wl refresh` daily at `hour`, the late closes' pass at `late` (local time)
schedule hour="7" late="13":
    #!/usr/bin/env bash
    set -euo pipefail
    agents="$HOME/Library/LaunchAgents"
    logs="$HOME/Library/Logs/watchlist-data"
    mkdir -p "$agents" "$logs"
    load() {  # the job's name and hour, then the arguments of `wl`
        local label="local.watchlist-data.$1"
        "{{just_executable()}}" --justfile "{{justfile()}}" _plist "$@" > "$agents/$label.plist"
        plutil -lint -s "$agents/$label.plist"
        launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
        launchctl bootstrap "gui/$(id -u)" "$agents/$label.plist"
        echo "wl ${*:3} runs daily at $2:00; log: $logs/$1.log"
    }
    load refresh {{hour}} refresh
    load refresh-late {{late}} refresh prices --stale
    echo "run the refresh now: launchctl kickstart gui/$(id -u)/local.watchlist-data.refresh"
    echo "To wake a sleeping Mac five minutes before the refresh, run this once yourself:"
    printf '  sudo pmset repeat wakeorpoweron MTWRFSU %02d:55:00\n' $(( (10#{{hour}} + 23) % 24 ))
    echo "pmset -g sched shows it."

# Stop the daily refresh and the late pass
unschedule:
    #!/usr/bin/env bash
    set -euo pipefail
    for label in local.watchlist-data.refresh local.watchlist-data.refresh-late; do
        launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
        rm -f "$HOME/Library/LaunchAgents/$label.plist"
    done
    echo "daily refresh and late pass stopped"

# Print the launchd job `name` running `wl <args>` daily at `hour`, from launchd/refresh.plist
_plist name hour +args:
    #!/usr/bin/env bash
    set -euo pipefail
    uv="$(command -v uv)"
    strings=""
    for arg in {{args}}; do strings+="<string>$arg</string>"; done
    sed -e "s|@LABEL@|local.watchlist-data.{{name}}|" -e "s|@UV@|$uv|" -e "s|@ARGS@|$strings|" \
        -e "s|@REPO@|{{justfile_directory()}}|" -e "s|@PATH@|$(dirname "$uv"):/usr/bin:/bin|" \
        -e "s|@HOUR@|{{hour}}|" -e "s|@LOG@|$HOME/Library/Logs/watchlist-data/{{name}}.log|g" \
        launchd/refresh.plist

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
