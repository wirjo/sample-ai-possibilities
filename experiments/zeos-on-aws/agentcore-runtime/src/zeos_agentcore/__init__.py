"""ZEOS running inside Amazon Bedrock AgentCore Runtime.

AgentCore hosts the agent process (session, identity, scaling, observability).
ZEOS is what runs *inside* that process: the kernel that schedules, preempts,
and journals the jobs the model seat is asked to run. This package only wires
the two together -- it contains no ZEOS kernel code of its own. ZEOS is a
dependency (AGPL-3.0-only, installed from its upstream git repository, pinned
to a commit -- see ../requirements.txt), never vendored.
"""
