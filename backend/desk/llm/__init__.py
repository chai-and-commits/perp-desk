"""LLM provider interface. OWNER: agents agent.

Contract:
  desk.llm.client.for_role(role) -> LLM        # resolves config/models.yaml active profile
  LLM.complete(messages, tools=None) -> LLMResult(text, tool_calls, tokens_in, tokens_out, cost_usd)
  LLM.structured(messages, schema: type[BaseModel]) -> BaseModel   # validate, repair, retry
  desk.llm.budget.Budget                        # per-run budget; raises BudgetExceeded
"""
