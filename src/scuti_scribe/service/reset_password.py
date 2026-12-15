"""Forgotten admin password: `uv run python -m scuti_scribe.service.reset_password`."""
from __future__ import annotations

import sys
from pathlib import Path

from scuti_tool_common.admin_auth import AdminAuth
from scuti_tool_common.runtime import load_env_file

from .config import load_settings


def main() -> None:
    env_file = Path.cwd() / ".env"
    if "--dotenv" in sys.argv[1:] and env_file.is_file():
        load_env_file(env_file)
    code = AdminAuth(load_settings().state_dir).reset_password()
    print(f"Password cleared. Open the admin page and enter the setup code {code}")


if __name__ == "__main__":
    main()
