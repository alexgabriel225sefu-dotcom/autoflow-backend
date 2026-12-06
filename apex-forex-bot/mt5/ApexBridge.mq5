//+------------------------------------------------------------------+
//| ApexBridge.mq5 — connects MetaTrader 5 to Apex4Traders           |
//|                                                                  |
//| The platform does all the analysis. This EA only feeds it       |
//| market data, your closed-trade history and the current position —|
//| and executes the commands it sends back — so every trade         |
//| appears right here in your MetaTrader, with SL/TP visible on     |
//| the chart.                                                        |
//|                                                                  |
//| SETUP                                                            |
//| 1. Copy this file to MetaTrader: File → Open Data Folder →      |
//|    MQL5/Experts, then restart MT5 (or refresh the Navigator).   |
//| 2. Tools → Options → Expert Advisors →                          |
//|    ✓ "Allow WebRequest for listed URL" → add your bot URL       |
//|      (e.g. https://apex4traders-api.onrender.com)               |
//| 3. Drag the EA onto the chart of the pair you want to trade.    |
//| 4. Set BotURL + Secret (the bridge secret Apex4Traders gave you).|
//| 5. Enable Algo Trading (toolbar button). Done.                  |
//|                                                                  |
//| VERSION 2 (2026-12): adds position ticket/SL/TP and recent       |
//| closed-trade history to the sync, for parity with the cTrader   |
//| integration (Positions, Closed trades, Performance). The wire    |
//| format is additive — a v1 server still parses a v2 POSITION=     |
//| line's first three fields, and ignores DEAL= lines it does not   |
//| expect — but the reverse is not promised, so update the bridge   |
//| server alongside this file, not after it.                        |
//|                                                                  |
//| VERSION 2.10 (2026-12): adds MODE= (your account's real demo/   |
//| live status), SPEC= (this symbol's real contract size and       |
//| volume limits) and TIMEFRAME= (minutes per candle this chart    |
//| actually samples). The platform refuses to make MT5 your active |
//| trading broker, and refuses to size an order, until it has seen |
//| these at least once — a 2.00 install still reports market data  |
//| and your position, but automation stays off until you update.    |
//| Also closes a duplicate-order gap: a command is now executed at |
//| most once even if its ack never reached the server and the same |
//| command comes back on a later sync.                              |
//|                                                                  |
//| VERSION 2.11 (2026-12): closed-trade history fixes. A netting     |
//| reversal (DEAL_ENTRY_INOUT) now reports its realized profit        |
//| instead of being dropped entirely; the opening deal looked up     |
//| for a close is the LATEST one at or before it, not the first ever |
//| found, so a reversal's own entry is no longer mistaken for the    |
//| position's original one; the entry side's commission is now      |
//| summed in, not just the exit side's; and prices are formatted     |
//| with the DEAL's OWN symbol's decimal precision, not the current   |
//| chart's — a history entry for a different symbol than the one     |
//| this EA is attached to no longer has its prices corrupted to the  |
//| chart symbol's decimal count.                                     |
//|                                                                  |
//| VERSION 2.12 (2026-12): command binding + persistent dedup, and   |
//| a LEVERAGE= field so the platform can size positions on MT5 the   |
//| same way it does on cTrader.                                      |
//|  - OPEN now carries the symbol it was built for and an expiry;    |
//|    this EA refuses one for a different symbol (the chart changed  |
//|    since the command was queued) or one that has outlived its     |
//|    window, instead of executing it against whatever is current.   |
//|  - CLOSE now carries the position ticket it means to close; this  |
//|    EA refuses one that no longer matches the open position         |
//|    instead of closing whatever happens to be open. A command with |
//|    no ticket (an older server, or no position known when it was    |
//|    queued) falls back to the old "close whatever is open" rule.   |
//|  - Already-handled command ids now persist in the terminal's      |
//|    global variables, not a 100-slot in-memory ring buffer — an EA |
//|    restart no longer forgets which commands it already executed,  |
//|    which is what let the server's own resend-until-ACK behaviour  |
//|    execute the SAME order twice across a restart.                 |
//|  - LEVERAGE= reports AccountInfoInteger(ACCOUNT_LEVERAGE) so the   |
//|    platform's position sizing has a real number instead of no     |
//|    leverage_for() at all.                                          |
//|                                                                  |
//| VERSION 2.13 (2026-12): a position closed in several tranches     |
//| no longer has the opening deal's FULL commission added to EVERY   |
//| tranche's history row — each row now gets its allocated share     |
//| (proportional to the tranche's volume), so the bridge server's    |
//| own sum across tranches adds back up to the one real commission   |
//| the broker charged instead of counting it once per tranche.       |
//|                                                                  |
//| VERSION 2.14 (2026-12): the other half of the same bug. A netting |
//| position BUILT in several fills (e.g. two 0.5-lot BUYs netted     |
//| into one 1.0-lot position) and then closed in one close used to   |
//| have EACH opening fill's commission divided by that fill's OWN    |
//| (smaller) volume and added in full — double-counting the opening  |
//| side whenever more than one opening deal matched. Commission is   |
//| now allocated by this close's share of the COMBINED matched       |
//| opening volume, not of each opening deal's own volume, so the     |
//| single-fill case (2.13's fix) is unchanged and the multi-fill     |
//| case now sums back to the one real commission too.                |
//|                                                                  |
//| ALSO IN 2.14: a persistent per-terminal install id, sent as       |
//| INSTALL= on every sync. The server binds a bridge secret to the   |
//| FIRST terminal that syncs with it; pasting the same secret into a |
//| SECOND terminal used to let both sync and dispatch the same       |
//| command, each with its own dedup store with no idea the other     |
//| existed — found as a real duplicate-order path during review.    |
//| A sync from any OTHER terminal is now refused outright with       |
//| ERR=install_mismatch, logged here and left refused until the      |
//| secret is regenerated from the dashboard — never resolved by a    |
//| later sync "winning". A pre-2.14 EA has no INSTALL= line at all   |
//| and is refused too, with ERR=upgrade_required, rather than being  |
//| silently treated as this terminal's own claim.                   |
//+------------------------------------------------------------------+
#property copyright "Apex4Traders"
#property link      "https://apex4traders.com"
#property version   "2.14"
#property strict

