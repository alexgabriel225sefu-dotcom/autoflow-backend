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
//| 3. Add symbols to Market Watch. Attach once to any chart.       |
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
//| VERSION 2.14: chronological netting and reversal accounting.   |
//| Partial closes consume the position's remaining entry commission,|
//| and a reversal allocates its fee to both sides by their volume.  |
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
//|                                                                  |
//| VERSION 2.17 (2026-12): a MODIFY command — the server can now ask |
//| this EA to replace an open position's SL/TP by ticket, closing    |
//| the gap where break-even and trailing-stop management (already   |
//| live on cTrader) silently did nothing on MT5. Same binding and    |
//| idempotency rules as OPEN/CLOSE: a MODIFY carries the ticket,     |
//| login, server and an expiry, is refused if the ticket no longer   |
//| matches an open position on this chart (AckRedeliverable, same as |
//| CLOSE), and is executed at most once per command id. A pre-2.17   |
//| server never sends MODIFY, so this is purely additive — nothing   |
//| about OPEN/CLOSE handling changed.                                |
//+------------------------------------------------------------------+
#property copyright "Apex4Traders"
#property link      "https://apex4traders.com"
// v2.17 added the MODIFY command (SL/TP amend by ticket, PR #243).
// v2.18 added BuildNewsEvents()/NEWS= (PR #244).
// v2.19 adds `profit` (POSITION_PROFIT) to the POSITION= line below — all
// three wire additions carried forward together.
// v2.20 reports Market Watch and routes by exact symbol or ticket.
// v2.21 split the server's per-symbol candle windows (WATCH=/HOLD=/BAR=).
// v2.22 adds RELEASE=1 (OnDeinit releases this terminal's own session lease
// on a parameter/timeframe change, PR #255).
// v2.23 fixes BAR= so it is actually oldest-to-newest (CopyRates fills its
// array newest-first; the backend discarded every v2.21 window because it
// never was). Developed in parallel with v2.22 from the same v2.20 base;
// this version carries both additions forward together.
// v2.23.1 is diagnostic-only: rate-limited Print() lines (once per symbol
// per 5 min) for a symbol skipped because SERIES_SYNCHRONIZED is false, a
// CopyRates() call that returns <= 0 (with GetLastError()), and a window
// actually sent (bar count, first/last time) — so a live deploy's EA
// journal says WHY no candle data reaches the server, instead of nothing.
// It also now kicks a history download for a non-synchronized symbol
// (SymbolSelect + a 1-bar CopyRates) instead of only waiting for one.
// v2.24 adds UTC_OFFSET= (broker clock minus UTC, in seconds). BAR= and DEAL=
// times stay on the broker's clock; the server converts them. Without this
// line the server opens no new trades. The offset is printed to the Experts log.
// NEWS= minutes are now measured from TimeTradeServer(), not the last tick.
// v2.25 adds CURRENCY= (the account's deposit currency). The server sizes in US
// dollars, so it opens no new trades on an account that is not in USD.
// v2.26 refuses OPEN unless the reply that carries it says HALTED=0, so an
// account paused by its loss limits opens nothing. CLOSE and MODIFY still run.
// v2.27 waits briefly when another chart is executing a command, instead of
// leaving the command for the next sync, and frees a lock left behind by an EA
// that stopped in the middle of one. A refused volume says why in the log.
// v2.28 adds MARGIN_MODE= and POSITIONS= (how many positions are open on the
// account). The server opens nothing until every one of them has been read.
#property version   "2.28"
#property strict

#include <Trade/Trade.mqh>

input string BotURL      = "https://apex4traders-api.onrender.com"; // Bot URL (no trailing slash)
input string InstallStorageSlot = "";  // Optional portable slot for one installation
input string Secret      = "";                                // Bridge secret from Apex4Traders
input int    SyncSeconds = 10;                                // Sync interval (seconds)
input int    CandleCount = 210;                               // Candles sent to the bot
input ENUM_TIMEFRAMES Timeframe = PERIOD_M5;                  // Must match bot TIMEFRAME
input int    HistoryDays = 30;                                // Closed-trade history window sent each sync
input int    NewsWindowHours = 4;                             // ±hours of high-impact calendar events reported
input int    NewsMaxEvents   = 20;                            // Cap on NEWS= events per sync (bounded payload)

CTrade  trade;
string  g_acks = "";        // ACK lines queued for the next sync
int     g_failures = 0;
string  g_sessionId = "";   // volatile per attachment, never shared by a portable slot
string  g_installId = "";   // this terminal's own id, set once in OnInit
int     g_installBlocked = 0;  // count of consecutive ERR=install_mismatch replies
bool    g_lockBusy = false;    // the lock was not free during this reply
double  g_lockValue = 0;       // the time this EA took the execution lock
bool    g_openHalted = true;   // OPEN is refused until a reply says HALTED=0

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
#define GV_EXECUTION_LOCK "ApexBridgeExecutionLock"
#define LOCK_STALE_SECONDS 300
#define GV_IN_FLIGHT "ApexBridgeInFlight_"
string InstallIdFile()
{
   string slot = InstallStorageSlot;
   if(slot == "")
   {
      // FILE_COMMON is shared by all desktop terminals. Isolate the default
      // file to this terminal so two installs never inherit each other's ID.
      string path = TerminalInfoString(TERMINAL_DATA_PATH);
      uint hash = 2166136261;
      for(int i = 0; i < StringLen(path); i++)
         hash = (hash ^ StringGetCharacter(path, i)) * 16777619;
      slot = "local_" + IntegerToString((long)hash);
   }
   else
   {
      if(StringLen(slot) > 40) return "";
      for(int i = 0; i < StringLen(slot); i++)
      {
         ushort c = StringGetCharacter(slot, i);
         if(!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '_' || c == '-'))
            return "";
      }
      slot = "portable_" + slot;
   }
   return "ApexBridgeInstallId_" + slot + ".bin";
}

bool ValidInstallId(double id)
{
   return MathIsValidNumber(id) && id > 0 && id < 9007199254740992.0 &&
          MathFloor(id) == id;
}

double ReadInstallIdFile(string name)
{
   int h = FileOpen(name, FILE_READ | FILE_BIN | FILE_COMMON | FILE_SHARE_READ);
   if(h == INVALID_HANDLE) return 0;
   double id = FileSize(h) == 8 ? FileReadDouble(h) : 0;
   FileClose(h);
   return ValidInstallId(id) ? id : 0;
}

