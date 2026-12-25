# AWS resources, permissions and cost

## What deploy.py creates

`python scripts/deploy.py` creates these in the Region from `AWS_REGION` (default `us-east-1`),
using the credentials from `AWS_PROFILE` or the environment. Every resource that takes tags
is tagged `project=zeos-agentcore-warehouse-robots`. Policies, Gateway targets and log groups
cannot be tagged by `deploy.py`, so `teardown.py` finds them by name. Run it again after a change and it updates what
exists. It writes the Gateway URL, the Runtime ARN and the resource ids to
`.deploy/outputs.json`, which is git-ignored.

| Resource | Name | Purpose |
| --- | --- | --- |
| IAM role | `zeos-warehouse-robot-sim-role` | Lets the Lambda function write its logs |
| Lambda function | `zeos-warehouse-robot-sim` | The simulated robot. It echoes each command as done (arm64, 128 MB) |
| Policy engine | `zeos_warehouse_robots` | Holds the four Cedar policies in [policies/](../policies/README.md) |
| IAM role | `zeos-warehouse-gateway-role` | The Gateway's execution role |
| AgentCore Gateway | `zeos-warehouse-robots` | MCP, IAM (SigV4) inbound auth, policy engine in `ENFORCE` mode |
| Gateway targets | `drive`, `arm`, `door`, `wms` | One per device, all on the Lambda function, with inline tool schemas from [src/zeos_warehouse/tools.py](../src/zeos_warehouse/tools.py) |
| ECR repository | `zeos-warehouse-robots` | The Runtime image, scanned on push |
| IAM role | `zeos-warehouse-mission-role` | The Runtime's execution role: the identity every mission's Gateway calls carry |
| AgentCore Runtime | `zeos_warehouse_robots` | Hosts the kernel. Public network mode, sessions end after 5 idle minutes or 30 minutes in total |

`python scripts/deploy.py --skip-runtime` stops after the policies. That is enough for
`python -m zeos_warehouse --gateway live` and `scripts/check_gateway.py` from your machine,
without Docker.

The Gateway is created with `exceptionLevel: DEBUG`, so a denied call returns the name of the
policy that denied it. The sample uses that name to report which lock stopped a call. You may
want a less detailed level in production.

## IAM

**Gateway role** (`zeos-warehouse-gateway-role`):

- `bedrock-agentcore:AuthorizeAction`, `PartiallyAuthorizeActions` and `GetPolicyEngine` on
  this Gateway and its policy engine, so the Gateway can evaluate the policies.
- `bedrock:InvokeGuardrailChecks`, for the `when guardrails` condition. Policy in AgentCore
  calls Amazon Bedrock Guardrails with credentials derived from this role.
- `lambda:InvokeFunction` on the simulated robot.
- `bedrock-agentcore:GetWorkloadAccessToken` on the default workload identity directory.
  Without it, even calls the policies allow fail.

**Runtime role** (`zeos-warehouse-mission-role`):

- Pull from its ECR repository, and write logs, traces and metrics.
- `bedrock:InvokeModel` on Anthropic models and inference profiles, for Claude as the planner.
- `bedrock-agentcore:InvokeGateway` on this Gateway only.

**Your own identity** needs permission to create the resources above, and
`bedrock-agentcore:InvokeGateway` to run missions against the Gateway from your machine.

## Policy in AgentCore

Policy in AgentCore denies every tool call by default, so `permit_robot_tools.cedar` allows
IAM-authenticated callers, and three `forbid` policies narrow it. A `forbid` always wins over a
`permit`. The Cedar action id is the Gateway tool name, `<target>___<tool>`, so
`door___open` is the `open` tool of the `door` target.

Two details to know:

- **Denied tools are hidden.** `tools/list` doesn't return `door___open`, because no caller
  can ever call it. A planner that discovered tools from the Gateway would never see it.
- **Keep a guardrail expression on one line.** With
  `BedrockGuardrails::PromptAttack(...)` on one line and `.maxConfidenceScore().greaterThan(...)`
  on the next, the policy was accepted, but at evaluation time the aggregation was read as a
  record instead of a decimal. Every work order was denied, including the harmless one. The
  test suite checks for this.

Validation runs with `IGNORE_ALL_FINDINGS`, because it cannot see inside a guardrail condition
and reports the guardrail `forbid` as overly restrictive.

## Observability

The Runtime image runs under `opentelemetry-instrument` from the AWS Distro for OpenTelemetry,
with `AGENT_OBSERVABILITY_ENABLED=true`. Spans go to CloudWatch, where they appear under
**GenAI Observability** and in the `aws/spans` log group. That needs
[CloudWatch Transaction Search](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Enable-TransactionSearch.html)
turned on once per account.

To find one mission's spans with CloudWatch Logs Insights on `aws/spans`:

```text
fields startTimeUnixNano, name, `attributes.zeos.line`
| filter `attributes.session.id` = "<session id printed by invoke.py>"
| sort startTimeUnixNano asc
| limit 1000
```

Spans can take a few minutes to arrive.

## Cost

Everything is pay-per-use, and nothing runs between missions:

- **AgentCore Runtime** bills for the CPU and memory a session uses while it runs. A scripted
  mission took about 2 seconds in testing, and a Claude mission about 30 seconds.
- **AgentCore Gateway** bills per tool call, and **Policy in AgentCore** per authorization.
  A mission makes 8 or 9 calls, two of them for work-order intake.
- **Amazon Bedrock Guardrails** bills the prompt-attack check per text unit. Each work order is
  one text unit.
- **Amazon Bedrock** bills Claude per token. A Claude mission was 12 to 15 model calls in testing, each
  carrying the transcript so far.
- **Lambda, ECR and CloudWatch** are small: a 128 MB function that runs for milliseconds, one
  image of about 130 MB per deploy (teardown deletes them all), and the logs and spans.

See [Amazon Bedrock AgentCore pricing](https://aws.amazon.com/bedrock/agentcore/pricing/) and
[Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/).

## Teardown

`python scripts/teardown.py` lists what it would delete, and `--yes` deletes it. It finds
resources by the names above, so it also works without `.deploy/outputs.json`, and deletes in
dependency order: the Runtime, the ECR repository and its images, the Runtime role; the Gateway
targets, the Gateway, the policies, the policy engine, the Gateway role; the Lambda function
and its role; and the Lambda and Runtime log groups. The shared `aws/spans` log group is left in
place.
