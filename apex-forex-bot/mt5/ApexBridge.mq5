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
//+------------------------------------------------------------------+
#property copyright "Apex4Traders"
#property link      "https://apex4traders.com"
#property version   "2.10"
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

//+------------------------------------------------------------------+
int OnInit()
{
   if(StringLen(Secret) < 8)
   {
      Alert("ApexBridge: set a Secret (8+ chars, same as MT_BRIDGE_SECRET in the bot).");
      return(INIT_PARAMETERS_INCORRECT);
   }
   trade.SetDeviationInPoints(20);
   EventSetTimer(SyncSeconds);
   Print("ApexBridge started → ", BotURL, " (", _Symbol, " ", EnumToString(Timeframe), ")");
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
      g_failures++;
      if(g_failures == 1 || g_failures % 30 == 0)
         Print("ApexBridge: sync failed (HTTP ", status, ", err ", GetLastError(),
               "). Is the URL whitelisted in Tools->Options->Expert Advisors?");
      return;
   }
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
   // Only OUT deals become a closed-trade row; each one looks back through
   // the same selected window for the IN deal that opened its position.
   // Partial closes are not merged here — every OUT deal (full or partial)
   // is its own row, same as the platform never aggregates cTrader's own
   // partial-close deals into one line. A position opened before the
   // window (no IN deal found inside it) still gets a row: entry fields
   // are sent empty rather than the row being dropped or a price guessed.
   for(int i = 0; i < total; i++)
   {
      ulong outTicket = HistoryDealGetTicket(i);
      if(outTicket == 0) continue;
      long dealType = HistoryDealGetInteger(outTicket, DEAL_TYPE);
      if(dealType != DEAL_TYPE_BUY && dealType != DEAL_TYPE_SELL) continue;
      long entryType = HistoryDealGetInteger(outTicket, DEAL_ENTRY);
      if(entryType != DEAL_ENTRY_OUT && entryType != DEAL_ENTRY_OUT_BY) continue;

      long   posId   = (long)HistoryDealGetInteger(outTicket, DEAL_POSITION_ID);
      string symbol  = HistoryDealGetString(outTicket, DEAL_SYMBOL);
      // The OUT deal's own side is the closing trade; the position's side
      // is the opposite (closing a BUY position is a SELL deal).
      string side    = (dealType == DEAL_TYPE_SELL) ? "BUY" : "SELL";
      double lots    = HistoryDealGetDouble(outTicket, DEAL_VOLUME);
      double exitPx  = HistoryDealGetDouble(outTicket, DEAL_PRICE);
      double net     = HistoryDealGetDouble(outTicket, DEAL_PROFIT);
      double swap    = HistoryDealGetDouble(outTicket, DEAL_SWAP);
      double comm    = HistoryDealGetDouble(outTicket, DEAL_COMMISSION);
      long   closeTs = (long)HistoryDealGetInteger(outTicket, DEAL_TIME);

      string entryPxStr = "", openTsStr = "";
      for(int j = 0; j < total; j++)
      {
         ulong inTicket = HistoryDealGetTicket(j);
         if(inTicket == 0) continue;
         if((long)HistoryDealGetInteger(inTicket, DEAL_POSITION_ID) != posId) continue;
         if(HistoryDealGetInteger(inTicket, DEAL_ENTRY) != DEAL_ENTRY_IN) continue;
         entryPxStr = DoubleToString(HistoryDealGetDouble(inTicket, DEAL_PRICE), _Digits);
         openTsStr  = (string)HistoryDealGetInteger(inTicket, DEAL_TIME);
         break;
      }

      out += "DEAL=" + (string)posId + "|" + symbol + "|" + side + "|" +
             DoubleToString(lots, 2) + "|" + entryPxStr + "|" +
             DoubleToString(exitPx, _Digits) + "|" +
             DoubleToString(net, 2) + "|" + openTsStr + "|" +
             (string)closeTs + "|" + DoubleToString(swap, 2) + "|" +
             DoubleToString(comm, 2) + "\n";
   }
   return(out);
}

//+------------------------------------------------------------------+
//| Last 100 command ids already executed (or rejected) — a ring     |
//| buffer, not a database: resets if the EA restarts. The server    |
//| re-sends a command on every sync until it sees the matching ACK, |
//| in case the ACK never arrived (a dropped response, a lost sync). |
//| Without this, that exact retry would execute the SAME order      |
//| twice: the id would only be dropped from the server's queue once |
//| the ACK got through, but a response that already carried CMD=42  |
//| would do so again on the next tick if the previous ACK for 42    |
//| never made it back — found during review, before anyone ran this |
//| EA against a real account.                                       |
//+------------------------------------------------------------------+
long g_doneIds[100];
int  g_doneCount = 0;

bool AlreadyHandled(string idStr)
{
   long id = StringToInteger(idStr);
   for(int i = 0; i < g_doneCount; i++)
      if(g_doneIds[i] == id) return(true);
   return(false);
}

void MarkHandled(string idStr)
{
   long id = StringToInteger(idStr);
   if(g_doneCount < 100)
      g_doneIds[g_doneCount++] = id;
   else
   {
      for(int i = 1; i < 100; i++) g_doneIds[i - 1] = g_doneIds[i];
      g_doneIds[99] = id;
   }
}

//+------------------------------------------------------------------+
//| Execute one bot command: id|OPEN|side|lots|sl|tp  or  id|CLOSE   |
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
      bool ok = true;
      double px = 0;
      if(PositionSelect(_Symbol))
      {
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
