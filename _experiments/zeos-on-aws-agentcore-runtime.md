---
title: "ZEOS on Amazon Bedrock AgentCore Runtime"
date: 2026-12-21
description: "Packages ZEOS -- a transformer operating system -- as an agent that runs inside Amazon Bedrock AgentCore Runtime. AgentCore hosts the agent process (session, scaling, observability); the ZEOS kernel inside it schedules, preempts, and journals jobs, deterministically on a scripted seat and live through Claude on Amazon Bedrock on a second seat."
layout: "experiment"
difficulty: "medium"
source_folder: "experiments/zeos-on-aws/agentcore-runtime"
tags:
  - "bedrock"
  - "agentcore"
  - "agentcore-runtime"
  - "zeos"
  - "python"
  - "kernel"
  - "scheduling"
  - "containers"
  - "observability"
technologies:
  - "Python 3.12+"
  - "Amazon Bedrock AgentCore Runtime"
  - "Amazon Bedrock (Claude)"
  - "Amazon ECR"
  - "AWS IAM"
  - "Amazon CloudWatch"
  - "Docker"
  - "ZEOS (metacognitionai/zeos, AGPL-3.0-only, pinned dependency)"
excerpt_separator: ""
---

{% raw %}
## Overview

"AgentCore runs the agent. ZEOS runs what's inside it." This experiment packages
[ZEOS](https://github.com/metacognitionai/zeos) -- "a transformer operating
system": priority-preemptive scheduling, interrupts, and a journal for
transformer-mediated jobs -- as an agent deployed to **Amazon Bedrock
AgentCore Runtime**. AgentCore Runtime hosts the process: one managed
session per invocation, scaling, identity, and observability. Everything
that process does once invoked is drive a ZEOS kernel, exactly as it would
on a laptop -- schedule two jobs, preempt them, journal every event -- and
return the journal plus a summary.

Two model seats are proven: `machine="scripted"` (deterministic, no model,
proves the AgentCore deploy independently) and `machine="bedrock"` (a live
Claude-on-Bedrock seat, vendored in from a sibling experiment once it
landed). See the experiment's own README for the full "what's real vs.
simulated" breakdown, architecture diagram, licensing notes (ZEOS is
AGPL-3.0-only and is installed as a pinned dependency, never copied into this
MIT-0 repository), and next steps (AgentCore Policy at the Gateway as an
outer deterministic lock, OTEL spans per journal event, vLLM for full
protected mode).

Deploy, invoke, and teardown scripts are included, along with trimmed
evidence of real local and remote runs.
{% endraw %}
