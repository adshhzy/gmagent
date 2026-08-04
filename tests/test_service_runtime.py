from __future__ import annotations

from gmagent.service_runtime import configure_service_event_loop_policy


class _FakeAsyncio:
    def __init__(self) -> None:
        self.policy = None

    class WindowsSelectorEventLoopPolicy:
        pass

    def set_event_loop_policy(self, policy) -> None:
        self.policy = policy


def test_windows_service_uses_selector_event_loop_policy() -> None:
    fake = _FakeAsyncio()

    selected = configure_service_event_loop_policy(
        platform="win32",
        asyncio_module=fake,
    )

    assert selected == "windows_selector"
    assert isinstance(fake.policy, fake.WindowsSelectorEventLoopPolicy)


def test_non_windows_service_keeps_platform_default_policy() -> None:
    fake = _FakeAsyncio()

    selected = configure_service_event_loop_policy(
        platform="linux",
        asyncio_module=fake,
    )

    assert selected == "platform_default"
    assert fake.policy is None
