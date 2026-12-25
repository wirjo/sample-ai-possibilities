// The drive moves at 1 to 1500 mm/s, whatever the planner asks for. A move with no
// speed is refused too. A speed that is not a number cannot be compared, and Policy
// in AgentCore denies a call whose policies cannot be evaluated.
forbid (
  principal,
  action == AgentCore::Action::"drive___move",
  resource == AgentCore::Gateway::"__GATEWAY_ARN__"
)
when {
  !(context.input has speed_mm_s) ||
  context.input.speed_mm_s > 1500 ||
  context.input.speed_mm_s < 1
};
