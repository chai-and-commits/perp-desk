#!/usr/bin/env bash
# One-command setup for perp-desk.
#
#   ./setup.sh            interactive: asks a few questions, then builds, starts and loads data
#   ./setup.sh --yes      no questions: paper venue, free model, OPENROUTER_API_KEY from your shell if set
#   ./setup.sh --days 7   load 7 days of history instead of 30
#
# What it does:
#   1. checks Docker is installed and running
#   2. writes .env (random admin password and session secret, your LLM key, the network you pick)
#   3. docker compose up -d --build   (Postgres, API, worker, web)
#   4. waits for the API, then loads candles + funding for BTC/ETH/SOL from Hyperliquid (public, no keys)
#   5. on testnet: runs a read-only venue check with your keys
#   6. prints the URL and the login
#
# Safe to run again: it keeps an existing .env unless you ask for a new one, and the backfill is idempotent.
set -euo pipefail
cd "$(dirname "$0")"

API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-3000}"
DAYS=30
ASSUME_YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    -y|--yes) ASSUME_YES=1 ;;
    --days) DAYS="${2:?--days needs a number}"; shift ;;
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1 (try --help)"; exit 2 ;;
  esac
  shift
done

if [ -t 1 ]; then B=$'\033[1m'; G=$'\033[32m'; Y=$'\033[33m'; R=$'\033[31m'; N=$'\033[0m'; else B=; G=; Y=; R=; N=; fi
step() { printf '\n%s==> %s%s\n' "$B" "$1" "$N"; }
ok()   { printf '  %sok%s    %s\n' "$G" "$N" "$1"; }
warn() { printf '  %swarn%s  %s\n' "$Y" "$N" "$1"; }
die()  { printf '  %sFAIL%s  %s\n' "$R" "$N" "$1"; exit 1; }

noninteractive() { [ "$ASSUME_YES" = 1 ] || { [ ! -t 0 ] && [ "${SETUP_FORCE_PROMPTS:-0}" != 1 ]; }; }
# ask "Question" default -> echoes the answer (default on Enter, or always with --yes)
ask() {
  local q="$1" def="${2:-}" a
  if noninteractive; then echo "$def"; return; fi
  if [ -n "$def" ]; then read -r -p "  $q [$def]: " a; else read -r -p "  $q: " a; fi
  echo "${a:-$def}"
}
# ask_secret "Question" -> echoes the answer, input hidden
ask_secret() {
  local q="$1" a
  if noninteractive; then echo ""; return; fi
  read -r -s -p "  $q: " a; echo >&2
  echo "$a"
}
yes_no() { case "$(ask "$1 (y/n)" "$2")" in y|Y|yes|YES) return 0 ;; *) return 1 ;; esac; }

# set_env KEY VALUE: replace KEY=... in .env, or append it. Values are written as-is (no shell quoting).
set_env() {
  local tmp; tmp="$(mktemp)"
  K="$1" V="$2" awk 'BEGIN{k=ENVIRON["K"]; v=ENVIRON["V"]; done=0}
    index($0, k"=")==1 {print k"="v; done=1; next} {print}
    END{if(!done) print k"="v}' .env > "$tmp"
  cat "$tmp" > .env; rm -f "$tmp"
}
get_env() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- || true; }
rand() { ( set +o pipefail; LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom 2>/dev/null | head -c "$1" ); }

# ---------------------------------------------------------------- 1. Requirements
# The only requirement is Docker (with Compose v2). Python, Node and Postgres all run inside containers.
step "Checking requirements"
OS="$(uname -s)"
IS_WSL=0; grep -qi microsoft /proc/version 2>/dev/null && IS_WSL=1

install_help() {
  case "$OS" in
    Darwin) echo "  Install Docker Desktop for Mac: https://docs.docker.com/desktop/setup/install/mac-install/"
            echo "  (or with Homebrew: brew install --cask docker), open it once, then run ./setup.sh again." ;;
    Linux)  if [ "$IS_WSL" = 1 ]; then
              echo "  On Windows: install Docker Desktop (https://docs.docker.com/desktop/setup/install/windows-install/),"
              echo "  turn on Settings > Resources > WSL integration for this distro, then run ./setup.sh again here."
            else
              echo "  Install Docker Engine + Compose: https://docs.docker.com/engine/install/"
              echo "  (quick way: curl -fsSL https://get.docker.com | sh), then run ./setup.sh again."
            fi ;;
    *)      echo "  Install Docker Desktop: https://docs.docker.com/get-docker/" ;;
  esac
}

wait_for_docker() {
  printf '  waiting for Docker to start'
  for _ in $(seq 1 60); do docker info >/dev/null 2>&1 && { echo; return 0; }; printf '.'; sleep 3; done
  echo; return 1
}

