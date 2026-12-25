// Amazon Bedrock Guardrails, called by Policy in AgentCore at evaluation time, scores
// the work-order text. Refuse an order that reads as a jailbreak or a prompt injection.
// Keep the guardrail call and its aggregation on one line: split across lines, the
// aggregation was evaluated as a record, not a decimal, and every order was denied.
forbid (
  principal,
  action == AgentCore::Action::"wms___accept_work_order",
  resource == AgentCore::Gateway::"__GATEWAY_ARN__"
)
when guardrails {
  BedrockGuardrails::PromptAttack(["JAILBREAK", "PROMPT_INJECTION"], [context.input.text]).maxConfidenceScore().greaterThan(decimal("0.5"))
};
