"""A simulated warehouse robot, behind AgentCore Gateway.

AgentCore Gateway invokes this function for every tool call that Policy in AgentCore
allowed. The tool's full name ("drive___move", "door___open", ...) arrives in the client
context; the arguments are the event. Nothing here moves hardware: it echoes the
command back as done, which is all the sample needs to show the governed path.
"""

import json


def handler(event, context):
    custom = getattr(getattr(context, "client_context", None), "custom", None) or {}
    name = custom.get("bedrockAgentCoreToolName", "")
    device, _, action = name.partition("___")
    args = event if isinstance(event, dict) else {}
    print(json.dumps({"tool": name, "args": args}))
    if device == "wms" and action == "accept_work_order":
        return {"device": "wms", "action": action, "order_id": args.get("order_id"), "status": "accepted"}
    return {"device": device, "action": action, "args": args, "status": "done", "simulated": True}