#include <Trade/Trade.mqh>

input string BotURL      = "https://apex4traders-api.onrender.com"; // Bot URL (no trailing slash)
input string Secret      = "";                                // Bridge secret from Apex4Traders
input int    SyncSeconds = 10;                                // Sync interval (seconds)
input int    CandleCount = 210;                               // Candles sent to the bot
input ENUM_TIMEFRAMES Timeframe = PERIOD_M5;                  // Must match bot TIMEFRAME
input int    HistoryDays = 30;                                // Closed-trade history window sent each sync

CTrade  trade;
string  g_acks = "";        // ACK lines queued for the next sync
int     g_failures = 0;
string  g_installId = "";   // this terminal's own id, set once in OnInit
int     g_installBlocked = 0;  // count of consecutive ERR=install_mismatch replies

//+------------------------------------------------------------------+
//| This TERMINAL's own id — set once, ever, and reused on every      |
//| restart via a global variable (same persistence GlobalVariable*  |
//| already gives the dedup store). Not derived from the secret: the |
//| whole point is that it identifies the terminal independently of  |
//| whatever secret happens to be pasted into it, so a second        |
//| terminal pasting the SAME secret still has a DIFFERENT id and is |
//| the one the server's binding check refuses.                      |
//+------------------------------------------------------------------+
#define GV_INSTALL_ID "ApexBridgeInstallId"
string GetInstallId()
{
   if(!GlobalVariableCheck(GV_INSTALL_ID))
   {
      MathSrand((int)TimeLocal() ^ (int)GetTickCount());
      double id = (double)AccountInfoInteger(ACCOUNT_LOGIN) * 1000000.0 +
                  (double)MathRand() * 10.0 + (double)(GetTickCount() % 10);
      GlobalVariableSet(GV_INSTALL_ID, id);
   }
   return DoubleToString(GlobalVariableGet(GV_INSTALL_ID), 0);
}

//+------------------------------------------------------------------+
int OnInit()
{
   if(StringLen(Secret) < 8)
   {
      Alert("ApexBridge: set a Secret (8+ chars, same as MT_BRIDGE_SECRET in the bot).");
      return(INIT_PARAMETERS_INCORRECT);
   }
   g_installId = GetInstallId();
   trade.SetDeviationInPoints(20);
   EventSetTimer(SyncSeconds);
   Print("ApexBridge started → ", BotURL, " (", _Symbol, " ", EnumToString(Timeframe), ")",
         " install=", g_installId);
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason) { EventKillTimer(); }

