// Policy in AgentCore denies every tool call by default. Allow IAM-authenticated
// callers to use this Gateway; the forbid policies beside this one narrow it.
permit (
  principal is AgentCore::IamEntity,
  action,
  resource is AgentCore::Gateway
);
