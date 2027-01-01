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
// v2.29 adds the Apex4Traders chart theme and status panel (ApexTheme and
// ApexPanel inputs). Drawing only: nothing about syncing or commands changed.
// The chart's own look is put back when the EA is removed.
#property version   "2.29"
#property strict

#include <Trade/Trade.mqh>
#include <Canvas/Canvas.mqh>

input string BotURL      = "https://apex4traders-api.onrender.com"; // Bot URL (no trailing slash)
input string InstallStorageSlot = "";  // Optional portable slot for one installation
input string Secret      = "";                                // Bridge secret from Apex4Traders
input int    SyncSeconds = 10;                                // Sync interval (seconds)
input int    CandleCount = 210;                               // Candles sent to the bot
input ENUM_TIMEFRAMES Timeframe = PERIOD_M5;                  // Must match bot TIMEFRAME
input int    HistoryDays = 30;                                // Closed-trade history window sent each sync
input int    NewsWindowHours = 4;                             // ±hours of high-impact calendar events reported
input int    NewsMaxEvents   = 20;                            // Cap on NEWS= events per sync (bounded payload)
input bool   ApexTheme = true;                                // Apex4Traders chart theme (restored on removal)
input bool   ApexPanel = true;                                // Apex4Traders status panel on the chart

CTrade  trade;
string  g_acks = "";        // ACK lines queued for the next sync
int     g_failures = 0;
string  g_sessionId = "";   // volatile per attachment, never shared by a portable slot
string  g_installId = "";   // this terminal's own id, set once in OnInit
int     g_installBlocked = 0;  // count of consecutive ERR=install_mismatch replies
bool    g_lockBusy = false;    // the lock was not free during this reply
double  g_lockValue = 0;       // the time this EA took the execution lock
bool    g_openHalted = true;   // OPEN is refused until a reply says HALTED=0
bool    OpensPaused() { return g_openHalted; } // for the panel, which only shows it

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
   StartLook();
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
   StopLook();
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
   SyncWithServer();
   DrawLook();
}

void OnTick()
{
   DrawLook();
}

void OnChartEvent(const int id, const long &lparam, const double &dparam, const string &sparam)
{
   if(id == CHARTEVENT_CHART_CHANGE) DrawLook();
}

void SyncWithServer()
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
   body += "EA_VERSION=2.29\nBROKER_TIME=" + (string)brokerTime + "\n";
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
      g_syncIssue = SyncIssue(status, errBody);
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
   g_syncIssue = "";
   g_lastSync = GetTickCount64();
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

//+------------------------------------------------------------------+
//| Apex4Traders look: chart theme and status panel.                 |
//| Reads the chart, the account and the last sync. It never sends   |
//| an order and never touches objects it did not create.            |
//+------------------------------------------------------------------+
#define LOOK_PREFIX   "ApexBridgeLook_"
#define LOOK_BACK     "ApexBridgeLook_back"
#define LOOK_PANEL    "ApexBridgeLook_panel"
#define LOOK_SAVED    "ApexBridgeLook_saved_"
#define LOOK_FONT     "Segoe UI"
#define LOOK_INK      0xF7F6F2
#define LOOK_MUTED    0xA49FC0
#define LOOK_GREEN    0x4BE08F
#define LOOK_RED      0xFF8F76
#define LOOK_AMBER    0xFFC46B
#define LOOK_FAST_EMA 9
#define LOOK_SLOW_EMA 26
#define LOOK_FAST_RGB 0xC4B5FF
#define LOOK_SLOW_RGB 0x4A80FF

string  g_syncIssue = "Connecting";  // shown in the panel; empty after a good sync
ulong   g_lastSync = 0;              // GetTickCount64() of the last good sync
CCanvas g_panel;
bool    g_panelReady = false;
uint    g_glow[];                    // the background without lines, kept between redraws
uint    g_back[];                    // the background as shown
int     g_backW = 0, g_backH = 0;
string  g_backKey = "", g_panelKey = "";
long    g_chartOld[];                // the chart's own values, by LOOK_PROPS index
bool    g_chartChanged[];