//+------------------------------------------------------------------+
//| Build the snapshot and exchange it with the bot                  |
//+------------------------------------------------------------------+
void OnTimer()
{
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick)) return;

   string body = "SECRET=" + Secret + "\n";
   body += "INSTALL=" + g_installId + "\n";
   body += "SYMBOL=" + _Symbol + "\n";
   body += "BID=" + DoubleToString(tick.bid, _Digits) + "\n";
   body += "ASK=" + DoubleToString(tick.ask, _Digits) + "\n";
   body += "BALANCE=" + DoubleToString(AccountInfoDouble(ACCOUNT_BALANCE), 2) + "\n";
   body += "EQUITY=" + DoubleToString(AccountInfoDouble(ACCOUNT_EQUITY), 2) + "\n";
   body += "MODE=" + AccountModeString() + "\n";
   body += "SPEC=" + DoubleToString(SymbolInfoDouble(_Symbol, SYMBOL_TRADE_CONTRACT_SIZE), 2) + "|" +
           DoubleToString(SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN), 2) + "|" +
           DoubleToString(SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP), 2) + "|" +
           DoubleToString(SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX), 2) + "|" +
           (string)_Digits + "\n";
   body += "TIMEFRAME=" + (string)(PeriodSeconds(Timeframe) / 60) + "\n";
   body += "LEVERAGE=" + (string)AccountInfoInteger(ACCOUNT_LEVERAGE) + "\n";

   if(PositionSelect(_Symbol))
   {
      string side = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY) ? "BUY" : "SELL";
      // ticket|side|lots|entry|sl|tp — v1 servers read only the first three
      // fields after SECRET/SYMBOL and ignore the rest; sl/tp of 0 means
      // "none set", same as an absent stop in the platform's own position
      // rows (a stop that was never set is not reported as a number).
      body += "POSITION=" + (string)PositionGetInteger(POSITION_TICKET) + "|" +
              side + "|" +
              DoubleToString(PositionGetDouble(POSITION_VOLUME), 2) + "|" +
              DoubleToString(PositionGetDouble(POSITION_PRICE_OPEN), _Digits) + "|" +
              DoubleToString(PositionGetDouble(POSITION_SL), _Digits) + "|" +
              DoubleToString(PositionGetDouble(POSITION_TP), _Digits) + "\n";
   }
   else body += "POSITION=NONE\n";

   body += BuildDealHistory();
   body += g_acks;

   MqlRates rates[];
   int n = CopyRates(_Symbol, Timeframe, 0, CandleCount, rates);
   for(int i = 0; i < n; i++)
   {
      body += "CANDLE=" + (string)(long)rates[i].time + "|" +
              DoubleToString(rates[i].open,  _Digits) + "|" +
              DoubleToString(rates[i].high,  _Digits) + "|" +
              DoubleToString(rates[i].low,   _Digits) + "|" +
              DoubleToString(rates[i].close, _Digits) + "|" +
              (string)rates[i].tick_volume + "\n";
   }

   char data[], result[];
   string headers;
   StringToCharArray(body, data, 0, StringLen(body), CP_UTF8);

   ResetLastError();
   int status = WebRequest("POST", BotURL + "/api/mt/sync",
                           "Content-Type: text/plain\r\n", 10000,
                           data, result, headers);
   if(status != 200)
   {
      string errBody = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
      // These two refusals are permanent until a human acts (regenerate the
      // secret from the dashboard, or update this EA) — resending the same
      // body on the next timer tick would just be refused again. Logged
      // loudly once, then throttled the same way an ordinary sync failure
      // already is, rather than repeating every SyncSeconds forever.
      if(StringFind(errBody, "ERR=install_mismatch") == 0)
      {
         g_installBlocked++;
         if(g_installBlocked == 1 || g_installBlocked % 30 == 0)
            Print("ApexBridge: this secret is bound to a DIFFERENT installation. ",
                  "No commands will run here. Regenerate the bridge secret on the ",
                  "dashboard and paste the new one into THIS terminal to move it.");
         return;
      }
      if(StringFind(errBody, "ERR=upgrade_required") == 0)
      {
         g_installBlocked++;
         if(g_installBlocked == 1 || g_installBlocked % 30 == 0)
            Print("ApexBridge: the server refused this sync — update to the latest ",
                  "ApexBridge.mq5 (2.14 or later) and reattach it.");
         return;
      }
      g_installBlocked = 0;
      g_failures++;
      if(g_failures == 1 || g_failures % 30 == 0)
         Print("ApexBridge: sync failed (HTTP ", status, ", err ", GetLastError(),
               "). Is the URL whitelisted in Tools->Options->Expert Advisors?");
      return;
   }
   g_installBlocked = 0;
   if(g_failures > 0) { Print("ApexBridge: reconnected."); g_failures = 0; }
   g_acks = "";

   string resp = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   string lines[];
   int k = StringSplit(resp, '\n', lines);
   for(int i = 0; i < k; i++)
      if(StringFind(lines[i], "CMD=") == 0)
         HandleCommand(StringSubstr(lines[i], 4));
}

