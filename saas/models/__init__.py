"""Every SaaS table registers on saas.db.Base by being imported here.

Each module is owned by one agent (docs/saas/CONTRACT.md). Cross-module references use string
foreign keys ("users.id"), never imports of another agent's model classes at module import time.
"""
from . import core, billing, jobs, tracking, security, waitlist  # noqa: F401
from . import publish  # noqa: F401  (social posting, saas/publish)
from . import render  # noqa: F401  (remote rendering, saas/render)
from . import uploads  # noqa: F401  (chunked uploads, saas/jobs/chunked.py)
from . import webhooks  # noqa: F401  (outgoing webhooks, saas/webhooks)
from . import ops  # noqa: F401  (off-site backups, saas/jobs/offsite.py)
from . import autopilot  # noqa: F401  (Autopilot, saas/autopilot)