// What the theme changes. The old values are kept in hidden objects on the
// chart, so they survive a terminal that closed without calling OnDeinit.
ENUM_CHART_PROPERTY_INTEGER LOOK_PROPS[] = {
   CHART_COLOR_BACKGROUND, CHART_COLOR_FOREGROUND, CHART_COLOR_GRID,
   CHART_COLOR_CHART_UP, CHART_COLOR_CHART_DOWN, CHART_COLOR_CANDLE_BULL,
   CHART_COLOR_CANDLE_BEAR, CHART_COLOR_CHART_LINE, CHART_COLOR_BID,
   CHART_COLOR_ASK, CHART_COLOR_STOP_LEVEL, CHART_SHOW_GRID,
   CHART_MODE, CHART_FOREGROUND, CHART_SHIFT
};
long LOOK_VALUES[] = {
   C'8,7,14', C'176,168,214', C'38,34,62',
   C'222,215,255', C'132,108,240', C'222,215,255',
   C'104,80,214', C'222,215,255', C'120,110,170',
   C'120,110,170', C'255,143,118', false,
   CHART_CANDLES, false, true
};

// The official logo, 294x40, one hex digit of opacity per pixel.
const string LOOK_LOGO[] = {
   "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "000000000000000003656666666562000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "00000000000000001DFFFFFFFFFFF8000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "00000000000000005FFFFFFFFFFFF9000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "0000000000000000BFFFFFFFFFFFFA000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "0000000000000003FFFFFFEEFFFFFC000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "0000000000000009FFFFFE2BFFFFFD000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "000000000000001EFFFFFA0AFFFFFE100000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "000000000000007FFFFFF408FFFFFF200222222222200000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "00000000000000CFFFFFC007FFFFFF404EFFFFFFFFA00000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "00000000000005FFFFFF6006FFFFFF51DFFFFFFFFF800000000000000000000000000000000000000000000000000000000004555300000000355555554310000015555555555555145554000000004555300000000004552035455555555555511555555442000000000000155400000000155555544200000000025555555555551025555554420000000001589973000000",
   "0000000000000AFFFFFE1004FFFFFF69FFFFFFFFFF60000000000000000000000000000000000000000000000000000000002EFFFE10000000AFFFFFFFFFEA30004FFFFFFFFFFFFF25FFFF30000004FFFF40000000005FFF609FFFFFFFFFFFFFF33FFFFFFFFFC600000000006FFF200000003FFFFFFFFED930000008FFFFFFFFFFFF408FFFFFFFFEB50000006DFFFFFFB20000",
   "0000000000003FFFFFF90003FFFFFFDFFFFE7FFFFF40000000000000000000000000000000000000000000000000000000006FFFFF60000000AFFFFFFFFFFFF6004FFFFFFFFFFFFF30AFEFC000000CFEF80000000001DFFF607DCDDDEFFDDDDDD23FFEDDDDEFFFA000000000BFEF700000003FFEDDDDEFFFF9100008FFDDDDDDDDDD307FFEDDDDEFFF700007FFFB9AEFFD2000",
   "0000000000008FFFFFF30002FFFFFFFFFFF42FFFFE2000000000000000000000000000000000000000000000000000000000BFFFFFB0000000AFFFDDDDDFFFFF404FFFECCCCCCCCC202EFFF700006FFFD1000000000AFEEF600000008FF30000004FF7111125CFF800000002FFFFC00000003FF80111237DFFC10008FF3000000000007FF4111126EFF5002FFD40001AFFB000",
   "000000000001EFFFFFB00001EFFFFFFFFF906FFFFD0000000000000000000000000000000000000000000000000000000003FFFFFFE2000000AFFF400013CFFFB04FFFA0000000000006FFFE2001EFFF50000000006FF7EF600000008FF30000004FF60000001DFE10000007FEAFF30000003FF700000001AFFA0008FF3000000000007FF30000004EFB007FF6000000DFF200",
   "000000000006FFFFFF600001DFFFFFFFFC008FFFFB0000000000000000000000000000000000000000000000000000000007FFFCFFF7000000AFFF4000002EFFF14FFFA0000000000000BFFFB009FFFA0000000002EF82FF600000008FF30000004FF700000008FF4000000CFB2EF80000003FF7000000000BFF4008FF3000000000007FF30000000BFE209FF30000007EE400",
   "00000000000CFFFFFD100000CFFFFFFFE200BFFFF9000000000000000000000000000000000000000000000000000000000CFFD3EFFC000000AFFF4000000CFFF33FFFA00000000000002EFFF62FFFE2000000000BFC03FF600000008FF30000004FF600000006FF6000004FF70BFD1000003FF70000000003FFA008FF3000000000007FF300000009FF30AFF3000000111100",
   "00000000004FFFFFF8000000BFFFFFFF5000DFFFF7000000000000000000000000000000000000000000000000000000004FFFA0BFFF300000AFFF4000000BFFF33FFFA000000000000007FFFDCFFF60000000007FF303FF600000008FF30000004FF600000006FF5000009FE206FF5000003FF70000000000DFD108FF3000000000007FF300000009FE207FFB100000000000",
   "0000000000AFFFFFF3000000AFFFFFF80001EFFFF4000000000000000000000000000000000000000000000000000000009FFF506FFF800000AFFF4000002EFFF14FFFA000000000000000CFFFFFFC0000000004FF7003FF600000008FF30000004FF70000000BFF200001DFB002EFA000003FF700000000009FF308FF2000000000007FF40000001DFD102EFFC61000000000",
   "0000000002EFFFFFB00000008FFFFFF40003FFFFF200000000000000000000000000000000000000000000000000000001DFFD102EFFD10000AFFF400002BFFFC04FFFECCCCCCCC30000003FFFFFF3000000001DFB0003FF600000008FF30000004FF60000006FFB000005FF6000AFE100003FF700000000007FF508FF6454444451007FF30000009FF70004DFFFDA51000000",
   "0000000008FFFFFF500000008FFFFFF60005FFFFE100000000000000000000000000000000000000000000000000000005FFF9000AFFF50000AFFFCBCCCEFFFF504FFFFFFFFFFFF400000008FFFF80000000009FE20003FF600000008FF30000004FF955557BFFE200000AFE10005FF600003FF700000000006FF608FFFFFFFFFFF5007FF755568CFFB1000029EFFFFD810000",
   "000000001DFFFFFD10000003EFFFFFF70008FFFFC00000000000000000000000000000000000000000000000000000000AFFF40105FFFA0000AFFFFFFFFFFFF7004FFFFFFFFFFFF40000000CFFFFA000000005FF600003FF600000008FF30000004FFFFFFFFFFB2000002EFA00001EFB00003FF700000000007FF608FFCCCCCCCCC4007FFFFFFFFFF91000000026AEFFFD4000",
   "000000005FFFFFF70000001DFFFFFFF9000AFFFFA00000000000000000000000000000000000000000000000000000002EFFC00000DFFE1000AFFFFFFFFFEB40004FFFB4444444410000007FFFFFF50000002DFB000003FF600000008FF30000004FFCAAADFF800000006FF4000008FF20003FF700000000008FF508FF3000000000007FFBAAAEFF500000000000026DFFE200",
   "00000000BFFFFFF7565565BFFFFFFFFA000CFFFF700000000000000000000000000000000000000000000000000000006FFFD9AAA9DFFF6000AFFF8666642000004FFFA000000000000002EFFFFFFD100000AFD1000002FF500000008FF30000004FF60003FFB0000000CFE5444447FF80003FF70000000000AFF308FF3000000000007FF30006FF8000000000000001AFF900",
   "00000003FFFFFFFFFFFFFFFFFFFFFFFB001EFFFF50000000000000000000000000000000000000000000000000000000BFFFFFFFFFFFFFB000AFFF4000000000004FFFA00000000000000BFFF8CFFF900006FFC888888AFFB89300008FF30000004FF70000AFF5000003FFFFFFFFFFFFC0003FF70000000001DFD108FF3000000000007FF30001DFE2000122100000002EFD00",
   "00000009FFFFFFFFFFFFFFFFFFFFFFFD103FFFFF30000000000000000000000000000000000000000000000000000003FFFFFFFFFFFFFFF200AFFF4000000000004FFFA00000000000005FFFD04FFFF40009FFFFFFFFFFFFFFF600008FF30000004FF600004FFC000008FFDDDDDDDDEFF4003FF70000000005FF9008FF3000000000007FF300007FF90005EE800000000CFD10",
   "0000002EFFFFFFFFFFFFFFFFFFFFFFFE104FFFFE10000000000000000000000000000000000000000000000000000008FFFA6666666BFFF700AFFF4000000000004FFFA0000000000001DFFF5009FFFD1006CBBBBBBBBCFFDBC400008FF30000004FF600000BFF50001DFC100000104FF9003FF7000000002DFF3008FF3000000000007FF300001DFE2003FFC00000000CFD00",
   "0000007FFFFFFFFFFFFFFFFFFFFFFFFFBACFFFFEAAAA700000000000000000000000000000000000000000000000000DFFF300000004FFFC00AFFF4000000000004FFFB2322222220009FFFB0001DFFF80000000000004FF500000008FF30000004FF6000004FFC0004FF7000000000CFD103FF700000004CFF70008FF2000000000007FF3000007FF9000CFF60000005FF900",
   "000000DFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF800000000000000000000000000000000000000000000000004FFFC000000001DFFF40AFFF4000000000004FFFFFFFFFFFFF303FFFF300005FFFF3000000000004FF600000008FF30000004FF6000000BFF5009FE30000000007FF503FF9343457BFFF900008FF5233333333107FF3000001DFE2004FFF821027EFE300",
   "000005FFFFFFEDDDDDDEFFFFFFFFFFFFFFFFFFFFFFFF500000000000000000000000000000000000000000000000009FFF70000000008FFF90AFFF4000000000004FFFFFFFFFFFFF30CFFF8000000AFFFC100000000004FF600000008FF30000004FF70000004FFC01EFB00000000002FFB03FFFFFFFFFFFD6000008FFFFFFFFFFFF307FF30000007FF90006EFFEDDEFFF5000",
   "00000BFFFFFF41111114FFFFFFFFFFFFFFFFFFFFFFFF30000000000000000000000000000000000000000000000001DEEE20000000003EEEC09EEE4000000000004EEEEEEEEEEEEE26EEED10000002DEEE700000000004EE500000007EE30000004EE60000000BEE45EE600000000000AED13EEEEEEEDC9510000008EEEEEEEEEEEE307EE30000001DEE20003AEFFFFEA30000",
   "00003FFFFFFC00000005EEEEEFFFFFFFFEFFFFFEEEEE2000000000000000000000000000000000000000000000000022210000000000012220121200000000000002222222222222012221000000001212200000000000221000000012200000000221000000012211220000000000001220022211211000000000012111111111110012200000000122100000245542000000",
   "00008FFFFFF600000001222216FFFFFF95FFFFE322220000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "0001EFFFFFE100000000000004FFFFFFA5FFFFD000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "0006FFFFFF9000000000000003FFFFFFB9FFFFB000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "000CFFFFFF3000000000000002EFFFFFDBFFFF9000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "004FFFFFFC0000000000000001EFFFFFFEFFFF7000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "009EDDDDD50000000000000000BDDDDDDDDDDE4000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "001111111000000000000000001111111111110000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
   "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
};

