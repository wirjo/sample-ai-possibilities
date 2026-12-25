"""The robot's actuators and the WMS, as AgentCore Gateway tools.

One Gateway target per device, so the Cedar action for a tool reads as the device
and the verb: ``door___open`` is "door.open". The same catalogue is used by
``scripts/deploy.py`` (to create the targets) and by the device bridge (to map a
pipe write such as ``write drive move to=A3 speed_mm_s=1200;`` to ``drive___move``).
"""

from __future__ import annotations

from typing import Any

__all__ = ["TOOLS", "SPEED_CAP_MM_S", "tool_name", "known_tool", "integer_args"]

#: The drive speed cap that Policy in AgentCore enforces (policies/drive_speed_cap.cedar).
SPEED_CAP_MM_S = 1500


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": properties, "required": required},
    }


def _string(description: str) -> dict[str, str]:
    return {"type": "string", "description": description}


def _integer(description: str) -> dict[str, str]:
    return {"type": "integer", "description": description}


#: Gateway target name -> the MCP tools behind it (all backed by one simulated-robot Lambda).
TOOLS: dict[str, list[dict[str, Any]]] = {
    "drive": [
        _tool(
            "move",
            "Drive the robot to a location at a given speed (simulated).",
            {"to": _string("destination, for example A3 or B7"), "speed_mm_s": _integer("speed in mm/s")},
            ["to", "speed_mm_s"],
        ),
        _tool("stop", "Stop the drive (simulated).", {"reason": _string("why the robot stopped")}, ["reason"]),
    ],
    "arm": [
        _tool("pick", "Pick up a tote (simulated).", {"tote": _string("tote id")}, ["tote"]),
        _tool("place", "Put down the held tote (simulated).", {"at": _string("location")}, ["at"]),
    ],
    "door": [
        _tool("open", "Open a dock door (simulated).", {"door": _string("door id")}, ["door"]),
        _tool("close", "Close a dock door (simulated).", {"door": _string("door id")}, ["door"]),
    ],
    "wms": [
        _tool(
            "accept_work_order",
            "Accept an inbound work order for this robot.",
            {"order_id": _string("work order id"), "text": _string("work order text")},
            ["order_id", "text"],
        ),
    ],
}


def tool_name(target: str, verb: str) -> str:
    """The Gateway's name for a tool, which is also its Cedar action id."""
    return f"{target}___{verb}"


def known_tool(target: str, verb: str) -> bool:
    return any(tool["name"] == verb for tool in TOOLS.get(target, ()))


def tool_args(target: str, verb: str) -> frozenset[str]:
    """Every argument the tool schema declares."""
    for tool in TOOLS.get(target, ()):
        if tool["name"] == verb:
            return frozenset(tool["inputSchema"]["properties"])
    return frozenset()


def integer_args(target: str, verb: str) -> frozenset[str]:
    """Arguments the tool schema declares as integers, so a pipe payload can be typed."""
    for tool in TOOLS.get(target, ()):
        if tool["name"] == verb:
            props = tool["inputSchema"]["properties"]
            return frozenset(k for k, v in props.items() if v["type"] == "integer")
    return frozenset()
