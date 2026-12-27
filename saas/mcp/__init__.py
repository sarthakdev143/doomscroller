"""Remote MCP server (core agent). `mount(app)` is called by saas.main.create_app.

It also installs the core error envelope handler (saas.auth.errors.install) app-wide, because this is
the one app-level hook the core owns; the integrator may move that call into create_app.
"""
from fastapi import FastAPI


def mount(app: FastAPI) -> None:
    from ..auth import edge, errors
    from .server import mount as mount_mcp

    errors.install(app)
    from ..config import settings

    if settings.is_prod:
        from ..auth import crypto

        crypto.master_key()  # raises SecretKeyMissing: prod never starts without a persistent SAAS_SECRET_KEY
    # Install-order trap: add_middleware wraps the app, so EdgeGate must be installed last (outermost) — nothing
    # may add middleware after this call, or it would run outside the gate and miss the signed client IP (#182).
    edge.install(app)
    mount_mcp(app)
