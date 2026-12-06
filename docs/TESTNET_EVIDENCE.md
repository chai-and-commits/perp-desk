# Testnet evidence

- Public testnet account address: _pending_
- Order ids shown in the demo: _pending_

Anyone can check these on the testnet explorer (app.hyperliquid-testnet.xyz → Explorer → paste the address).

## Connecting a wallet (one-time, about 5 minutes)

The desk never uses the main wallet's private key. It signs with an **API (agent) wallet**, which can trade
but cannot withdraw.

1. **Wallet.** Use any EVM wallet in the browser: MetaMask, Rabby, or Binance Web3 Wallet via
   WalletConnect. Open https://app.hyperliquid-testnet.xyz and click **Connect**.
2. **Test funds.** Open **Faucet** in the top menu and claim mock USDC. Hyperliquid only gives faucet funds to
   an address that has deposited on mainnet before. If the claim is refused, use an address that has, or
   ask in the Hyperliquid Discord.
3. **API wallet.** Open **More → API** and enter a name (e.g. `perp-desk`). Click **Generate**, then
   **Authorize API Wallet** and approve the signature in your wallet. Copy the **private key** shown once.
4. **.env** (never commit this file):
   ```
   DESK_NETWORK=testnet
   HL_TESTNET_ACCOUNT_ADDRESS=0x...   # your MAIN wallet's public address (not the API wallet's)
   HL_TESTNET_AGENT_PRIVATE_KEY=0x... # the API wallet's private key from step 3
   ```
5. **Pre-flight**:
   ```bash
   cd backend && python -m desk.cli.venue_check --network testnet              # read-only
   cd backend && python -m desk.cli.venue_check --network testnet --order-test # place + cancel one order
   ```
   Every line should say `ok`. The check refuses a main-wallet key and reports an agent wallet that isn't
   approved yet.
6. Restart the API and worker. The status bar should show **TESTNET**.

## Verified before a wallet was connected
- Market data, size rules and account reads against `api.hyperliquid-testnet.xyz` work.
- Signing works. A request signed with a throwaway, unapproved key reached testnet and came back with
  `User or API Wallet ... does not exist`, which is the venue's own answer for an unknown signer.
- Venue-side validation works: orders under the $10 minimum are rejected before sending.

## Evidence to capture once connected
| Scene | Command or screen | Paste here |
|---|---|---|
| Pre-flight | `venue_check --order-test` output | venue order id + cloid |
| Agent run → approval → fill | Runs → New analysis, then Approvals | intent id, entry order id |
| Stop resting on venue | Desk → Open orders, and testnet explorer | stop order id |
| Kill switch | header **Kill switch**, then `make rearm` | audit log rows |
| Reconcile after restart | stop the API mid-order, restart, `python -m desk.cli.reconcile` | report |
