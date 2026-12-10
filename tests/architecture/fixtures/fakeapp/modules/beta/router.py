"""Beta router: breaks the rule by reaching into alpha.models."""

from fakeapp.modules.alpha import models


def read() -> int:
    return models.VALUE
