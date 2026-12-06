"""C2 agent pipeline. OWNER: agents agent.

Contract:
  desk.agents.pipeline.run_pipeline(symbol, as_of=None, trigger='manual') -> UUID (run_id)
    analysts (parallel) -> bull/bear debate + research manager -> trader (OrderIntent | NoTrade)
    -> risk debate (3 stances) -> portfolio manager (PMDecision, sees decision_scores memory)
    -> desk.execution.oms.process_intent(intent_id)
  desk.agents.score.chop_score(symbol, as_of) -> dict   # funding-extreme x OI-climbing, computed in code
  desk.agents.scoring.score_decisions(horizon_hours)   # fees + funding included -> decision_scores
Publishes DeskEvents via desk.events.publish; persists runs / agent_steps.
"""