bool WriteInstallIdFile(string name, double id)
{
   int h = FileOpen(name, FILE_WRITE | FILE_BIN | FILE_COMMON);
   if(h == INVALID_HANDLE) return false;
   bool wrote = FileWriteDouble(h, id) == 8;
   FileFlush(h);
   FileClose(h);
   return wrote && ReadInstallIdFile(name) == id;
}

string GetInstallId()
{
   string file = InstallIdFile();
   if(file == "") return "";
   double id = 0;
   bool hasGlobal = GlobalVariableCheck(GV_INSTALL_ID);
   bool hasFile = FileIsExist(file, FILE_COMMON);
   bool validGlobal = hasGlobal && GlobalVariableGet(GV_INSTALL_ID, id) &&
                      ValidInstallId(id);
   if(!validGlobal)
   {
      id = ReadInstallIdFile(file);
      if(!ValidInstallId(id))
      {
         // A damaged or unreadable existing identity must never silently
         // create a fresh installation and try to replace the binding.
         if(hasGlobal || hasFile) return "";
         string path = TerminalInfoString(TERMINAL_DATA_PATH);
         uint seed = (uint)TimeLocal() ^ GetTickCount() ^ (uint)GetMicrosecondCount();
         for(int i = 0; i < StringLen(path); i++)
            seed = (seed ^ StringGetCharacter(path, i)) * 16777619;
         MathSrand((int)seed);
         id = (double)MathRand() * 274877906944.0 +
              (double)MathRand() * 8388608.0 +
              (double)MathRand() * 256.0 + (double)(MathRand() % 256);
         if(!ValidInstallId(id)) return "";
      }
      if(GlobalVariableSet(GV_INSTALL_ID, id) == 0) return "";
      GlobalVariablesFlush();
   }
   // The terminal global is primary if both copies exist. Some hosted
   // terminals cannot write Common/Files; a valid primary still works.
   if(ReadInstallIdFile(file) != id && !WriteInstallIdFile(file, id))
      Print("ApexBridge: could not mirror the installation ID to Common/Files.");
   return DoubleToString(id, 0);
}

//+------------------------------------------------------------------+
string NewSessionId()
{
   string entropy = TerminalInfoString(TERMINAL_DATA_PATH) + "|" +
                    (string)ChartID() + "|" + (string)TimeLocal() + "|" +
                    (string)GetTickCount64() + "|" + (string)GetMicrosecondCount();
   uchar data[], empty[], digest[];
   StringToCharArray(entropy, data, 0, WHOLE_ARRAY, CP_UTF8);
   if(CryptEncode(CRYPT_HASH_SHA256, data, empty, digest) != 32) return "";
   uint seed = 0;
   for(int i = 0; i < 4; i++) seed = (seed << 8) | digest[i];
   MathSrand((int)seed);
   string nonce = "";
   for(int i = 0; i < 16; i++)
      nonce += StringFormat("%02x", (int)(digest[i] ^ (MathRand() & 255)));
   return nonce;
}

int OnInit()
{
   if(StringLen(Secret) < 8)
   {
      Alert("ApexBridge: set a Secret (8+ chars, same as MT_BRIDGE_SECRET in the bot).");
      return(INIT_PARAMETERS_INCORRECT);
   }
   g_installId = GetInstallId();
   if(g_installId == "")
   {
      Alert("ApexBridge: this terminal could not persist its installation ID.");
      return(INIT_FAILED);
   }
   if(CandleCount < 1 || CandleCount > 2000) return(INIT_PARAMETERS_INCORRECT);
   if(SyncSeconds < 1 || SyncSeconds > 60)
   {
      Alert("ApexBridge: set SyncSeconds between 1 and 60 for the session lease.");
      return(INIT_PARAMETERS_INCORRECT);
   }
   g_sessionId = NewSessionId();
   if(g_sessionId == "") return(INIT_FAILED);
   if(!GlobalVariableCheck(GV_EXECUTION_LOCK))
      GlobalVariableTemp(GV_EXECUTION_LOCK);
   trade.SetDeviationInPoints(20);
   if(!EventSetTimer(SyncSeconds)) return(INIT_FAILED);
   Print("ApexBridge started → ", BotURL, " (", _Symbol, " ", EnumToString(Timeframe), ")",
         " install=", g_installId);
   return(INIT_SUCCEEDED);
}

void ReleaseSession()
{
   if(Secret == "" || g_installId == "" || g_sessionId == "") return;
   string body = "SECRET=" + Secret + "\nINSTALL=" + g_installId +
                 "\nSESSION=" + g_sessionId + "\nRELEASE=1\n";
   char data[], result[];
   string headers;
   int bytes = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8);
   if(bytes <= 1) return;
   ArrayResize(data, bytes - 1);
   WebRequest("POST", BotURL + "/api/mt/sync",
              "Content-Type: text/plain\r\n", 2000,
              data, result, headers);
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   // A parameter/timeframe change calls OnDeinit before the new attachment
   // starts. Release only our own server lease so the replacement can enter
   // immediately; the server's session compare protects another terminal.
   ReleaseSession();
}

//+------------------------------------------------------------------+
//| Build the snapshot and exchange it with the bot                  |
//+------------------------------------------------------------------+
string requestedBars[];
int barCursor = 0;

// Diagnostics: at most one Print() per symbol per 5 minutes for each of
// the candle-sync skip/empty/sent cases below, so a bad feed is visible
// in the EA journal without flooding it every SyncSeconds.
string   diagNames[];
datetime diagLastAt[];

bool DiagShouldPrint(string name)
{
   datetime now = TimeCurrent();
   for(int i = 0; i < ArraySize(diagNames); i++)
   {
      if(diagNames[i] != name) continue;
      if(now - diagLastAt[i] < 300) return false;
      diagLastAt[i] = now;
      return true;
   }
   int n = ArraySize(diagNames);
   ArrayResize(diagNames, n + 1);
   ArrayResize(diagLastAt, n + 1);
   diagNames[n] = name;
   diagLastAt[n] = now;
   return true;
}

bool Watched(string name)
{
   return name != "" && StringFind(name, "|") < 0 &&
          SymbolInfoInteger(name, SYMBOL_VISIBLE) &&
          SymbolInfoInteger(name, SYMBOL_TRADE_MODE) != SYMBOL_TRADE_MODE_DISABLED;
}