string SyncIssue(int status, string reply)
{
   if(StringFind(reply, "ERR=install_mismatch") == 0) return "Secret used elsewhere";
   if(StringFind(reply, "ERR=upgrade_required") == 0) return "Update ApexBridge";
   if(StringFind(reply, "ERR=session_conflict") == 0) return "Another chart is connected";
   if(StringFind(reply, "ERR=session_reconciliation_required") == 0) return "Checking the last order";
   if(StringFind(reply, "ERR=MT5_ACCOUNT_REFUSED") == 0) return "Account not activated";
   if(StringFind(reply, "ERR=rotate_required") == 0) return "Create a new secret";
   if(status == 403) return "Secret not accepted";
   if(status == 429) return "Waiting to sync";
   return status < 0 ? "Allow the URL in Options" : "Server not reachable";
}

void StartLook()
{
   RecoverChart();
   int n = ArraySize(LOOK_PROPS);
   ArrayResize(g_chartOld, n);
   ArrayResize(g_chartChanged, n);
   ArrayInitialize(g_chartChanged, false);
   for(int i = 0; ApexTheme && i < n; i++)
   {
      string name = LOOK_SAVED + (string)(int)LOOK_PROPS[i];
      // Never change a value that could not be saved first.
      if(!ChartGetInteger(0, LOOK_PROPS[i], 0, g_chartOld[i]) ||
         !ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0)) continue;
      ObjectSetInteger(0, name, OBJPROP_TIMEFRAMES, OBJ_NO_PERIODS);
      ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
      if(!ObjectSetString(0, name, OBJPROP_TEXT, (string)g_chartOld[i])) continue;
      g_chartChanged[i] = ChartSetInteger(0, LOOK_PROPS[i], LOOK_VALUES[i]);
   }
   DrawLook();
}

