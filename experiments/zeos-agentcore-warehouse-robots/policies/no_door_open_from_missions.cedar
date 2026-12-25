// Every caller of this Gateway is a mission, and no mission may open a dock door.
// This holds even when a kernel descriptor wrongly grants a planner the door pipe.
forbid (
  principal,
  action == AgentCore::Action::"door___open",
  resource == AgentCore::Gateway::"__GATEWAY_ARN__"
);
