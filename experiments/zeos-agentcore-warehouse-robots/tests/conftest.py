from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

#: The suite needs well under 1 GiB. Capping the address space turns a runaway test
#: (say, a pagination loop fed by a mock) into a MemoryError instead of exhausting the host.
MEMORY_CAP_BYTES = 4 * 1024**3

if sys.platform == "linux":
    import resource

    _soft, _hard = resource.getrlimit(resource.RLIMIT_AS)
    _cap = MEMORY_CAP_BYTES if _hard == resource.RLIM_INFINITY else min(MEMORY_CAP_BYTES, _hard)
    if _soft == resource.RLIM_INFINITY or _soft > _cap:
        resource.setrlimit(resource.RLIMIT_AS, (_cap, _hard))


class FakeBedrock:
    """Stands in for ``AnthropicBedrock``: replies with the next scripted text each call."""

    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request):
        self.requests.append(request)
        text = self.replies.pop(0) if self.replies else "exit;"
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


@pytest.fixture
def fake_bedrock():
    return FakeBedrock