// A terminal that stopped without OnDeinit leaves the theme and its saved values behind.
void RecoverChart()
{
   for(int i = 0; i < ArraySize(LOOK_PROPS); i++)
   {
      string name = LOOK_SAVED + (string)(int)LOOK_PROPS[i], text = "";
      if(ObjectFind(0, name) >= 0 && ObjectGetString(0, name, OBJPROP_TEXT, 0, text) && text != "")
         ChartSetInteger(0, LOOK_PROPS[i], StringToInteger(text));
   }
   ObjectsDeleteAll(0, LOOK_PREFIX);
}

// While an EA is being removed, MetaTrader accepts chart changes but refuses
// all but the first two calls that wait for the chart (error 4022). So this
// writes the values kept in memory, deletes everything in one call, reads nothing.
void StopLook()
{
   for(int i = 0; i < ArraySize(g_chartChanged); i++)
      if(g_chartChanged[i]) ChartSetInteger(0, LOOK_PROPS[i], g_chartOld[i]);
   ObjectsDeleteAll(0, LOOK_PREFIX);
   ChartRedraw();
   if(g_panelReady) g_panel.Destroy();
   ResourceFree("::" + LOOK_BACK);
   ArrayFree(g_chartChanged);
   g_panelReady = false;
   g_backW = 0;
   g_backH = 0;
   g_backKey = "";
   g_panelKey = "";
}

