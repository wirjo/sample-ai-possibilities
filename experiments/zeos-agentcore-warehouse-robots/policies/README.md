# Policy in AgentCore: the Cedar policies on the robot Gateway

`scripts/deploy.py` creates one policy per `.cedar` file in this folder, in a policy
engine attached to the Gateway in `ENFORCE` mode. `__GATEWAY_ARN__` is replaced with the
deployed Gateway's ARN, because a policy that names a specific action must also name a
specific Gateway.

| File | Effect |
|---|---|
| `permit_robot_tools.cedar` | Lets IAM-authenticated callers (the mission runtime's role, or you when running locally) call the robot tools. Policy in AgentCore denies by default, so without this nothing runs |
| `no_door_open_from_missions.cedar` | Forbids `door___open` for every caller of this Gateway. Every caller here is a mission, so no mission can open a dock door, whatever its kernel descriptor says |
| `drive_speed_cap.cedar` | Forbids `drive___move` with no speed, or a speed outside 1 to 1500 mm/s |
| `work_order_prompt_attack.cedar` | Runs the Amazon Bedrock Guardrails prompt-attack check on inbound work-order text, and forbids accepting an order that scores above 0.5 for jailbreak or prompt injection |

A `forbid` always overrides a `permit`, so the three forbids hold even though the permit
is broad.