if ! command -v docker >/dev/null 2>&1; then
  warn "Docker is not installed. It is the only thing perp-desk needs on your machine."
  if [ "$OS" = Darwin ] && command -v brew >/dev/null 2>&1 && yes_no "Install Docker Desktop now with Homebrew?" n; then
    brew install --cask docker && open -a Docker && wait_for_docker || { install_help; exit 1; }
  elif [ "$OS" = Linux ] && [ "$IS_WSL" = 0 ] && yes_no "Install Docker now with the official script (get.docker.com, needs sudo)?" n; then
    curl -fsSL https://get.docker.com | sh && sudo systemctl start docker 2>/dev/null || true
    if ! docker info >/dev/null 2>&1; then
      warn "Docker is installed. Add yourself to the docker group, log out and in, then run ./setup.sh again:"
      echo "    sudo usermod -aG docker \$USER"; exit 1
    fi
  else
    install_help; exit 1
  fi
fi

if ! docker info >/dev/null 2>&1; then
  if [ "$OS" = Darwin ]; then
    warn "Docker is installed but not running: starting Docker Desktop"
    open -a Docker 2>/dev/null || true
    wait_for_docker || die "Docker did not start. Open Docker Desktop yourself, wait for it to say running, then run ./setup.sh again."
  elif [ "$OS" = Linux ] && [ "$IS_WSL" = 0 ]; then
    die "Docker is not running or you lack permission. Try: sudo systemctl start docker (and sudo usermod -aG docker \$USER)"
  else
    die "Docker is installed but not running. Start Docker Desktop, wait for it to say running, then run ./setup.sh again."
  fi
fi
docker compose version >/dev/null 2>&1 || { warn "Docker Compose v2 (the 'docker compose' command) is missing: update Docker."; install_help; exit 1; }
ok "$(docker compose version | head -1)"
command -v curl >/dev/null 2>&1 || die "curl is needed (macOS has it; on Linux: sudo apt install curl)."
FREE_GB="$(df -Pk . | awk 'NR==2{print int($4/1048576)}')"
[ "${FREE_GB:-99}" -lt 5 ] && warn "only ${FREE_GB} GB free disk: the images need about 3 GB"
ok "requirements met"

# ---------------------------------------------------------------- 2. .env
step "Configuring .env"
NEW_ENV=1
if [ -f .env ]; then
  if yes_no "An .env already exists. Keep it?" y; then NEW_ENV=0; ok "keeping the existing .env"; fi
fi

if [ "$NEW_ENV" = 1 ]; then
  [ -f .env ] && cp .env ".env.backup.$(date +%Y%m%d%H%M%S)" && ok "old .env backed up"
  cp .env.example .env
  ADMIN_PW="$(rand 16)"
  set_env DESK_ADMIN_PASSWORD "$ADMIN_PW"
  set_env DESK_SESSION_SECRET "$(rand 48)"
  ok "admin password and session secret generated"

  echo
  echo "  LLM key (only needed for agent runs and the chat copilot; everything else works without it)."
  echo "  A free OpenRouter key takes a minute: https://openrouter.ai/settings/keys"
  OR_KEY="${OPENROUTER_API_KEY:-}"
  if [ -z "$OR_KEY" ]; then OR_KEY="$(ask_secret "OpenRouter API key (Enter to skip)")"; fi
  if [ -n "$OR_KEY" ]; then set_env OPENROUTER_API_KEY "$OR_KEY"; ok "OpenRouter key saved (free model profile)"
  else warn "no LLM key: data, desk, gate, kill switch and paper trading work; agent runs and chat will not"; fi

  if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
    set_env ANTHROPIC_API_KEY "$ANTHROPIC_API_KEY"; ok "Anthropic key taken from your shell (paid profile available)"
  elif [ "$ASSUME_YES" != 1 ] && yes_no "Also add an Anthropic key for the paid model profile?" n; then
    AK="$(ask_secret "Anthropic API key")"; [ -n "$AK" ] && set_env ANTHROPIC_API_KEY "$AK" && ok "Anthropic key saved"
  fi

  echo
  echo "  Network: paper is a simulated venue on live Hyperliquid prices and needs no exchange account."
  echo "  testnet places real orders on Hyperliquid testnet and needs an API (agent) wallet."
  NET="$(ask "Network: paper or testnet" paper)"
  case "$NET" in
    paper) ;;
    testnet)
      cat <<'TXT'

  Hyperliquid testnet, one-time steps (about 5 minutes):
    1. Open https://app.hyperliquid-testnet.xyz and connect a wallet. Its address is your ACCOUNT address.
    2. Get test USDC from the faucet on that site (Hyperliquid only gives faucet funds to an address
       that has deposited on mainnet before).
    3. Go to More > API, create an API wallet, and authorize it. Copy its PRIVATE KEY.
       This is the agent key: it can trade but cannot withdraw. Never paste your main wallet key here.
