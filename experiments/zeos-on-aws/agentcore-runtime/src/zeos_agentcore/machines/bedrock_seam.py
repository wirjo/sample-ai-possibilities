"""The seam for a live Bedrock model seat.

``machine="scripted"`` (the default) is the deterministic path this experiment
proves independently: no model, no network, same journal every run. This
module is where a *live* model seat plugs in instead -- a ``MachineBackend``
(``zeos.machine.base.MachineBackend``) whose ``decode()`` asks Amazon Bedrock
for each token boundary rather than replaying a script.

Status: wired. ``BedrockClaudeMachine`` (vendored into
``zeos_agentcore.machines.bedrock_claude_machine`` from the sibling
``sai-zeos-bedrock`` experiment -- see that module's docstring) landed while
this runtime was being built, so ``machine="bedrock"`` now drives a real
``anthropic.AnthropicBedrock`` call per token boundary through the kernel's
``CommandSeat`` machinery, with ``COUNT_ABI`` (say/spawn/exit) as the
vocabulary a job speaks. Needs ``bedrock:InvokeModel`` on the execution role
(already granted -- see ``scripts/deploy.py``'s ``BedrockModelInvocation``
statement) and a reachable Claude inference profile in the runtime's region.
"""

from __future__ import annotations

from zeos.machine.base import MachineBackend

__all__ = ["load_bedrock_machine"]


def load_bedrock_machine(*, block_size: int = 16, **kwargs: object) -> MachineBackend:
    """Return a live Bedrock-backed ``MachineBackend``.

    ``kwargs`` forwards to ``BedrockClaudeMachine`` (``model``, ``aws_region``,
    ``effort``, ``max_tokens``, ``max_retries``). Still fails loudly (not a
    silent fallback to the scripted seat) if the vendored machine can't be
    imported -- e.g. the ``anthropic`` extra isn't installed in whatever is
    running this -- via ``SeamNotWired``, so a caller who asked for
    ``machine="bedrock"`` is never quietly given the scripted one instead.
    """
    try:
        from zeos_agentcore.machines.bedrock_claude_machine import (
            COUNT_ABI,
            BedrockClaudeMachine,
        )
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        from zeos_agentcore.runner import SeamNotWired

        raise SeamNotWired(
            f"machine='bedrock' failed to import BedrockClaudeMachine: {exc}. "
            "Is the 'anthropic[bedrock]' dependency installed?"
        ) from exc

    kwargs.setdefault("abi", COUNT_ABI)
    return BedrockClaudeMachine(block_size=block_size, **kwargs)
