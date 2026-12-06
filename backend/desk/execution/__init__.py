"""C4 execution. OWNER: execution agent.

Contract:
  desk.execution.venue.Venue           protocol, implemented by PaperVenue / HyperliquidVenue(testnet|mainnet)
  desk.execution.venue.get_venue(net)  factory; paper needs no keys
  desk.execution.oms.process_intent(intent_id) -> gate -> pending_approval | submit (auto mode)
  desk.execution.oms.approve_intent(intent_id, actor, notional_override=None)
  desk.execution.oms.reject_intent(intent_id, actor, reason)
  desk.execution.oms.reduce_position(network, symbol, fraction, actor)  # goes through the gate
  desk.execution.reconcile.reconcile(network) -> list[difference]
"""
