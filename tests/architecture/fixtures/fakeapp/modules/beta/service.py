"""Beta service: allowed, goes through alpha.service."""

from fakeapp.modules.alpha import service


def doubled() -> int:
    return service.value() * 2