//+------------------------------------------------------------------+
//| The account's real trade mode, read from the terminal/broker,    |
//| never from an input or a guess — this is what unlocks letting    |
//| the platform treat MT5 as your active automation broker.         |
//+------------------------------------------------------------------+
string AccountModeString()
{
   long mode = AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(mode == ACCOUNT_TRADE_MODE_DEMO)    return("DEMO");
   if(mode == ACCOUNT_TRADE_MODE_CONTEST) return("CONTEST");
   if(mode == ACCOUNT_TRADE_MODE_REAL)    return("REAL");
   return("");
}

//+------------------------------------------------------------------+
//| A symbol's own price precision, not the current chart's. History  |
//| can hold deals for a symbol other than the one this EA is         |
//| attached to (an account traded outside the bridge, or a symbol    |
//| change) — formatting its prices with _Digits silently corrupts    |
//| them to the chart symbol's decimal count instead.                 |
//+------------------------------------------------------------------+
int DigitsOf(string symbol)
{
   long d = SymbolInfoInteger(symbol, SYMBOL_DIGITS);
   return (d > 0) ? (int)d : _Digits;
}

//+------------------------------------------------------------------+
//| Closed-trade history for the last HistoryDays, one DEAL= line per |
//| closed position. Sent in full on every sync — the bridge server   |
//| replaces its cached copy each time rather than tracking deltas,   |
//| so a missed sync or a restarted server loses nothing: the next    |
//| successful sync repopulates it, same as bid/ask/balance/position. |
//+------------------------------------------------------------------+
string BuildDealHistory()
{
   datetime from = TimeCurrent() - HistoryDays * 86400;
   if(!HistorySelect(from, TimeCurrent())) return("");

   int total = HistoryDealsTotal();
   string out = "";
   // OUT, OUT_BY and INOUT deals all become a closed-trade row. INOUT is a
   // netting-account reversal: an opposite order larger than the open
   // position closes it AND opens the new direction in the SAME deal —
   // excluding it entirely (as an earlier version of this EA did) drops
   // the realized profit on the closed portion from the history the
   // platform sees. Partial closes are not merged here — every closing
   // deal is its own row, same as the platform never aggregates cTrader's
   // own partial-close deals into one line; the bridge server merges rows
   // that share a position id.
   for(int i = 0; i < total; i++)
   {
      ulong outTicket = HistoryDealGetTicket(i);
      if(outTicket == 0) continue;
      long dealType = HistoryDealGetInteger(outTicket, DEAL_TYPE);
      if(dealType != DEAL_TYPE_BUY && dealType != DEAL_TYPE_SELL) continue;
      long entryType = HistoryDealGetInteger(outTicket, DEAL_ENTRY);
      if(entryType != DEAL_ENTRY_OUT && entryType != DEAL_ENTRY_OUT_BY
         && entryType != DEAL_ENTRY_INOUT) continue;

      long     posId   = (long)HistoryDealGetInteger(outTicket, DEAL_POSITION_ID);
      string   symbol  = HistoryDealGetString(outTicket, DEAL_SYMBOL);
      int      symDigits = DigitsOf(symbol);
      // The OUT deal's own side is the closing trade; the position's side
      // is the opposite (closing a BUY position is a SELL deal).
      string side    = (dealType == DEAL_TYPE_SELL) ? "BUY" : "SELL";
      double lots    = HistoryDealGetDouble(outTicket, DEAL_VOLUME);
      double exitPx  = HistoryDealGetDouble(outTicket, DEAL_PRICE);
      double net     = HistoryDealGetDouble(outTicket, DEAL_PROFIT);
      double swap    = HistoryDealGetDouble(outTicket, DEAL_SWAP);
      double comm    = HistoryDealGetDouble(outTicket, DEAL_COMMISSION);
      long   closeTs = (long)HistoryDealGetInteger(outTicket, DEAL_TIME);

      // The opening deal for THIS closing leg: the position id can be
      // reused across a netting reversal, so the right opening deal is not
      // "the first IN found" but the LATEST IN-or-INOUT deal on this
      // position id that happened at or before this close — a later
      // reversal's own entry, not the position's original one. INOUT
      // counts here too: it is simultaneously the close of the old leg
      // and the open of the new one.
      string entryPxStr = "", openTsStr = "";
      long   bestOpenTs = -1;
      // Pass 1: find the display entry price (the LATEST matching opening
      // deal, same reasoning as before) and MATCHEDVOLUME — the combined
      // volume of every opening deal this close can be attributed to, which
      // is more than one deal whenever the position was BUILT in several
      // fills (a netting account's own averaging: e.g. two 0.5-lot BUYs
      // netted into one 1.0-lot position, then closed in a single SELL).
      double matchedVolume = 0;
      for(int j = 0; j < total; j++)
      {
         ulong inTicket = HistoryDealGetTicket(j);
         if(inTicket == 0 || inTicket == outTicket) continue;
         if((long)HistoryDealGetInteger(inTicket, DEAL_POSITION_ID) != posId) continue;
         long inEntry = HistoryDealGetInteger(inTicket, DEAL_ENTRY);
         if(inEntry != DEAL_ENTRY_IN && inEntry != DEAL_ENTRY_INOUT) continue;
         long inTs = (long)HistoryDealGetInteger(inTicket, DEAL_TIME);
         if(inTs > closeTs) continue;              // opened after this close: not it
         matchedVolume += HistoryDealGetDouble(inTicket, DEAL_VOLUME);
         if(inTs < bestOpenTs) continue;            // an earlier open already found
         bestOpenTs = inTs;
         entryPxStr = DoubleToString(HistoryDealGetDouble(inTicket, DEAL_PRICE), symDigits);
         openTsStr  = (string)inTs;
      }
      // Pass 2: the entry side's own commission, where the broker charges
      // one on the opening leg too — summed into this row's total rather
      // than only ever reporting the exit side's.
      //
      // ALLOCATED BY THIS CLOSE'S SHARE OF MATCHEDVOLUME (every matching
      // opening deal's volume combined), not of each individual opening
      // deal's own volume. Dividing each opening deal's commission by ITS
      // OWN volume — what this used to do — was correct only when exactly
      // one opening deal matched: with two, each got divided by its own
      // (smaller) volume and both full shares were added, double-counting
      // the pair. A position opened in 2x0.5-lot fills and closed in one
      // 1.0-lot close used to report 2x the real opening commission,
      // because `lots` (1.0, the close) was divided by 0.5 (one single
      // fill) TWICE — once per matching opening deal. Dividing by
      // matchedVolume instead keeps the single-opening-deal case unchanged
      // (matchedVolume == that deal's own volume there) while making the
      // multi-fill case sum back to exactly the real total: each deal's
      // share is (lots / matchedVolume) of ITS OWN commission, and those
      // shares sum to (lots / matchedVolume) * totalOpenCommission, which
      // for a position fully closed across one or more tranches totals
      // exactly the real commission paid on the open side — the same
      // tranche-sums-to-one property the partial-close fix already proved,
      // now also holding across multiple opening fills, not just one.
      // Found as a separate, deeper bug in the same area during Codex's
      // review of commit d9115e7 (which fixed the partial-close direction
      // of this same double-count but not this one).
      for(int j = 0; j < total; j++)
      {
         ulong inTicket = HistoryDealGetTicket(j);
         if(inTicket == 0 || inTicket == outTicket) continue;
         if((long)HistoryDealGetInteger(inTicket, DEAL_POSITION_ID) != posId) continue;
         long inEntry = HistoryDealGetInteger(inTicket, DEAL_ENTRY);
         if(inEntry != DEAL_ENTRY_IN && inEntry != DEAL_ENTRY_INOUT) continue;
         long inTs = (long)HistoryDealGetInteger(inTicket, DEAL_TIME);
         if(inTs > closeTs) continue;
         double inComm = HistoryDealGetDouble(inTicket, DEAL_COMMISSION);
         comm += (matchedVolume > 0) ? inComm * (lots / matchedVolume) : inComm;
      }

      out += "DEAL=" + (string)posId + "|" + symbol + "|" + side + "|" +
             DoubleToString(lots, 2) + "|" + entryPxStr + "|" +
             DoubleToString(exitPx, symDigits) + "|" +
             DoubleToString(net, 2) + "|" + openTsStr + "|" +
             (string)closeTs + "|" + DoubleToString(swap, 2) + "|" +
             DoubleToString(comm, 2) + "\n";
   }
   return(out);
}