// One line at the start and one per real change (daylight saving). The two
// clocks are read a moment apart, so ignore differences under a minute.
long g_loggedOffset = LONG_MAX;

void LogUtcOffset(long offset)
{
   if(g_loggedOffset != LONG_MAX && MathAbs(offset - g_loggedOffset) < 60) return;
   g_loggedOffset = offset;
   Print("ApexBridge: broker time is UTC", (offset < 0 ? "-" : "+"),
         DoubleToString(MathAbs(offset) / 3600.0, 2), "h (", offset, "s)");
}

ulong nextAttempt = 0;
int retryDelay = 0;
string recovery = "";

bool FreshTick(string name, MqlTick &tick)
{
   if(!SymbolInfoTick(name, tick) || tick.bid <= 0 || tick.ask < tick.bid)
      return false;
   long age = TimeTradeServer() - tick.time;
   return age >= -5 && age <= 90;
}

// Terminal-local, never FILE_COMMON. Preserve the exact result and the
// attachment that submitted it, even if the next HTTP exchange is lost.
string ReceiptPath(string id)
{
   return "ApexReceipts\\" + g_installId + "_" + id + ".txt";
}

string ReadReceipt(string id, bool recovering)
{
   if(id == "" || (string)StringToInteger(id) != id) return "";
   int h = FileOpen(ReceiptPath(id), FILE_READ | FILE_TXT | FILE_ANSI | FILE_SHARE_READ);
   if(h == INVALID_HANDLE) return "";
   string owner = FileReadString(h);
   string ack = FileReadString(h);
   string endMarker = FileReadString(h);
   FileClose(h);
   if(endMarker != "END" || StringFind(ack, id + "|") != 0) return "";
   if(recovering) return "RECOVERY_SESSION=" + owner + "\nRECOVERY_ACK=" + ack + "\n";
   return "ACK=" + ack + "\n";
}

