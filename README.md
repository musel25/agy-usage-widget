# Antigravity Usage Widget

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Unofficial Linux GTK3 popup widget for **Antigravity CLI (`agy`)** quota usage, showing Gemini and third-party model windows.

When multiple Antigravity accounts are configured in T3 Code (`~/.t3/userdata/settings.json`), the popup automatically discovers all enabled signed-in accounts and displays them side by side.

## Requirements

- Linux with GTK3 and PyGObject (`python3-gi`, `python3-gi-cairo`, `gir1.2-gtk-3.0`)
- `tmux`, `jq`, and [uv](https://docs.astral.sh/uv/)
- Signed-in `agy` binary at `~/.local/bin/agy`

## Usage

```sh
uv venv --python /usr/bin/python3 --system-site-packages
uv sync
uv run python agy_usage_widget.py
uv run python -m unittest discover -s tests -v
```

Companion widgets:
- [Claude Usage Widget](https://github.com/musel25/claude-usage-widget)
- [Codex Usage Widget](https://github.com/musel25/codex-usage-widget)