//+------------------------------------------------------------------+
//| Command ids already executed (or rejected), persisted as the      |
//| terminal's own global variables rather than an in-memory ring     |
//| buffer — a ring buffer resets if the EA restarts, and the server  |
//| re-sends a command on every sync until it sees the matching ACK,  |
//| in case the ACK never arrived (a dropped response, a lost sync).  |
//| An in-memory-only record of "already done" means an EA restart    |
//| between a fill and its ACK getting through forgets the fill ever  |
//| happened, and the next resend of that same command executes the   |
//| SAME order a second time — found during review as the exact gap   |
//| the original 2.10 ring buffer closed only until the next restart. |
//| GlobalVariable* persists in the TERMINAL (not this EA's own       |
//| memory) across both an EA restart and a terminal restart, which   |
//| is what actually closes it. Pruned by age rather than left to      |
//| grow forever — a command's own expiry (far shorter than GV_TTL_S) |
//| means nothing legitimate is still "pending" this long after it    |
//| was marked handled; this is housekeeping, not a safety window.    |
//+------------------------------------------------------------------+
#define GV_PREFIX "ApexBridgeDone_"
#define GV_TTL_S  (7 * 86400)

bool AlreadyHandled(string idStr)
{
   return(GlobalVariableCheck(GV_PREFIX + idStr));
}

