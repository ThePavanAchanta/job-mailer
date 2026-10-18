"""Free-tier guardrails.

Every search API call is recorded in the database *before* the request goes out, so even a
crash mid-run can't leave calls uncounted. Before each call, the guard checks:
  - Serper: lifetime credits used vs. the one-time free grant
  - this run: total search calls vs. per_run.max_search_calls
GitHub Actions minutes are checked once, before a run starts.
"""
import os

from .store import now


class BudgetExceeded(Exception):
    pass


def month_start(at=None):
    at = at or now()
    return at.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def on_github_actions():
    return os.environ.get("GITHUB_ACTIONS") == "true"


class Guard:
    def __init__(self, cfg, store):
        self.cfg = cfg
        self.store = store
        self.b = cfg["budgets"]
        self.run_calls = 0
        self.warnings = []

    # ----------------------------- usage numbers -----------------------------
    def serper_used(self):
        return self.store.api_calls_since("serper", None) + self.b["serper"].get("used_before_this_tool", 0)

    def github_minutes_used(self):
        return self.store.github_minutes_since(month_start())

    def usage(self):
        """Everything the dashboard needs about limits, as plain numbers."""
        b = self.b
        return {
            "serper": {"used": self.serper_used(), "stop_at": b["serper"]["stop_at"],
                       "limit": b["serper"]["free_credits"], "period": "lifetime (one-time grant)"},
            "github": {"used": round(self.github_minutes_used(), 1), "stop_at": b["github_actions"]["stop_at"],
                       "limit": b["github_actions"]["monthly_free_minutes"], "period": "this month"},
            "gmail": {"used": self.store.sent_today(), "stop_at": self.cfg["sending"]["daily_limit"],
                      "limit": 500, "period": "today"},
        }

    # ------------------------------- checks ----------------------------------
    def search_allowed(self):
        """Return (ok, reason) for making one more Serper call."""
        cap = self.b["per_run"]["max_search_calls"]
        if self.run_calls >= cap:
            return False, f"Per-run cap of {cap} search calls reached."
        used, stop = self.serper_used(), self.b["serper"]["stop_at"]
        if used >= stop:
            return False, (f"Serper free credits nearly used up ({used}/{self.b['serper']['free_credits']}, "
                           f"guard stops at {stop}).")
        return True, ""

    def record_call(self, provider, query, page):
        """Count the call before it is made."""
        self.run_calls += 1
        return self.store.add_api_call(provider, query, page)

    def check_github_minutes(self):
        if not on_github_actions():
            return
        g = self.b["github_actions"]
        used = self.github_minutes_used()
        if used + self.b["per_run"]["max_run_minutes"] + g["overhead_minutes_per_run"] > g["monthly_free_minutes"]:
            raise BudgetExceeded(
                f"GitHub Actions: {used:.0f} of {g['monthly_free_minutes']} free minutes used this month; "
                f"another run could go over. Skipping until next month.")
        if used >= g["stop_at"]:
            raise BudgetExceeded(
                f"GitHub Actions: {used:.0f} minutes used this month (stop_at {g['stop_at']}). "
                "Skipping until next month.")

    def warn(self, msg):
        self.warnings.append(msg)
        self.store.add_event("warning", msg)