void OnTimer()
{
   if(GetTickCount64() < nextAttempt || !TerminalInfoInteger(TERMINAL_CONNECTED))
      return;
   // Schedule before any early return. A good response resets this below.
   retryDelay = (int)MathMin(60, MathMax(2, retryDelay * 2));
   nextAttempt = GetTickCount64() + (ulong)retryDelay * 1000;
   string body = "SECRET=" + Secret + "\n";
   long brokerTime = (long)TimeTradeServer();
   long utcOffset = brokerTime - (long)TimeGMT();
   LogUtcOffset(utcOffset);
   body += "EA_VERSION=2.28\nBROKER_TIME=" + (string)brokerTime + "\n";
   body += "UTC_OFFSET=" + (string)utcOffset + "\n";
   body += recovery;
   body += "INSTALL=" + g_installId + "\n";
   body += "SESSION=" + g_sessionId + "\n";
   body += "LOGIN=" + (string)AccountInfoInteger(ACCOUNT_LOGIN) + "\n";
   // A login number is only unique PER BROKER SERVER — the same login can
   // exist on two different demo servers (or the same login after a
   // server migration within one install). Reported so the server can
   // bind commands to the actual account, not just its login, and so this
   // EA can re-verify it immediately before executing one — see
   // IsCommandAccount below.
   body += "SERVER=" + AccountInfoString(ACCOUNT_SERVER) + "\n";
   body += "BALANCE=" + DoubleToString(AccountInfoDouble(ACCOUNT_BALANCE), 2) + "\n";
   body += "EQUITY=" + DoubleToString(AccountInfoDouble(ACCOUNT_EQUITY), 2) + "\n";
   body += "CURRENCY=" + AccountInfoString(ACCOUNT_CURRENCY) + "\n";
   body += "MARGIN_MODE=" + MarginModeString() + "\n";
   body += "MODE=" + AccountModeString() + "\n";
   body += "TIMEFRAME=" + (string)(PeriodSeconds(Timeframe) / 60) + "\n";
   body += "LEVERAGE=" + (string)AccountInfoInteger(ACCOUNT_LEVERAGE) + "\n";
   body += BuildNewsEvents();

   body += "MARKET_WATCH=1\n";
   int total = SymbolsTotal(true);
   for(int j = 0; j < total; j++)
   {
      string name = SymbolName(j, true);
      if(!Watched(name)) continue;
      int digits = DigitsOf(name);
      MqlTick tick = {};
      if(!FreshTick(name, tick)) { tick.bid = 0; tick.ask = 0; }
      body += "WATCH=" + name + "|" + DoubleToString(tick.bid, digits) + "|" +
           DoubleToString(tick.ask, digits) + "|" + DoubleToString(SymbolInfoDouble(name, SYMBOL_TRADE_CONTRACT_SIZE), 8) + "|" +
           DoubleToString(SymbolInfoDouble(name, SYMBOL_VOLUME_MIN), 8) + "|" +
           DoubleToString(SymbolInfoDouble(name, SYMBOL_VOLUME_STEP), 8) + "|" +
           DoubleToString(SymbolInfoDouble(name, SYMBOL_VOLUME_MAX), 8) + "|" +
           (string)digits + "|" + (string)SymbolInfoInteger(name, SYMBOL_TRADE_MODE) + "|" +
           (string)(long)MathMax(0, TimeTradeServer() - tick.time) + "\n";
   }

   body += "POSITIONS=" + (string)PositionsTotal() + "\n";
   for(int j = PositionsTotal()-1; j >= 0; j--)
   {
      string name = PositionGetSymbol(j);
      if(name == "" || StringFind(name, "|") >= 0) continue;
      int digits = DigitsOf(name);
      string side = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY) ? "BUY" : "SELL";
      body += "HOLD=" + name + "|" + (string)PositionGetInteger(POSITION_TICKET) + "|" +
              side + "|" +
              DoubleToString(PositionGetDouble(POSITION_VOLUME), 8) + "|" +
              DoubleToString(PositionGetDouble(POSITION_PRICE_OPEN), digits) + "|" +
              DoubleToString(PositionGetDouble(POSITION_SL), digits) + "|" +
              DoubleToString(PositionGetDouble(POSITION_TP), digits) + "|" +
              DoubleToString(PositionGetDouble(POSITION_PROFIT), 2) + "|" +
              DoubleToString(SymbolInfoDouble(name, SYMBOL_TRADE_CONTRACT_SIZE), 8) + "\n";
   }
   body += BuildDealHistory();
   body += g_acks;

   // Only stream requested windows so a large watch list fits the sync limit.
   int windows = ArraySize(requestedBars);
   ulong windowStart = GetTickCount64();
   for(int j = 0; j < windows; j++)
   {
      // Resume at the next window when the previous sync hit its budget.
      if(GetTickCount64() - windowStart >= 1500) break;
      barCursor %= windows;
      string name = requestedBars[barCursor];
      barCursor = (barCursor + 1) % windows;
      if(!Watched(name)) continue;
      int digits = DigitsOf(name);
      string window = "";
      MqlRates rates[];
      if(!SeriesInfoInteger(name, Timeframe, SERIES_SYNCHRONIZED))
      {
         // Initiate history download without waiting in CopyRates. Make
         // sure the symbol is actually selected first, then ask for one
         // bar — either can be what starts the background download that
         // flips SERIES_SYNCHRONIZED true for the next sync; Bars() alone
         // does not always trigger it.
         SymbolSelect(name, true);
         MqlRates warm[];
         CopyRates(name, Timeframe, 0, 1, warm);
         Bars(name, Timeframe);
         if(DiagShouldPrint(name))
            Print("ApexBridge: ", name, " not SERIES_SYNCHRONIZED yet — "
                  "requested its history, no candles sent this sync");
         continue;
      }
      int n = CopyRates(name, Timeframe, 0, CandleCount, rates);
      if(n <= 0)
      {
         if(DiagShouldPrint(name))
            Print("ApexBridge: CopyRates(", name, ") returned ", n,
                  " GetLastError=", GetLastError());
         continue;
      }
      // CopyRates fills rates[] as a timeseries (index 0 = the newest bar).
      // The backend's sync validator requires BAR= lines oldest-to-newest
      // per symbol (it discards the whole window otherwise, since it must
      // tell a genuinely out-of-order/corrupt window from a good one) —
      // force chronological order so index 0 really is the oldest bar.
      ArraySetAsSeries(rates, false);
      for(int i = 0; i < n; i++)
      {
         window += "BAR=" + name + "|" + (string)(long)rates[i].time + "|" +
                 DoubleToString(rates[i].open,  digits) + "|" +
                 DoubleToString(rates[i].high,  digits) + "|" +
                 DoubleToString(rates[i].low,   digits) + "|" +
                 DoubleToString(rates[i].close, digits) + "|" +
                 (string)rates[i].tick_volume + "\n";
      }
      if(DiagShouldPrint(name))
         Print("ApexBridge: ", name, " sent ", n, " bar(s) first=",
               (long)rates[0].time, " last=", (long)rates[n-1].time);
      if(StringLen(body) + StringLen(window) > 950000)
      {
         if(j > 0) barCursor = (barCursor + windows - 1) % windows;
         break;
      }
      body += window;
   }

   char data[], result[];
   string headers;
   int bytes = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8);
   if(bytes <= 1) return;
   if(bytes > 1000001)
   {
      ArrayResize(requestedBars, 0);
      if(retryDelay == 2) Print("ApexBridge: snapshot too large. Reduce Market Watch or CandleCount.");
      return;
   }
   ArrayResize(data, bytes-1); // exclude the UTF-8 terminator

   ResetLastError();
   int status = WebRequest("POST", BotURL + "/api/mt/sync",
                           "Content-Type: text/plain\r\n", 10000,
                           data, result, headers);
   string resp = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   if(status != 200 || StringFind(resp, "OK\n") != 0)
   {
      string errBody = resp;
      if(status == 429 && StringFind(errBody, "ERR=rate_limited|") == 0)
      {
         int waitSeconds = (int)MathMin(60, MathMax(retryDelay, StringToInteger(StringSubstr(errBody, 17))));
         nextAttempt = GetTickCount64() + (ulong)waitSeconds * 1000;
      }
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
                  "ApexBridge.mq5 (2.21 recommended) and reattach it.");
         return;
      }
      bool sessionConflict = StringFind(errBody, "ERR=session_conflict") == 0;
      bool needsReconciliation = StringFind(errBody, "ERR=session_reconciliation_required") == 0;
      if(needsReconciliation && status == 409)
      {
         string rows[];
         int count = StringSplit(errBody, '\n', rows);
         recovery = "";
         for(int r = 1; r < count && recovery == ""; r++)
            if(StringFind(rows[r], "RECOVER=") == 0)
               recovery = ReadReceipt(StringSubstr(rows[r], 8), true);
      }
      if(sessionConflict || needsReconciliation)
      {
         g_installBlocked++;
         if(g_installBlocked == 1 || g_installBlocked % 30 == 0)
            Print(sessionConflict ?
                  "ApexBridge: session_conflict — another EA session holds this installation." :
                  "ApexBridge: session_reconciliation_required — resolve the previous delivery.");
         return;
      }
      if(StringFind(errBody, "ERR=MT5_ACCOUNT_REFUSED") == 0 ||
         StringFind(errBody, "ERR=rotate_required") == 0)
      {
         g_installBlocked++;
         if(g_installBlocked == 1 || g_installBlocked % 30 == 0)
            Print(StringFind(errBody, "ERR=rotate_required") == 0 ?
                  "ApexBridge: drain the legacy queue, then regenerate the secret." :
                  "ApexBridge: MT5_ACCOUNT_REFUSED — select the activated DEMO account.");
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
   recovery = "";
   retryDelay = 0;
   nextAttempt = 0;
   string lines[];
   ArrayResize(requestedBars, 0);
   g_openHalted = true; // until this reply says otherwise
   g_lockBusy = false;
   int k = StringSplit(resp, '\n', lines);
   for(int i = 0; i < k; i++)
   {
      if(StringFind(lines[i], "BARS=") == 0)
      {
         int n = ArraySize(requestedBars);
         if(ArrayResize(requestedBars, n+1) > n)
            requestedBars[n] = StringSubstr(lines[i], 5);
      }
      else if(StringFind(lines[i], "HALTED=") == 0)
         g_openHalted = (lines[i] != "HALTED=0");
      else if(StringFind(lines[i], "CMD=") == 0)
      {
         // Two charts in the same terminal share the installation. Only
         // one may check the command journal and submit an order at a time.
         // Without the lock nothing is acknowledged, so the server sends the
         // command again on the next sync until it expires.
         if(TakeExecutionLock())
         {
            HandleCommand(StringSubstr(lines[i], 4));
            ReleaseExecutionLock();
         }
      }
      else if(StringFind(lines[i], "CHECK=") == 0)
      {
         string id = StringSubstr(lines[i], 6);
         // Resolved under the SAME terminal-wide lock HandleCommand() uses
         // for CMD=, not read freely — Codex round 6: CHECK= used to read
         // the Handled/in-flight marks without any lock, so it could run
         // on ANOTHER chart in the exact window between this chart
         // deciding to execute a command and actually calling
         // ReserveCommand() for it, and answer NOT_SEEN for an id that was
         // a few instructions away from being reserved. Serializing both
         // under GV_EXECUTION_LOCK makes that window impossible: either
         // HandleCommand() for this id has the lock (CHECK= waits, and by
         // the time it gets the lock the id is Handled or in-flight), or
         // CHECK= has it first (and HandleCommand() for a same-moment
         // CMD= of this id waits behind it instead).
         if(TakeExecutionLock())
         {
            if(AlreadyHandled(id))
            {
               string saved = ReadReceipt(id, false);
               g_acks += (saved != "" ? saved : "ACK=" + id + "|DUPLICATE|0\n");
            }
            // GlobalVariable state is TERMINAL-wide, not per-chart, so
            // this answers for every EA instance sharing this
            // installation, not just the one replying: if neither the
            // "done" journal nor the in-flight reservation has this id,
            // NOTHING in this terminal ever received or started it — an
            // authoritative, explicit confirmation the server may safely
            // treat as terminal (see reconcile()'s NOT_SEEN handling). If
            // it IS in-flight (reserved, outcome unknown — a crash
            // between submission and ack), stay silent rather than guess;
            // the server keeps it queued until this resolves one way or
            // the other.
            else if(!GlobalVariableCheck(GV_IN_FLIGHT + id))
            {
               // Tombstoned BEFORE the ack is queued, still inside the
               // lock: a CMD= for this SAME id arriving later (a resend,
               // a reordered/delayed response, or the server simply not
               // having processed our NOT_SEEN yet) must never execute
               // once we have told the server we never saw it — see
               // HandleCommand()'s own tombstone check. Only actually
               // SAY NOT_SEEN once Tombstone() confirms the write stuck;
               // otherwise stay silent rather than tell the server
               // something this terminal cannot currently back up — the
               // next sync's CHECK= tries again.
               if(Tombstone(id))
                  g_acks += "ACK=" + id + "|NOT_SEEN|0\n";
            }
            ReleaseExecutionLock();
         }
         // else: the lock is held by an execution in progress right now.
         // Stay silent rather than block or guess — the next sync asks
         // again, by which point this id will be Handled, in-flight, or
         // still neither.
      }
   }
}