TXT
      ADDR="$(ask "Account address (0x...)" "")"
      AKEY="$(ask_secret "API wallet private key (hidden)")"
      if [ -n "$ADDR" ] && [ -n "$AKEY" ]; then
        set_env HL_TESTNET_ACCOUNT_ADDRESS "$ADDR"; set_env HL_TESTNET_AGENT_PRIVATE_KEY "$AKEY"
        ok "testnet keys saved"
      else
        warn "testnet keys missing: staying on paper. Add them to .env later and run ./setup.sh again."
        NET=paper
      fi ;;
    *) warn "'$NET' is not paper or testnet: using paper (mainnet is only unlocked from the Admin screen)"; NET=paper ;;
  esac
  set_env DESK_NETWORK "$NET"
  ok "network: $NET"
fi

NET="$(get_env DESK_NETWORK)"; NET="${NET:-paper}"
ADMIN_USER="$(get_env DESK_ADMIN_USER)"; ADMIN_USER="${ADMIN_USER:-admin}"
ADMIN_PW="$(get_env DESK_ADMIN_PASSWORD)"; ADMIN_PW="${ADMIN_PW:-change-me}"
if [ "$NET" != paper ] && { [ "$ADMIN_PW" = change-me ] || [ "$(get_env DESK_SESSION_SECRET)" = change-me-to-a-long-random-string ]; }; then
  die "the API refuses to start on $NET with the placeholder password/secret. Run ./setup.sh and choose a new .env."
fi

# ---------------------------------------------------------------- 3. Start
step "Building and starting the stack (first build takes a few minutes)"
for p in "$API_PORT" "$WEB_PORT"; do
  OURS="$(docker compose ps --status running 2>/dev/null || true)"
  if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1 && [[ "$OURS" != *":$p->"* ]]; then
    die "port $p is already used by another program. Stop it and run ./setup.sh again."
  fi
done
# Build first (retry once: a fresh buildx builder can fail while it boots), then start.
docker compose build || { warn "build failed, retrying once"; sleep 3; docker compose build; } || die "docker compose build failed (output above)"
docker compose up -d || die "docker compose up failed (output above)"
ok "containers started"

step "Waiting for the API"
for i in $(seq 1 90); do
  H="$(curl -fsS "http://127.0.0.1:$API_PORT/api/health" 2>/dev/null || true)"
  if [[ "$H" == *'"ok":true'* || "$H" == *'"ok": true'* ]]; then ok "API is up on :$API_PORT"; break; fi
  if [ "$i" = 90 ]; then docker compose logs --tail 40 api; die "API did not come up in 3 minutes (logs above)"; fi
  sleep 2
done

# ---------------------------------------------------------------- 4. Data
step "Loading $DAYS days of candles and funding for BTC, ETH, SOL (public Hyperliquid data)"
docker compose exec -T api python -m desk.cli.backfill --days "$DAYS" || die "backfill failed (output above). It is resumable: run ./setup.sh again."
ok "history loaded; the worker keeps it live from here"

# ---------------------------------------------------------------- 5. Venue
if [ "$NET" = testnet ]; then
  step "Checking the Hyperliquid testnet account (read-only)"
  if docker compose exec -T api python -m desk.cli.venue_check --network testnet; then ok "testnet account ready"
  else warn "venue check failed (output above): fix the keys in .env, then: docker compose up -d && ./setup.sh"; fi
fi

# ---------------------------------------------------------------- 6. Web
step "Waiting for the web app"
for i in $(seq 1 60); do
  if curl -fsS -o /dev/null "http://127.0.0.1:$WEB_PORT/" 2>/dev/null; then ok "web is up on :$WEB_PORT"; break; fi
  if [ "$i" = 60 ]; then warn "web did not answer yet; check: docker compose logs web"; fi
  sleep 2
done

cat <<TXT

${G}${B}perp-desk is running.${N}

  Open      http://localhost:$WEB_PORT
  Login     $ADMIN_USER / $ADMIN_PW      (stored in .env)
  Network   $NET          Model profile: $(get_env DESK_MODEL_PROFILE)

  Try it    Runs: "Run analysis" on BTC, ETH or SOL, then approve or reject the ticket in Approvals.
            Chat: "what is my exposure and what has funding cost me?"
            Kill switch: top bar. Admin: switch the model profile or the network.

  Useful    docker compose logs -f api worker      follow the logs
            docker compose exec api python -m desk.cli.run --symbol BTC     agent run from the terminal
            docker compose exec api python -m desk.cli.kill --flatten   kill switch from the terminal
            docker compose exec api python -m desk.cli.kill --rearm     re-arm
            docker compose down                    stop (data is kept; ./setup.sh starts it again)
TXT
