"""Picks the OS scheduler backend. Every backend provides:

  install_agent(cfg)       register or update the agent's job (honours enabled/inevitable/schedule)
  install_reconcile()      register the login job (and on macOS the KeepAlive hub job)
  start_hub()              start the hub now if it is not running
  uninstall(name) -> bool  remove the job
  set_enabled(cfg)         pause or resume the job
  task_info() -> {name: {"registered": bool, "state": str, "next": iso|None}}
  RECONCILE                name of the login job
"""
import sys

if sys.platform == "win32":
    from scheduler_win import *  # noqa: F401,F403
    from scheduler_win import RECONCILE  # noqa: F401
elif sys.platform == "darwin":
    from scheduler_mac import *  # noqa: F401,F403
    from scheduler_mac import RECONCILE  # noqa: F401
else:
    raise SystemExit("agent-maker supports Windows and macOS only")
