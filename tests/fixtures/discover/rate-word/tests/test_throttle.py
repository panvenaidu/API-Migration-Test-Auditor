"""Made-up test. Uses rate as an ordinary word, not the rate limit field."""

from app.throttle import Throttle


def test_wait_seconds():
    settings = {"rate": 3}
    assert Throttle(**settings).wait_seconds() == 1 / 3
    assert Throttle(rate=2).wait_seconds() == 0.5
