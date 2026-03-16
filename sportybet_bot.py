"""
╔══════════════════════════════════════════════════════════╗
║         SportyBet Auto-Betting Bot — Android/Termux      ║
║  Scrapes odds → filters → places bets on SportyBet       ║
╚══════════════════════════════════════════════════════════╝

LEGAL NOTICE:
  Use this script responsibly. Gambling carries financial risk.
  Ensure betting is legal in your country/region.
  You are solely responsible for any bets placed.

REQUIREMENTS (install in Termux):
  pkg install python
  pip install requests beautifulsoup4 schedule colorama lxml

USAGE:
  Manual  : python sportybet_bot.py --run-now
  Schedule: python sportybet_bot.py --schedule
  Dry-run : python sportybet_bot.py --run-now --dry-run
"""

import requests
import schedule
import time
import json
import argparse
import logging
import sys
import os
from datetime import datetime
from bs4 import BeautifulSoup
from colorama import Fore, Style, init

# ──────────────────────────────────────────────────────────
# INITIALISE
# ──────────────────────────────────────────────────────────
init(autoreset=True)
os.makedirs("logs", exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(f"logs/bot_{datetime.now().strftime('%Y%m%d')}.log"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

# ══════════════════════════════════════════════════════════
#  ⚙️  CONFIGURATION — Edit everything in this section
# ══════════════════════════════════════════════════════════
CONFIG = {
    # ── SportyBet credentials ──────────────────────────────
    "sportybet_phone": "YOUR_PHONE_NUMBER",   # e.g. "0712345678"
    "sportybet_password": "YOUR_PASSWORD",

    # ── Betting rules ──────────────────────────────────────
    "stake_per_bet": 50,            # Amount in local currency per bet slip
    "max_daily_bets": 5,            # Max bets to place per run
    "min_odds": 1.5,                # Only pick selections with odds >= this
    "max_odds": 3.0,                # Only pick selections with odds <= this
    "max_slip_selections": 3,       # Max legs per betslip (1 = single bets)

    # ── Odds source ────────────────────────────────────────
    # Options: "oddschecker" | "flashscore" | "custom"
    # For "custom" fill in custom_odds_url below.
    "odds_source": "oddschecker",
    "custom_odds_url": "https://example.com/your-odds-page",

    # ── Schedule (24-hr format) ────────────────────────────
    # Times the bot will auto-run when started with --schedule
    "schedule_times": ["09:00", "14:00", "19:00"],

    # ── SportyBet API base (do NOT change unless the site changes)
    "sportybet_base": "https://www.sportybet.com",
    "sportybet_api":  "https://www.sportybet.com/api/ng",   # Change country code if needed (gh, ke, tz…)
}
# ══════════════════════════════════════════════════════════


# ──────────────────────────────────────────────────────────
# SECTION 1 — ODDS SCRAPER
# ──────────────────────────────────────────────────────────
class OddsScraper:
    """Fetches and parses odds from the configured source."""

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Mobile Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }

    def get_odds(self) -> list[dict]:
        """
        Returns a list of opportunity dicts:
          { "match": str, "market": str, "selection": str,
            "odds": float, "event_id": str|None }
        """
        source = CONFIG["odds_source"]
        log.info(f"📡 Fetching odds from source: {source}")

        if source == "oddschecker":
            return self._scrape_oddschecker()
        elif source == "flashscore":
            return self._scrape_flashscore()
        elif source == "custom":
            return self._scrape_custom(CONFIG["custom_odds_url"])
        else:
            log.error(f"Unknown odds_source: {source}")
            return []

    # ── OddsChecker ────────────────────────────────────────
    def _scrape_oddschecker(self) -> list[dict]:
        url = "https://www.oddschecker.com/football/english-premier-league"
        try:
            r = requests.get(url, headers=self.HEADERS, timeout=15)
            r.raise_for_status()
        except Exception as e:
            log.error(f"OddsChecker fetch failed: {e}")
            return []

        soup = BeautifulSoup(r.text, "lxml")
        opportunities = []

        for row in soup.select("tr.match-on"):
            try:
                teams = row.select("td.match-name span.team-name")
                if len(teams) < 2:
                    continue
                match_name = f"{teams[0].text.strip()} vs {teams[1].text.strip()}"

                # Grab the best available odds for 1X2 market
                cells = row.select("td.bc a.o")
                parsed_odds = []
                for cell in cells:
                    try:
                        parsed_odds.append(float(cell["data-o"]))
                    except (KeyError, ValueError):
                        pass

                if not parsed_odds:
                    continue

                best = max(parsed_odds)
                if CONFIG["min_odds"] <= best <= CONFIG["max_odds"]:
                    opportunities.append({
                        "match": match_name,
                        "market": "1X2",
                        "selection": "Best Available",
                        "odds": best,
                        "event_id": None,
                    })
            except Exception:
                continue

        log.info(f"✅ OddsChecker: found {len(opportunities)} qualifying odds")
        return opportunities

    # ── FlashScore ─────────────────────────────────────────
    def _scrape_flashscore(self) -> list[dict]:
        """
        FlashScore uses heavy JS; we use their internal JSON feed.
        This hits the mobile API endpoint for upcoming football matches.
        """
        url = "https://d.flashscore.com/x/feed/f_1_6_2_en_1"  # Top football leagues
        try:
            r = requests.get(url, headers=self.HEADERS, timeout=15)
            r.raise_for_status()
        except Exception as e:
            log.error(f"FlashScore fetch failed: {e}")
            return []

        opportunities = []
        # FlashScore returns delimited text; parse match lines
        for line in r.text.split("¬"):
            if "÷" not in line:
                continue
            parts = dict(
                seg.split("÷") for seg in line.split("¬") if "÷" in seg
            )
            home = parts.get("CG", "")
            away = parts.get("CL", "")
            if home and away:
                # FlashScore doesn't return odds directly — use as match list
                # then cross-reference with SportyBet search
                opportunities.append({
                    "match": f"{home} vs {away}",
                    "market": "Match Winner",
                    "selection": "TBD",
                    "odds": None,           # Will be resolved via SportyBet search
                    "event_id": parts.get("AA"),
                })

        log.info(f"✅ FlashScore: found {len(opportunities)} matches")
        return opportunities

    # ── Custom URL ─────────────────────────────────────────
    def _scrape_custom(self, url: str) -> list[dict]:
        """
        Generic scraper for a custom URL.
        Looks for tables or list items containing match + odds data.
        Extend the parsing logic below to match your specific site.
        """
        try:
            r = requests.get(url, headers=self.HEADERS, timeout=15)
            r.raise_for_status()
        except Exception as e:
            log.error(f"Custom URL fetch failed: {e}")
            return []

        soup = BeautifulSoup(r.text, "lxml")
        opportunities = []

        # ── EDIT HERE to match your site's HTML structure ──
        # Example: rows in a table with class "odds-table"
        for row in soup.select("table.odds-table tr"):
            cells = row.find_all("td")
            if len(cells) < 3:
                continue
            try:
                match_name = cells[0].text.strip()
                selection   = cells[1].text.strip()
                odds_val    = float(cells[2].text.strip())
                if CONFIG["min_odds"] <= odds_val <= CONFIG["max_odds"]:
                    opportunities.append({
                        "match": match_name,
                        "market": "Custom",
                        "selection": selection,
                        "odds": odds_val,
                        "event_id": None,
                    })
            except (ValueError, IndexError):
                continue

        log.info(f"✅ Custom scraper: found {len(opportunities)} qualifying odds")
        return opportunities


# ──────────────────────────────────────────────────────────
# SECTION 2 — SPORTYBET CLIENT
# ──────────────────────────────────────────────────────────
class SportyBetClient:
    """Handles authentication and bet placement on SportyBet."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Mobile Safari/537.36"
            ),
            "Origin":  CONFIG["sportybet_base"],
            "Referer": CONFIG["sportybet_base"] + "/",
            "Content-Type": "application/json",
        })
        self.token = None
        self.balance = None
        self._daily_bet_count = 0

    # ── Login ──────────────────────────────────────────────
    def login(self) -> bool:
        url = f"{CONFIG['sportybet_api']}/user/login"
        payload = {
            "phone":    CONFIG["sportybet_phone"],
            "password": CONFIG["sportybet_password"],
        }
        try:
            r = self.session.post(url, json=payload, timeout=15)
            data = r.json()
            if data.get("bizCode") == 0:
                self.token   = data["data"]["token"]
                self.balance = data["data"].get("balance", "N/A")
                self.session.headers["Authorization"] = f"Bearer {self.token}"
                log.info(f"{Fore.GREEN}✅ Logged in | Balance: {self.balance}")
                return True
            else:
                log.error(f"Login failed: {data.get('msg', 'Unknown error')}")
                return False
        except Exception as e:
            log.error(f"Login exception: {e}")
            return False

    # ── Search for match on SportyBet ──────────────────────
    def search_event(self, match_name: str) -> dict | None:
        """Search SportyBet for a given match name; returns event data or None."""
        url = f"{CONFIG['sportybet_api']}/sport/query/search"
        params = {"keyword": match_name, "size": 5}
        try:
            r = self.session.get(url, params=params, timeout=10)
            data = r.json()
            events = data.get("data", {}).get("sportEvents", [])
            if events:
                return events[0]   # Return top result
        except Exception as e:
            log.warning(f"Search failed for '{match_name}': {e}")
        return None

    # ── Build bet slip ─────────────────────────────────────
    def build_betslip(self, opportunities: list[dict]) -> list[dict]:
        """
        Takes opportunity list, searches each on SportyBet,
        and returns a ready-to-place betslip list.
        """
        slip = []
        for opp in opportunities[:CONFIG["max_slip_selections"]]:
            event = self.search_event(opp["match"])
            if not event:
                log.warning(f"⚠️  Could not find on SportyBet: {opp['match']}")
                continue

            # Pick the matching market/outcome from the event
            market_data = self._find_market(event, opp)
            if not market_data:
                log.warning(f"⚠️  No matching market for: {opp['match']}")
                continue

            slip.append(market_data)
            log.info(
                f"{Fore.CYAN}➕ Added to slip: {opp['match']} "
                f"| {market_data['marketName']} @ {market_data['odds']}"
            )

        return slip

    def _find_market(self, event: dict, opp: dict) -> dict | None:
        """Find the best-matching outcome in a SportyBet event."""
        try:
            for market in event.get("markets", []):
                for outcome in market.get("outcomes", []):
                    odds = float(outcome.get("odds", 0))
                    if CONFIG["min_odds"] <= odds <= CONFIG["max_odds"]:
                        return {
                            "eventId":    event["eventId"],
                            "marketId":   market["marketId"],
                            "outcomeId":  outcome["outcomeId"],
                            "marketName": market.get("marketName", "1X2"),
                            "outcomeName": outcome.get("outcomeName", ""),
                            "odds":        odds,
                        }
        except (KeyError, TypeError, ValueError):
            pass
        return None

    # ── Place bet ──────────────────────────────────────────
    def place_bet(self, slip: list[dict], stake: float, dry_run: bool = False) -> bool:
        if not slip:
            log.warning("Empty slip — nothing to bet.")
            return False

        if self._daily_bet_count >= CONFIG["max_daily_bets"]:
            log.warning(f"🛑 Daily bet limit ({CONFIG['max_daily_bets']}) reached.")
            return False

        # Format slip for SportyBet API
        selections = [
            {
                "eventId":   s["eventId"],
                "marketId":  s["marketId"],
                "outcomeId": s["outcomeId"],
                "odds":      str(s["odds"]),
            }
            for s in slip
        ]
        payload = {
            "stake":       str(stake),
            "selections":  selections,
            "currency":    "NGN",           # Change: KES / GHS / TZS / ZMW etc.
            "betType":     "SINGLE" if len(selections) == 1 else "ACCUMULATOR",
        }

        if dry_run:
            log.info(
                f"{Fore.YELLOW}🔍 DRY RUN — Would place bet:\n"
                f"{json.dumps(payload, indent=2)}"
            )
            return True

        url = f"{CONFIG['sportybet_api']}/bet/place"
        try:
            r = self.session.post(url, json=payload, timeout=15)
            data = r.json()
            if data.get("bizCode") == 0:
                bet_id = data.get("data", {}).get("betId", "N/A")
                log.info(
                    f"{Fore.GREEN}🎉 BET PLACED! ID: {bet_id} | "
                    f"Stake: {stake} | Selections: {len(selections)}"
                )
                self._daily_bet_count += 1
                return True
            else:
                log.error(f"Bet failed: {data.get('msg', 'Unknown')}")
                return False
        except Exception as e:
            log.error(f"Place bet exception: {e}")
            return False


# ──────────────────────────────────────────────────────────
# SECTION 3 — BOT ORCHESTRATOR
# ──────────────────────────────────────────────────────────
class BettingBot:
    def __init__(self, dry_run: bool = False):
        self.dry_run  = dry_run
        self.scraper  = OddsScraper()
        self.client   = SportyBetClient()

    def run(self):
        print(f"\n{Fore.MAGENTA}{'═'*55}")
        print(f"  🤖  SportyBet Bot | {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        if self.dry_run:
            print(f"  ⚠️   DRY RUN — no real bets will be placed")
        print(f"{Fore.MAGENTA}{'═'*55}\n")

        # Step 1: Scrape odds
        opportunities = self.scraper.get_odds()
        if not opportunities:
            log.warning("No qualifying opportunities found. Exiting run.")
            return

        log.info(f"📊 {len(opportunities)} opportunities before filtering")

        # Step 2: Filter by odds range
        filtered = [
            o for o in opportunities
            if o.get("odds") and CONFIG["min_odds"] <= o["odds"] <= CONFIG["max_odds"]
        ]
        # Sort by highest odds first
        filtered.sort(key=lambda x: x["odds"], reverse=True)
        log.info(f"🔎 {len(filtered)} opportunities after odds filter")

        if not filtered:
            log.warning("No opportunities survived filtering.")
            return

        # Step 3: Login to SportyBet
        if not self.dry_run:
            if not self.client.login():
                log.error("Cannot proceed without login.")
                return
        else:
            log.info("(Dry-run: skipping login)")

        # Step 4: Build slip and place bets (one slip per group of selections)
        chunk_size = CONFIG["max_slip_selections"]
        batches = [filtered[i:i+chunk_size] for i in range(0, len(filtered), chunk_size)]

        for i, batch in enumerate(batches):
            if self.client._daily_bet_count >= CONFIG["max_daily_bets"]:
                break
            log.info(f"\n--- Slip {i+1}/{len(batches)} ---")
            slip = self.client.build_betslip(batch)
            if slip:
                self.client.place_bet(slip, CONFIG["stake_per_bet"], dry_run=self.dry_run)
            time.sleep(2)   # Polite delay between slips

        print(f"\n{Fore.GREEN}✔ Run complete | Bets placed this run: {self.client._daily_bet_count}")
        print(f"{Fore.MAGENTA}{'═'*55}\n")


# ──────────────────────────────────────────────────────────
# SECTION 4 — ENTRY POINT
# ──────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="SportyBet Auto-Betting Bot",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument(
        "--run-now", action="store_true",
        help="Run the bot once immediately and exit.",
    )
    parser.add_argument(
        "--schedule", action="store_true",
        help=(
            "Run the bot on the schedule defined in CONFIG['schedule_times'].\n"
            "Keeps the process alive. Use with Termux:Boot or nohup."
        ),
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Simulate everything — no real bets are placed.",
    )
    args = parser.parse_args()

    bot = BettingBot(dry_run=args.dry_run)

    if args.run_now:
        # ── Manual / one-shot run ───────────────────────────
        bot.run()

    elif args.schedule:
        # ── Scheduled run ──────────────────────────────────
        print(f"{Fore.CYAN}📅 Scheduler started.")
        for t in CONFIG["schedule_times"]:
            schedule.every().day.at(t).do(bot.run)
            print(f"   • Scheduled at {t}")
        print()

        # Also allow an immediate first run when scheduler starts
        bot.run()

        while True:
            schedule.run_pending()
            time.sleep(30)   # Check every 30 seconds

    else:
        parser.print_help()
        print(
            f"\n{Fore.YELLOW}Tip: Use --run-now for a one-time run "
            "or --schedule to keep running on a timetable.\n"
        )


if __name__ == "__main__":
    main()
