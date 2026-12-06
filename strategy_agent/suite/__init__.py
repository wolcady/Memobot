"""Ten-strategy suite (paper simulation).  Strategies only produce raw technical results;
news policy, risk and execution stay with their own agents."""

# load the registry first: structural.py / s11.py are registered from strategies.py (import order)
from . import strategies  # noqa: E402,F401
