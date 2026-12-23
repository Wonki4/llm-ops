"""When this portal's own reset job starts a member's budget again: at the same moments as LiteLLM."""

from datetime import datetime

import pytest

from app.jobs.reset_team_membership_budget import _next_reset

# LiteLLM keeps UTC without a time zone. 15:00 there is midnight in Seoul.
NOW = datetime(2026, 12, 22, 15, 20)


@pytest.mark.parametrize(
    ("duration", "ended", "following"),
    [
        ("1d", datetime(2026, 12, 22, 15), datetime(2026, 12, 23, 15)),
        ("7d", datetime(2026, 12, 20, 15), datetime(2026, 12, 27, 15)),
        ("1mo", datetime(2026, 11, 30, 15), datetime(2026, 12, 31, 15)),
        ("30d", datetime(2026, 11, 30, 15), datetime(2026, 12, 31, 15)),
        ("6h", datetime(2026, 12, 22, 15), datetime(2026, 12, 22, 21)),
        ("10d", datetime(2026, 12, 22, 15), datetime(2027, 1, 1, 15)),
        ("10d", datetime(2026, 12, 20, 15), datetime(2026, 12, 30, 15)),  # the job was away for two days
        ("365d", datetime(2026, 12, 22, 15), datetime(2027, 12, 22, 15, 20)),
        ("nonsense", datetime(2026, 12, 22, 15), None),
    ],
)
def test_the_next_reset_is_the_one_of_litellm(duration, ended, following):
    assert _next_reset(duration, ended, NOW) == following