void DrawLook()
{
   bool changed = false;
   if(ApexTheme) changed = DrawBack();
   if(ApexPanel) changed = DrawPanel() || changed;
   if(changed) ChartRedraw();
}

uint Rgb(uint rgb, int alpha = 255) { return ((uint)alpha << 24) | (rgb & 0xFFFFFF); }

uint Mix(uint under, uint over, double opacity)
{
   uint k = (uint)(opacity * 256), rest = 256 - k;
   uint rb = ((under & 0xFF00FF) * rest + (over & 0xFF00FF) * k) >> 8;
   uint g = ((under & 0x00FF00) * rest + (over & 0x00FF00) * k) >> 8;
   return 0xFF000000 | (rb & 0xFF00FF) | (g & 0x00FF00);
}

int LookScale(double size)
{
   return (int)MathRound(size * MathMax(96, TerminalInfoInteger(TERMINAL_SCREEN_DPI)) / 96.0);
}

// The newest position on this chart's symbol, whoever opened it.
int ChartPosition(ulong &ticket)
{
   int found = 0;
   long newest = -1;
   ticket = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong t = PositionGetTicket(i);
      if(t == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      found++;
      long opened = PositionGetInteger(POSITION_TIME_MSC);
      if(opened > newest) { newest = opened; ticket = t; }
   }
   if(ticket != 0 && !PositionSelectByTicket(ticket)) ticket = 0;
   return found;
}

string LookPrice(double price)
{
   return price > 0 ? DoubleToString(price, _Digits) : "None";
}

// How far a rounded box is indented on one of its rows.
int CornerCut(int row, int last, int radius)
{
   int edge = MathMin(row, last - row);
   if(edge >= radius) return 0;
   return radius - (int)MathRound(MathSqrt(radius * radius - (radius - edge) * (radius - edge)));
}

//--- background: glow, averages and the open position's levels -------
void BuildGlow(int w, int h)
{
   double ax[], ay[], bx[], by[];
   ArrayResize(ax, w); ArrayResize(bx, w); ArrayResize(ay, h); ArrayResize(by, h);
   for(int x = 0; x < w; x++)
   {
      ax[x] = MathExp(-MathPow((x - w * .22) / (w * .42), 2));
      bx[x] = MathExp(-MathPow((x - w * .95) / (w * .38), 2));
   }
   for(int y = 0; y < h; y++)
   {
      ay[y] = MathExp(-MathPow((y - h * .05) / (h * .62), 2));
      by[y] = MathExp(-MathPow((y - h) / (h * .55), 2));
   }
   ArrayResize(g_glow, w * h);
   for(int y = 0; y < h; y++)
      for(int x = 0; x < w; x++)
      {
         double a = ax[x] * ay[y], b = bx[x] * by[y];
         double d = ((x * 7 + y * 13) % 11) / 11.0; // dither, hides colour bands
         g_glow[y * w + x] = 0xFF000000 | ((uint)(8 + 62 * a + 14 * b + d) << 16) |
                             ((uint)(7 + 50 * a + 30 * b + d) << 8) |
                             (uint)(14 + 128 * a + 88 * b + d);
      }
}

int PriceY(double price, double top, double bottom, int h)
{
   return (int)MathRound((top - price) / (top - bottom) * h);
}

