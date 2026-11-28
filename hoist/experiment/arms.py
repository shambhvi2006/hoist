"""Experiment arm names vs the variant keys stored in Flagsmith.

Flagsmith reserves the variant key "control" (verified 2026-11-28: HTTP 400 '"control" is a
reserved variant key'), so the control arm's Flagsmith key is "baseline". Hoist still calls the
arms control/treatment everywhere else.
"""

ARMS = ("control", "treatment")
FLAGSMITH_KEY = {"control": "baseline", "treatment": "treatment"}
_ARM_OF_KEY = {v: k for k, v in FLAGSMITH_KEY.items()}


def arm_of(key: str | None) -> str | None:
    """Map a Flagsmith variant key (or an arm name) to its arm; anything else is None."""
    if not isinstance(key, str):
        return None
    k = key.lower()
    return _ARM_OF_KEY.get(k) or (k if k in ARMS else None)
