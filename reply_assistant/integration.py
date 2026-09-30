"""A tiny host hook. No changes to GM interpretation, routing or task execution."""
import os
import sqlite3
import warnings

from .api import create_app
from .simulator import SimulatorContextProvider


def mount_reply_assistant(host, core):
    production = os.getenv("GM_AGENT_ENVIRONMENT", "").lower() == "production"
    if os.getenv("REPLY_ASSIST_ENABLED", "true").lower() in {"0", "false", "no"}:
        return
    try:
        app = create_app(provider=None if production else SimulatorContextProvider(core), simulator=not production)
    except (ValueError, sqlite3.Error, OSError):
        warnings.warn("Reply Assistant configuration unavailable; GM remains enabled", RuntimeWarning)
        return
    host.mount("/reply-assist", app)
    host.state.reply_assistant = app.state.reply_service
