"""A service folder that finished first-run setup and holds the caller token "tok"."""

from scuti_tool_common.admin_auth import AdminAuth
from scuti_tool_common.tokens import TokenStore, _hash

PASSWORD = "test-admin-pass"


def ready(settings):
    folder = getattr(settings, "state_dir", settings.data_dir)
    auth = AdminAuth(folder)
    if auth.needs_setup():
        assert auth.setup(auth.reset_password(), PASSWORD)
        path = folder / "tokens.json"
        path.write_text(
            '[{"id": "t0", "name": "test", "created": 0, "last_used": null, "hash": "%s"}]' % _hash("tok"), "utf-8")
    return settings