// Closed bars only, so the line does not move while a bar is forming.
void DrawAverage(int period, uint rgb, int first, int count, double top, double bottom)
{
   double close[];
   int need = count + period * 4;
   int newest = MathMax(1, first - count + 1);
   int got = CopyClose(_Symbol, _Period, newest, need, close);
   if(got < period * 2) return;
   double k = 2.0 / (period + 1), ema = close[0];
   // One lookup for the whole line: asking the chart for every bar is slow.
   int xFirst = 0, unused = 0, step = 1 << (int)ChartGetInteger(0, CHART_SCALE);
   if(!ChartTimePriceToXY(0, 0, iTime(_Symbol, _Period, first), top, xFirst, unused)) return;
   int px = -1, py = 0;
   for(int i = 1; i < got; i++)
   {
      ema += k * (close[i] - ema);
      int shift = newest + got - 1 - i;
      if(shift > first || i < period) continue;
      int x = xFirst + (first - shift) * step;
      int y = PriceY(ema, top, bottom, g_backH);
      if(px >= 0 && x > px)
         for(int q = MathMax(0, px); q < MathMin(x, g_backW); q++)
         {
            double exact = py + (double)(y - py) * (q - px) / (x - px);
            for(int row = (int)exact - 9; row <= (int)exact + 10; row++)
            {
               if(row < 0 || row >= g_backH) continue;
               double off = MathAbs(row - exact);
               double alpha = MathMax(MathMin(1, MathMax(0, 1.5 - off)), .3 * MathExp(-off * off / 24));
               int at = row * g_backW + q;
               g_back[at] = Mix(g_back[at], rgb, alpha);
            }
         }
      px = x;
      py = y;
   }
}

void DrawZone(int x0, int from, int to, uint rgb)
{
   int height = MathAbs(to - from);
   if(height == 0) return;
   int step = to > from ? 1 : -1;
   for(int i = 0; i < height; i++)
   {
      int y = from + i * step;
      if(y < 0 || y >= g_backH) continue;
      double alpha = .08 + .28 * i / height;
      for(int x = MathMax(0, x0); x < g_backW; x++)
         g_back[y * g_backW + x] = Mix(g_back[y * g_backW + x], rgb, alpha);
   }
}

void DrawLevel(int x0, int y, uint rgb, string text)
{
   if(y < 0 || y >= g_backH) return;
   for(int row = MathMax(0, y - 1); row <= y; row++)
      for(int x = MathMax(0, x0); x < g_backW; x++) g_back[row * g_backW + x] = Rgb(rgb);
   TextSetFont(LOOK_FONT, -90, FW_BOLD);
   uint tw = 0, th = 0;
   TextGetSize(text, tw, th);
   int w = (int)tw + LookScale(20), hh = LookScale(11), radius = LookScale(5);
   int right = g_backW - LookScale(8);
   for(int row = MathMax(0, y - hh); row <= MathMin(g_backH - 1, y + hh); row++)
   {
      int cut = CornerCut(row - y + hh, 2 * hh, radius);
      for(int x = MathMax(0, right - w + cut); x <= right - cut; x++) g_back[row * g_backW + x] = Rgb(rgb);
   }
   TextOut(text, right - w / 2, y, TA_CENTER | TA_VCENTER, g_back, g_backW, g_backH,
           Rgb(0x0B0913), COLOR_FORMAT_ARGB_NORMALIZE);
}

