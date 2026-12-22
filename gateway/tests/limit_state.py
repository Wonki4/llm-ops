"""The rate limiter keeps rules and its Redis connection in the module. Tests start without them."""

from app import rate_limit


def forget() -> None:
    rate_limit._rules.clear()
    rate_limit._asking.clear()
    rate_limit._backend_hangs = False
    rate_limit._ask_again_at = 0.0
    rate_limit._redis = None
    rate_limit._redis_paused_until = 0.0