void MarkHandled(string idStr)
{
   GlobalVariableSet(GV_PREFIX + idStr, (double)TimeCurrent());
   PruneOldHandled();
}

//+------------------------------------------------------------------+
//| Housekeeping: drop handled-command markers older than GV_TTL_S so |
//| this terminal's global-variable list does not grow without bound  |
//| over months of live trading. Walked backwards because deleting by |
//| index shifts everything after it forward.                         |
//+------------------------------------------------------------------+
void PruneOldHandled()
{
   datetime now = TimeCurrent();
   int total = GlobalVariablesTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      string name = GlobalVariableName(i);
      if(StringFind(name, GV_PREFIX) != 0) continue;
      datetime ts = (datetime)GlobalVariableGet(name);
      if(now - ts > GV_TTL_S)
         GlobalVariableDel(name);
   }
}

//+------------------------------------------------------------------+
//| Execute one bot command:                                         |
//|   id|OPEN|side|lots|sl|tp|rawSymbol|expiresAt   (2.12+)          |
//|   id|OPEN|side|lots|sl|tp                       (pre-2.12 server) |
//|   id|CLOSE|ticket|expiresAt                     (2.12+)          |
//|   id|CLOSE                                      (pre-2.12 server) |
//+------------------------------------------------------------------+
void HandleCommand(string cmd)
{
   string p[];
   int n = StringSplit(cmd, '|', p);
   if(n < 2) return;
   string id = p[0], action = p[1];

   if(AlreadyHandled(id))
   {
      // Already executed (or already rejected) — resend the ack in case
      // the first one never reached the server, but never trade twice.
      g_acks += "ACK=" + id + "|DUPLICATE|0\n";
      return;
   }

   if(action == "OPEN" && n >= 6)
   {
      // A 2.12+ command carries the symbol and expiry it was built for.
      // Checked BEFORE anything is sent to the trade server: a command
      // that sat queued across several sync cycles must not execute
      // against a chart that has since changed, or long after the moment
      // it was meant for — see place_order()'s own comment in
      // apex/brokers/mt5_bridge.py for why this matters.
      if(n >= 8)
      {
         string wantSymbol = p[6];
         datetime expiresAt = (datetime)StringToInteger(p[7]);
         if(TimeCurrent() > expiresAt)
         {
            MarkHandled(id);
            g_acks += "ACK=" + id + "|EXPIRED|0\n";
            Print("ApexBridge: OPEN ", id, " expired before it could run — skipped");
            return;
         }
         if(StringCompare(wantSymbol, _Symbol, false) != 0)
         {
            MarkHandled(id);
            g_acks += "ACK=" + id + "|WRONG_SYMBOL|0\n";
            Print("ApexBridge: OPEN ", id, " was for ", wantSymbol,
                  " but this chart is ", _Symbol, " — refused, not executed here");
            return;
         }
      }
      double lots = NormalizeLots(StringToDouble(p[3]));
      double sl   = StringToDouble(p[4]);
      double tp   = StringToDouble(p[5]);
      bool ok;
      if(p[2] == "BUY")
         ok = trade.Buy(lots, _Symbol, 0.0, sl, tp, "ApexBot");
      else
         ok = trade.Sell(lots, _Symbol, 0.0, sl, tp, "ApexBot");
      double fill = trade.ResultPrice();
      MarkHandled(id);
      g_acks += "ACK=" + id + "|" + (ok ? "FILLED" : "REJECTED") + "|" +
                DoubleToString(fill, _Digits) + "\n";
      Print("ApexBridge: OPEN ", p[2], " ", DoubleToString(lots, 2), " → ",
            ok ? "filled @ " + DoubleToString(fill, _Digits) : "REJECTED " + (string)trade.ResultRetcode());
   }
   else if(action == "CLOSE")
   {
      // A 2.12+ command carries the ticket it means to close and an
      // expiry. An empty ticket (an older server, or no position known
      // when the close was queued) falls back to the pre-2.12 behaviour
      // of closing whatever is open on this chart.
      string wantTicket = (n >= 3) ? p[2] : "";
      if(n >= 4)
      {
         datetime expiresAt = (datetime)StringToInteger(p[3]);
         if(TimeCurrent() > expiresAt)
         {
            MarkHandled(id);
            g_acks += "ACK=" + id + "|EXPIRED|0\n";
            Print("ApexBridge: CLOSE ", id, " expired before it could run — skipped");
            return;
         }
      }
      bool ok = true;
      double px = 0;
      if(PositionSelect(_Symbol))
      {
         string haveTicket = (string)PositionGetInteger(POSITION_TICKET);
         if(StringLen(wantTicket) > 0 && wantTicket != haveTicket)
         {
            // The position this close was meant for is gone — a different
            // one is open now. Closing it anyway would be exactly the
            // review finding this field closes: a stale CLOSE landing on
            // the WRONG position because none of this was checked.
            MarkHandled(id);
            g_acks += "ACK=" + id + "|WRONG_POSITION|0\n";
            Print("ApexBridge: CLOSE ", id, " was for ticket ", wantTicket,
                  " but the open position here is ", haveTicket,
                  " — refused, not closed");
            return;
         }
         ok = trade.PositionClose(_Symbol);
         px = trade.ResultPrice();
      }
      MarkHandled(id);
      g_acks += "ACK=" + id + "|" + (ok ? "CLOSED" : "REJECTED") + "|" +
                DoubleToString(px, _Digits) + "\n";
      Print("ApexBridge: CLOSE → ", ok ? "done" : "REJECTED");
   }
   else
   {
      // Unknown command — ack it so the queue doesn't jam
      MarkHandled(id);
      g_acks += "ACK=" + id + "|REJECTED|0\n";
   }
}

//+------------------------------------------------------------------+
//| Clamp lots to the broker's min/step/max                          |
//+------------------------------------------------------------------+
double NormalizeLots(double lots)
{
   double minLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double maxLot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double step   = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(step > 0) lots = MathFloor(lots / step) * step;
   return(MathMin(MathMax(lots, minLot), maxLot));
}
//+------------------------------------------------------------------+