//+------------------------------------------------------------------+
//| One command at a time in this terminal. The lock holds the time   |
//| it was taken: an EA that stops in the middle of a command never   |
//| releases it, and no chart could execute anything until MetaTrader |
//| restarts. A lock older than any trade request is taken over. The  |
//| stopped command stays reserved (GV_IN_FLIGHT) and is not repeated.|
//+------------------------------------------------------------------+
bool TakeExecutionLock()
{
   // Wait up to two seconds, once per reply.
   int attempts = g_lockBusy ? 1 : 20;
   for(int attempt = 0; attempt < attempts; attempt++)
   {
      double now = (double)TimeLocal();
      if(GlobalVariableSetOnCondition(GV_EXECUTION_LOCK, now, 0))
      {
         g_lockValue = now;
         return true;
      }
      double held = GlobalVariableGet(GV_EXECUTION_LOCK);
      if(held > 0 && MathAbs(now - held) > LOCK_STALE_SECONDS &&
         GlobalVariableSetOnCondition(GV_EXECUTION_LOCK, now, held))
      {
         Print("ApexBridge: freed a command lock left by an EA that stopped.");
         g_lockValue = now;
         return true;
      }
      Sleep(100);
   }
   g_lockBusy = true;
   Print("ApexBridge: another chart is executing a command. This one is retried on the next sync.");
   return false;
}

