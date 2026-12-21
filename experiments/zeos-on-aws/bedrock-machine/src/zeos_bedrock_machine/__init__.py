"""A ZEOS machine seat backed by Claude on Amazon Bedrock.

``BedrockClaudeMachine`` is the public entry point: a drop-in ``MachineBackend``
for the `ZEOS <https://github.com/metacognitionai/zeos>`_ kernel (AGPL-3.0-only,
pulled in as a pip/uv dependency -- never vendored here) that answers each of a
job's turns by calling Amazon Bedrock instead of the Anthropic direct API or a
scripted tape. See ``bedrock_machine.py`` for the implementation and this
package's ``README.md`` for what is real versus simulated.
"""

from .bedrock_machine import COUNT_ABI, DEFAULT_MODEL, BedrockClaudeMachine

__all__ = ["BedrockClaudeMachine", "COUNT_ABI", "DEFAULT_MODEL"]