bool DrawBack()
{
   int w = (int)ChartGetInteger(0, CHART_WIDTH_IN_PIXELS);
   int h = (int)ChartGetInteger(0, CHART_HEIGHT_IN_PIXELS, 0);
   double top = ChartGetDouble(0, CHART_PRICE_MAX, 0), bottom = ChartGetDouble(0, CHART_PRICE_MIN, 0);
   if(w < 50 || h < 50 || w > 8000 || h > 5000 || top <= bottom) return false;
   int first = (int)ChartGetInteger(0, CHART_FIRST_VISIBLE_BAR);
   int count = (int)ChartGetInteger(0, CHART_VISIBLE_BARS);
   ulong ticket;
   ChartPosition(ticket);
   double entry = 0, sl = 0, tp = 0;
   if(ticket != 0)
   {
      entry = PositionGetDouble(POSITION_PRICE_OPEN);
      sl = PositionGetDouble(POSITION_SL);
      tp = PositionGetDouble(POSITION_TP);
   }
   string key = StringFormat("%d|%d|%d|%d|%I64d|%.8f|%.8f|%I64u|%.8f|%.8f|%.8f", w, h, first, count,
                             (long)iTime(_Symbol, _Period, 0), top, bottom, ticket, entry, sl, tp) +
                "|" + (string)ChartGetInteger(0, CHART_SCALE);
   if(key == g_backKey) return false;

   if(w != g_backW || h != g_backH)
   {
      g_backW = w;
      g_backH = h;
      BuildGlow(w, h);
   }
   ArrayCopy(g_back, g_glow);
   DrawAverage(LOOK_FAST_EMA, LOOK_FAST_RGB, first, count, top, bottom);
   DrawAverage(LOOK_SLOW_EMA, LOOK_SLOW_RGB, first, count, top, bottom);
   if(entry > 0)
   {
      int x0 = 0, unused = 0;
      int bar = iBarShift(_Symbol, _Period, (datetime)PositionGetInteger(POSITION_TIME));
      if(bar < 0 || !ChartTimePriceToXY(0, 0, iTime(_Symbol, _Period, bar), entry, x0, unused)) x0 = 0;
      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      int ye = PriceY(entry, top, bottom, h);
      // A stop moved past the entry protects profit, so it is not drawn as risk.
      bool risk = sl > 0 && (buy ? sl < entry : sl > entry);
      if(tp > 0) DrawZone(x0, ye, PriceY(tp, top, bottom, h), LOOK_GREEN);
      if(risk) DrawZone(x0, ye, PriceY(sl, top, bottom, h), LOOK_RED);
      if(tp > 0) DrawLevel(x0, PriceY(tp, top, bottom, h), LOOK_GREEN, "TARGET " + LookPrice(tp));
      if(sl > 0) DrawLevel(x0, PriceY(sl, top, bottom, h), LOOK_RED, "STOP " + LookPrice(sl));
      DrawLevel(x0, ye, LOOK_INK, (buy ? "BUY " : "SELL ") + DoubleToString(PositionGetDouble(POSITION_VOLUME), 2));
   }
   if(!ResourceCreate("::" + LOOK_BACK, g_back, w, h, 0, 0, w, COLOR_FORMAT_XRGB_NOALPHA)) return false;
   if(ObjectFind(0, LOOK_BACK) < 0)
   {
      if(!ObjectCreate(0, LOOK_BACK, OBJ_BITMAP_LABEL, 0, 0, 0)) return false;
      ObjectSetInteger(0, LOOK_BACK, OBJPROP_BACK, true);
      ObjectSetInteger(0, LOOK_BACK, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, LOOK_BACK, OBJPROP_HIDDEN, true);
      ObjectSetInteger(0, LOOK_BACK, OBJPROP_ZORDER, -10);
   }
   ObjectSetString(0, LOOK_BACK, OBJPROP_BMPFILE, 0, "::" + LOOK_BACK);
   g_backKey = key;
   return true;
}

//--- panel -----------------------------------------------------------
// Filled row by row: overlapping translucent shapes would show their seams.
void RoundedBox(CCanvas &canvas, int x1, int y1, int x2, int y2, int radius, uint argb)
{
   for(int y = y1; y <= y2; y++)
   {
      int cut = CornerCut(y - y1, y2 - y1, radius);
      for(int x = x1 + cut; x <= x2 - cut; x++) canvas.PixelSet(x, y, argb);
   }
}

int LogoAlpha(int x, int y)
{
   ushort c = StringGetCharacter(LOOK_LOGO[y], x);
   return (c <= '9' ? c - '0' : c - 'A' + 10) * 17;
}

void DrawLogo(int left, int top, int width, uint under)
{
   int height = width * 40 / 294;
   for(int y = 0; y < height; y++)
      for(int x = 0; x < width; x++)
      {
         int x1 = x * 294 / width, x2 = MathMax(x1 + 1, (x + 1) * 294 / width);
         int y1 = y * 40 / height, y2 = MathMax(y1 + 1, (y + 1) * 40 / height);
         int sum = 0;
         for(int v = y1; v < y2; v++)
            for(int u = x1; u < x2; u++) sum += LogoAlpha(u, v);
         double alpha = sum / 255.0 / ((x2 - x1) * (y2 - y1));
         if(alpha > 0) g_panel.PixelSet(left + x, top + y, Mix(under, LOOK_INK, alpha));
      }
}

// What the platform connection is really doing right now.
void LookStatus(string &text, uint &rgb)
{
   rgb = LOOK_AMBER;
   if(!TerminalInfoInteger(TERMINAL_CONNECTED)) text = "MetaTrader is offline";
   else if(g_syncIssue != "") text = g_syncIssue;
   else if(GetTickCount64() - g_lastSync > (ulong)MathMax(60, SyncSeconds * 3) * 1000) text = "Waiting to sync";
   else if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED))
      text = "Algo Trading is off";
   else if(OpensPaused()) text = "Paused by loss limits";
   else { text = "Connected"; rgb = LOOK_GREEN; }
}

