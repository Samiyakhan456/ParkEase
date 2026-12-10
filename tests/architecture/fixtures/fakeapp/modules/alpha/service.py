"""Alpha public interface."""

from fakeapp.modules.alpha import models


def value() -> int:
    return models.VALUE
