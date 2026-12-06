"""C3 risk gate + kill switch. OWNER: risk agent. Plain code, no LLM.

Contract:
  desk.risk.gate.check(intent: OrderIntent, ctx: GateContext) -> GateResult      # pure function
  desk.risk.gate.build_context(network, symbol) -> GateContext                    # reads positions/marks/pnl
  desk.risk.kill.engage(network, actor, flatten=False) / rearm(network, actor) / is_engaged(network)
  desk.risk.control.unlock_mainnet(actor) / set_mode(network, mode, actor) / set_network(network, actor)
  CLI: python -m desk.cli.kill [--flatten] | --rearm
"""