void ReleaseExecutionLock()
{
   GlobalVariableSetOnCondition(GV_EXECUTION_LOCK, 0, g_lockValue);
   g_lockValue = 0;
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
//| Hedging accounts can hold several positions on one symbol.        |
//+------------------------------------------------------------------+
string MarginModeString()
{
   long mode = AccountInfoInteger(ACCOUNT_MARGIN_MODE);
   if(mode == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING) return("HEDGING");
   if(mode == ACCOUNT_MARGIN_MODE_RETAIL_NETTING) return("NETTING");
   if(mode == ACCOUNT_MARGIN_MODE_EXCHANGE)       return("EXCHANGE");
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
   return (int)d;
}

//+------------------------------------------------------------------+
//| Closed-trade history for the last HistoryDays, one DEAL= line per |
//| closed position. Sent in full on every sync — the bridge server   |
//| replaces its cached copy each time rather than tracking deltas,   |
//| so a missed sync or a restarted server loses nothing: the next    |
//| successful sync repopulates it, same as bid/ask/balance/position. |
//+------------------------------------------------------------------+
struct HistoryDealRef
{
   ulong ticket;
   long timeMsc;
};

struct OpenDealBalance
{
   long positionId;
   double lots;
   double commission;
   double price;
   long openedAt;
};

double AllocateCloseCommission(bool reversal, double lots, double commission,
                               double &remainingLots, double &remainingCommission,
                               double &closedLots)
{
   closedLots = reversal ? MathMin(lots, remainingLots) : lots;
   double consumed = MathMin(closedLots, remainingLots);
   double opening = remainingLots > 0 ? remainingCommission * consumed / remainingLots : 0;
   double exitCommission = commission * closedLots / lots;
   remainingLots -= consumed;
   remainingCommission -= opening;
   if(remainingLots < 1e-8)
   {
      remainingLots = 0;
      remainingCommission = 0;
   }
   if(reversal && lots > closedLots)
   {
      remainingLots = lots - closedLots;
      remainingCommission = commission - exitCommission;
   }
   return opening + exitCommission;
}

string BuildDealHistory()
{
   datetime now = TimeCurrent();
   datetime from = now - HistoryDays * 86400;
   // Seed the balances with opening and partial-close deals before the
   // report window. Only closing rows in the window go over the wire.
   if(!HistorySelect(0, now)) return("");

   int total = HistoryDealsTotal();
   HistoryDealRef deals[];
   if(ArrayResize(deals, total) != total) return("");
   int count = 0;
   for(int i = 0; i < total; i++)
   {
      ulong ticket = HistoryDealGetTicket(i);
      if(ticket == 0) continue;
      long type = HistoryDealGetInteger(ticket, DEAL_TYPE);
      if(type != DEAL_TYPE_BUY && type != DEAL_TYPE_SELL) continue;
      long msc = HistoryDealGetInteger(ticket, DEAL_TIME_MSC);
      // The history list is normally chronological. Resolve timestamp
      // ties by deal ticket so same-second fills are applied in order.
      int j = count;
      while(j > 0 && (deals[j-1].timeMsc > msc ||
            (deals[j-1].timeMsc == msc && deals[j-1].ticket > ticket)))
      {
         deals[j] = deals[j-1];
         j--;
      }
      deals[j].ticket = ticket;
      deals[j].timeMsc = msc;
      count++;
   }

   OpenDealBalance balances[];
   string out = "";
   for(int i = 0; i < count; i++)
   {
      ulong ticket = deals[i].ticket;
      long entry = HistoryDealGetInteger(ticket, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_IN && entry != DEAL_ENTRY_OUT &&
         entry != DEAL_ENTRY_OUT_BY && entry != DEAL_ENTRY_INOUT) continue;
      long posId = HistoryDealGetInteger(ticket, DEAL_POSITION_ID);
      long ts = HistoryDealGetInteger(ticket, DEAL_TIME);
      double lots = HistoryDealGetDouble(ticket, DEAL_VOLUME);
      if(posId <= 0 || lots <= 0) continue;
      double price = HistoryDealGetDouble(ticket, DEAL_PRICE);
      double commission = HistoryDealGetDouble(ticket, DEAL_COMMISSION);

      int size = ArraySize(balances);
      int index = 0;
      while(index < size && balances[index].positionId != posId) index++;
      if(index == size)
      {
         if(ArrayResize(balances, size + 1, 128) != size + 1) return("");
         balances[index].positionId = posId;
         balances[index].lots = 0;
         balances[index].commission = 0;
         balances[index].price = 0;
         balances[index].openedAt = 0;
      }
      OpenDealBalance balance = balances[index];

      if(entry == DEAL_ENTRY_IN)
      {
         if(balance.lots <= 0) balance.openedAt = ts;
         balance.price = (balance.price * balance.lots + price * lots) /
                         (balance.lots + lots);
         balance.lots += lots;
         balance.commission += commission;
      }
      else
      {
         bool reversal = (entry == DEAL_ENTRY_INOUT);
         double closedLots = 0;
         double reportedCommission = AllocateCloseCommission(
            reversal, lots, commission, balance.lots, balance.commission, closedLots);
         if(ts >= from && closedLots > 0)
         {
            string symbol = HistoryDealGetString(ticket, DEAL_SYMBOL);
            int digits = DigitsOf(symbol);
            long type = HistoryDealGetInteger(ticket, DEAL_TYPE);
            string side = (type == DEAL_TYPE_SELL) ? "BUY" : "SELL";
            string openPrice = balance.openedAt > 0 ? DoubleToString(balance.price, digits) : "";
            string openTime = balance.openedAt > 0 ? (string)balance.openedAt : "";
            out += "DEAL=" + (string)posId + "|" + symbol + "|" + side + "|" +
                   DoubleToString(closedLots, 8) + "|" + openPrice + "|" +
                   DoubleToString(price, digits) + "|" +
                   DoubleToString(HistoryDealGetDouble(ticket, DEAL_PROFIT), 2) + "|" +
                   openTime + "|" + (string)ts + "|" +
                   DoubleToString(HistoryDealGetDouble(ticket, DEAL_SWAP), 2) + "|" +
                   DoubleToString(reportedCommission, 8) + "\n";
         }
         if(reversal && lots > closedLots)
         {
            balance.price = price;
            balance.openedAt = ts;
         }
      }
      if(balance.lots > 0)
         balances[index] = balance;
      else
      {
         // Only open positions need balances. Compact after a full close.
         balances[index] = balances[ArraySize(balances) - 1];
         ArrayResize(balances, ArraySize(balances) - 1, 128);
      }
   }
   return out;
}

//+------------------------------------------------------------------+
//| High-impact calendar events for this symbol's two currency legs, |
//| within ±NewsWindowHours, as one NEWS= line — see mt5_bridge.py's |
//| parser and apex.news.from_mt5_events(). Purely additive: an      |
//| older server that has never heard of NEWS= simply ignores an     |
//| unrecognised field, exactly like every prior wire addition here. |
//| Pending merge note: this and the MODIFY command (PR #243, EA     |
//| v2.17) were developed on separate branches from the same v2.16   |
//| base. Whichever merges second must bump #property version to    |
//| "2.18" and carry BOTH additions — do not let one silently        |
//| overwrite the other's wire field.                                |
//+------------------------------------------------------------------+
string BuildNewsEvents()
{
   // The backend filters the account calendar by each requested pair.
   datetime now  = TimeTradeServer();
   datetime from = now - NewsWindowHours * 3600;
   datetime to   = now + NewsWindowHours * 3600;

   MqlCalendarValue values[];
   // <= 0 covers both "no high-impact events in the window" (0, a real
   // answer — still sends "NEWS=" below so the server knows this EA
   // DID check) and "the terminal has no calendar data at all for this
   // broker" (-1 on error). Those two cases are deliberately told apart
   // server-side by whether this whole function is called every tick,
   // not by this return value — see mt5_bridge.py's NEWS= parsing.
   int total = CalendarValueHistory(values, from, to);
   if(total < 0) return("");

   string out2 = "";
   int sent = 0;
   for(int i = 0; i < total && sent < NewsMaxEvents; i++)
   {
      MqlCalendarEvent ev;
      if(!CalendarEventById(values[i].event_id, ev)) continue;
      if(ev.importance != CALENDAR_IMPORTANCE_HIGH) continue;
      MqlCalendarCountry country;
      if(!CalendarCountryById(ev.country_id, country)) continue;
      string ccy = country.currency;
      if(ccy == "") continue;
      double mins = (double)(values[i].time - now) / 60.0;
      if(sent > 0) out2 += ";";
      out2 += ccy + "|high|" + DoubleToString(mins, 1);
      sent++;
   }
   return("NEWS=" + out2 + "\n");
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
// A terminal-wide tombstone for an id this terminal has told the server
// NOT_SEEN for. Distinct from GV_PREFIX ("executed, outcome known") —
// NOT_SEEN means the OPPOSITE, that nothing here ever ran it — but it
// must be just as permanent a block on ever running it LATER: once the
// server has been told NOT_SEEN, it drops the command from its queue, so
// a CMD= for this id arriving afterwards (a resend, a delayed/reordered
// response, or the server simply racing its own drop) is for an id
// nobody is tracking anymore. See HandleCommand()'s tombstone check.
#define GV_TOMBSTONE "ApexBridgeNotSeen_"

bool AlreadyHandled(string idStr)
{
   return(GlobalVariableCheck(GV_PREFIX + idStr));
}

void MarkHandled(string idStr)
{
   GlobalVariableSet(GV_PREFIX + idStr, (double)TimeCurrent());
   PruneOldHandled();
}

bool IsTombstoned(string idStr)
{
   return(GlobalVariableCheck(GV_TOMBSTONE + idStr));
}

// Returns true only if the tombstone is CONFIRMED saved — Codex round 7's
// note: GlobalVariableSet's own return (0 means failure, per the MQL5
// docs) was ignored, so a failed write could let NOT_SEEN be sent without
// the tombstone actually in place, leaving nothing to stop a later
// resent/reordered CMD= for the same id from executing after all. Checked
// two ways — the write's own return code, then an independent read-back —
// because either one failing means the terminal cannot currently prove
// the tombstone exists.
bool Tombstone(string idStr)
{
   bool wrote = GlobalVariableSet(GV_TOMBSTONE + idStr, (double)TimeCurrent()) != 0;
   GlobalVariablesFlush();
   bool confirmed = wrote && GlobalVariableCheck(GV_TOMBSTONE + idStr);
   if(confirmed)
      PruneOldHandled();
   return confirmed;
}

//+------------------------------------------------------------------+
//| Housekeeping: drop handled-command AND tombstone markers older     |
//| than GV_TTL_S so this terminal's global-variable list does not     |
//| grow without bound over months of live trading. Walked backwards   |
//| because deleting by index shifts everything after it forward.      |
//+------------------------------------------------------------------+
void PruneOldHandled()
{
   datetime now = TimeCurrent();
   int total = GlobalVariablesTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      string name = GlobalVariableName(i);
      if(StringFind(name, GV_PREFIX) != 0 && StringFind(name, GV_TOMBSTONE) != 0)
         continue;
      datetime ts = (datetime)GlobalVariableGet(name);
      if(now - ts > GV_TTL_S)
      {
         if(StringFind(name, GV_PREFIX) == 0)
            FileDelete(ReceiptPath(StringSubstr(name, StringLen(GV_PREFIX))));
         GlobalVariableDel(name);
      }
   }
}

//+------------------------------------------------------------------+
//| Execute a command bound to a DEMO login, expiry and symbol/ticket |
//+------------------------------------------------------------------+
bool IsCommandAccount(string login, string server)
{
   // Login alone is not enough: the same login number can exist on a
   // DIFFERENT demo server within this same installation (a broker server
   // change, or a second demo account that happens to share a login).
   // Checked here, immediately before execution, not just at the server
   // when the command was built — the account attached to this chart can
   // change in the window a command sits queued.
   return AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO &&
          login == (string)AccountInfoInteger(ACCOUNT_LOGIN) &&
          server == AccountInfoString(ACCOUNT_SERVER);
}

void AckCommand(string id, string status, double price = 0, ulong deal = 0)
{
   string ack = id + "|" + status + "|" + DoubleToString(price, 8);
   if(deal > 0) ack += "|" + (string)deal;
   int h = FileOpen(ReceiptPath(id), FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(h != INVALID_HANDLE)
   {
      FileWriteString(h, g_sessionId + "\r\n" + ack + "\r\nEND\r\n");
      FileFlush(h);
      FileClose(h);
   }
   else Print("ApexBridge: could not save receipt for ", id);
   MarkHandled(id);
   GlobalVariablesFlush();
   if(AlreadyHandled(id))
      GlobalVariableDel(GV_IN_FLIGHT + id);
   g_acks += "ACK=" + ack + "\n";
}

//+------------------------------------------------------------------+
//| For acks that mean "not this chart — try another one", never a    |
//| terminal outcome: WRONG_SYMBOL and WRONG_POSITION. Must NOT call  |
//| MarkHandled(), unlike AckCommand() above — writing to the shared  |
//| "done" journal here would make AlreadyHandled(id) true for every  |
//| EA instance in this terminal, so the CORRECT chart's own later    |
//| delivery of this same id would see it as already-handled and      |
//| answer DUPLICATE instead of executing it, and the command would   |
//| be lost for good. Found in Codex's round-5 review. These fire     |
//| before ReserveCommand() ever runs, so there is no in-flight        |
//| reservation to clean up either.                                   |
//+------------------------------------------------------------------+
void AckRedeliverable(string id, string status)
{
   g_acks += "ACK=" + id + "|" + status + "|0\n";
}

bool ReserveCommand(string id)
{
   if(GlobalVariableSet(GV_IN_FLIGHT + id, (double)TimeCurrent()) == 0)
   {
      AckCommand(id, "REJECTED");
      return false;
   }
   // Crash between submission and ACK must never cause a replay.
   GlobalVariablesFlush();
   return true;
}

void HandleCommand(string cmd)
{
   string p[];
   int n = StringSplit(cmd, '|', p);
   if(n < 2) return;
   string id = p[0], action = p[1];

   if(IsTombstoned(id))
   {
      // This terminal already told the server NOT_SEEN for this id — the
      // server has dropped it from its queue. Whatever delivered THIS
      // CMD= (a resend, network reordering, a race with the CHECK= that
      // tombstoned it), executing it now would place an order nobody is
      // tracking on either side. Re-ack NOT_SEEN rather than silently
      // dropping it, so a server that somehow still has it queued learns
      // the same thing again.
      g_acks += "ACK=" + id + "|NOT_SEEN|0\n";
      return;
   }

   if(AlreadyHandled(id))
   {
      string saved = ReadReceipt(id, false);
      g_acks += (saved != "" ? saved : "ACK=" + id + "|DUPLICATE|0\n");
      return;
   }

   if(GlobalVariableCheck(GV_IN_FLIGHT + id))
   {
      g_acks += "ACK=" + id + "|UNCERTAIN|0\n";
      return;
   }

   // v2.14's SERVER field adds one to each shape's field count:
   // id|OPEN|side|lots|sl|tp|symbol|login|server|expiresAt (n==10),
   // id|CLOSE|ticket|login|server|expiresAt (n==6), and (v2.17)
   // id|MODIFY|ticket|sl|tp|login|server|expiresAt (n==8).
   bool open = (action == "OPEN" && n == 10);
   bool close = (action == "CLOSE" && n == 6);
   bool modify = (action == "MODIFY" && n == 8);
   if(!open && !close && !modify)
   {
      AckCommand(id, "MT5_ACCOUNT_REFUSED");
      return;
   }

   string login = p[n-3];
   string server = p[n-2];
   datetime expiresAt = (datetime)StringToInteger(p[n-1]);
   if(TimeGMT() > expiresAt)
   {
      AckCommand(id, "EXPIRED");
      return;
   }

   bool ok;
   if(open)
   {
      if(g_openHalted)
      {
         AckCommand(id, "REJECTED");
         Print("ApexBridge: OPEN ", id, " refused, the account is halted by its risk limits.");
         return;
      }
      MqlTick currentTick = {};
      if(!Watched(p[6]) || !FreshTick(p[6], currentTick))
      {
         AckRedeliverable(id, "WRONG_SYMBOL");
         return;
      }
      long mode = SymbolInfoInteger(p[6], SYMBOL_TRADE_MODE);
      if((p[2] != "BUY" && p[2] != "SELL") || mode == SYMBOL_TRADE_MODE_CLOSEONLY ||
         (mode == SYMBOL_TRADE_MODE_LONGONLY && p[2] != "BUY") ||
         (mode == SYMBOL_TRADE_MODE_SHORTONLY && p[2] != "SELL"))
      {
         AckCommand(id, "REJECTED");
         return;
      }
      double lots = NormalizeLots(p[6], StringToDouble(p[3]));
      double sl = StringToDouble(p[4]);
      double tp = StringToDouble(p[5]);
      if(!ReserveCommand(id)) return;
      if(!IsCommandAccount(login, server))
      {
         AckCommand(id, "MT5_ACCOUNT_REFUSED");
         return;
      }
      if(lots <= 0 || lots != StringToDouble(p[3]))
      {
         AckCommand(id, "INVALID_VOLUME");
         Print("ApexBridge: OPEN ", id, " refused: ", p[3], " lots of ", p[6],
               " is not allowed. Minimum ", SymbolInfoDouble(p[6], SYMBOL_VOLUME_MIN),
               ", step ", SymbolInfoDouble(p[6], SYMBOL_VOLUME_STEP),
               ", maximum ", SymbolInfoDouble(p[6], SYMBOL_VOLUME_MAX), ".");
         return;
      }
      trade.SetTypeFillingBySymbol(p[6]);
      if(p[2] == "BUY")
         ok = trade.Buy(lots, p[6], 0.0, sl, tp, "ApexBot");
      else
         ok = trade.Sell(lots, p[6], 0.0, sl, tp, "ApexBot");
   }
   else if(close)
   {
      ulong ticket = (ulong)StringToInteger(p[2]);
      if(ticket == 0 || !PositionSelectByTicket(ticket) ||
         !Watched(PositionGetString(POSITION_SYMBOL)))
      {
         AckRedeliverable(id, "WRONG_POSITION");
         return;
      }
      if(!ReserveCommand(id)) return;
      if(!IsCommandAccount(login, server))
      {
         AckCommand(id, "MT5_ACCOUNT_REFUSED");
         return;
      }
      trade.SetTypeFillingBySymbol(PositionGetString(POSITION_SYMBOL));
      ok = trade.PositionClose(ticket);
   }
   else // MODIFY shares the exact ticket check with CLOSE.
   {
      ulong ticket = (ulong)StringToInteger(p[2]);
      if(ticket == 0 || !PositionSelectByTicket(ticket) ||
         !Watched(PositionGetString(POSITION_SYMBOL)))
      {
         AckRedeliverable(id, "WRONG_POSITION");
         return;
      }
      if(!ReserveCommand(id)) return;
      if(!IsCommandAccount(login, server))
      {
         AckCommand(id, "MT5_ACCOUNT_REFUSED");
         return;
      }
      double sl = StringToDouble(p[3]);
      double tp = StringToDouble(p[4]);
      ok = trade.PositionModify(ticket, sl, tp);
   }
   uint code = trade.ResultRetcode();
   bool done = ok && (code == TRADE_RETCODE_DONE || code == TRADE_RETCODE_DONE_PARTIAL);
   if(code == TRADE_RETCODE_TIMEOUT || code == TRADE_RETCODE_PLACED ||
      code == TRADE_RETCODE_CONNECTION)
   {
      // The broker may still complete the request. Retain the reservation
      // and report uncertainty rather than acknowledge it as rejected.
      g_acks += "ACK=" + id + "|UNCERTAIN|0\n";
      return;
   }
   string status;
   if(modify)
      status = done ? "MODIFIED" : "REJECTED";
   else
   {
      status = done ? (open ? "FILLED" : "CLOSED") : "REJECTED";
      if(done && code == TRADE_RETCODE_DONE_PARTIAL) status = "PARTIAL";
   }
   AckCommand(id, status, trade.ResultPrice(), trade.ResultDeal());
   Print("ApexBridge: ", action, " ", id, " ", status, " (", code, ")");
}

//+------------------------------------------------------------------+
//| Clamp lots to the broker's min/step/max                          |
//+------------------------------------------------------------------+
double NormalizeLots(string name, double lots)
{
   double minLot = SymbolInfoDouble(name, SYMBOL_VOLUME_MIN);
   double maxLot = SymbolInfoDouble(name, SYMBOL_VOLUME_MAX);
   double step   = SymbolInfoDouble(name, SYMBOL_VOLUME_STEP);
   if(!MathIsValidNumber(lots) || step <= 0 || minLot <= 0 || lots < minLot || lots > maxLot)
      return 0;
   // Work on the same eight-decimal grid as SPEC. Reject any upward drift.
   long grid = (long)MathRound(step * 1e8);
   if(grid <= 0) return 0;
   long volume = (long)MathRound(MathMin(lots, maxLot) * 1e8);
   double result = (volume / grid * grid) / 1e8;
   return (result >= minLot && result <= lots) ? result : 0;
}
//+------------------------------------------------------------------+