bool DrawPanel()
{
   string status;
   uint dot;
   LookStatus(status, dot);
   ulong ticket;
   int open = ChartPosition(ticket);
   string label[5] = {"Account", "Position", "Stop", "Target", "Result"};
   string value[5];
   uint shade[5] = {LOOK_INK, LOOK_INK, LOOK_RED, LOOK_GREEN, LOOK_INK};
   string mode = AccountModeString();
   // Without a login MetaTrader still reports the demo mode.
   if(AccountInfoInteger(ACCOUNT_LOGIN) == 0) value[0] = "Not signed in";
   else value[0] = mode == "DEMO" ? "Demo" : (mode == "REAL" ? "Live" : mode);
   int rows = 2;
   value[1] = "None on " + _Symbol;
   if(ticket != 0)
   {
      rows = 5;
      value[1] = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? "BUY " : "SELL ") +
                 DoubleToString(PositionGetDouble(POSITION_VOLUME), 2) +
                 (open > 1 ? " (newest of " + (string)open + ")" : "");
      double sl = PositionGetDouble(POSITION_SL), tp = PositionGetDouble(POSITION_TP);
      double result = PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
      value[2] = LookPrice(sl);
      value[3] = LookPrice(tp);
      if(tp <= 0) shade[3] = LOOK_MUTED;
      value[4] = (result > 0 ? "+" : "") + DoubleToString(result, 2) + " " + AccountInfoString(ACCOUNT_CURRENCY);
      shade[4] = result > 0 ? LOOK_GREEN : (result < 0 ? LOOK_RED : LOOK_INK);
   }
   string key = status + "|" + (string)rows + "|" + (string)LookScale(96);
   for(int i = 0; i < rows; i++) key += "|" + value[i];
   if(key == g_panelKey) return false;

   int w = LookScale(264), rowH = LookScale(27), head = LookScale(82);
   int h = head + (rows + (ApexTheme ? 1 : 0)) * rowH + LookScale(8);
   if(!g_panelReady)
   {
      g_panelReady = g_panel.CreateBitmapLabel(LOOK_PANEL, LookScale(18), LookScale(26), w, h,
                                               COLOR_FORMAT_ARGB_NORMALIZE);
      if(!g_panelReady) return false;
      ObjectSetInteger(0, LOOK_PANEL, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, LOOK_PANEL, OBJPROP_HIDDEN, true);
   }
   else if(g_panel.Width() != w || g_panel.Height() != h)
   {
      if(!g_panel.Resize(w, h)) return false;
   }
   uint face = 0x15121F;
   g_panel.Erase(0);
   RoundedBox(g_panel, 0, 0, w - 1, h - 1, LookScale(12), Rgb(0x4A4468, 235));
   RoundedBox(g_panel, 1, 1, w - 2, h - 2, LookScale(11), Rgb(face, 235));
   int pad = LookScale(16);
   DrawLogo(pad, LookScale(15), LookScale(147), face);
   g_panel.FillCircle(pad + LookScale(4), LookScale(57), LookScale(4), Rgb(dot));
   g_panel.FontSet(LOOK_FONT, -105, FW_BOLD);
   g_panel.TextOut(pad + LookScale(16), LookScale(57), status, Rgb(LOOK_INK), TA_LEFT | TA_VCENTER);
   for(int i = 0; i < rows; i++)
   {
      int y = head + i * rowH;
      g_panel.FillRectangle(pad, y - 1, w - pad, y - 1, Rgb(0x2C2740));
      g_panel.FontSet(LOOK_FONT, -90);
      g_panel.TextOut(pad, y + rowH / 2, label[i], Rgb(LOOK_MUTED), TA_LEFT | TA_VCENTER);
      g_panel.FontSet(LOOK_FONT, -90, FW_BOLD);
      g_panel.TextOut(w - pad, y + rowH / 2, value[i], Rgb(shade[i]), TA_RIGHT | TA_VCENTER);
   }
   if(ApexTheme) // names the two lines the theme draws; they are not trading signals
   {
      int y = head + rows * rowH;
      g_panel.FillRectangle(pad, y - 1, w - pad, y - 1, Rgb(0x2C2740));
      g_panel.FontSet(LOOK_FONT, -90);
      string slow = "EMA " + (string)LOOK_SLOW_EMA;
      g_panel.TextOut(pad, y + rowH / 2, "Lines", Rgb(LOOK_MUTED), TA_LEFT | TA_VCENTER);
      g_panel.TextOut(w - pad, y + rowH / 2, slow, Rgb(LOOK_SLOW_RGB), TA_RIGHT | TA_VCENTER);
      g_panel.TextOut(w - pad - g_panel.TextWidth(slow) - LookScale(12), y + rowH / 2,
                      "EMA " + (string)LOOK_FAST_EMA, Rgb(LOOK_FAST_RGB), TA_RIGHT | TA_VCENTER);
   }
   g_panel.Update(false);
   g_panelKey = key;
   return true;
}
