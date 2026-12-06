"""A confirmed MT5 chat close uses the same durable decision on retries."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-chat-close-")

from apex import assistant, config, user_loop, user_store
from apex.brokers import mt5_bridge as bridge

config.PAPER_TRADING = False
uid = "chat-close"
secret = bridge.generate_secret(uid)
user_store.update(uid, {"broker_kind": "mt5", "active": True, "gemini_key": "test-key",
                        "mt5_active_login": "42", "mt5_active_server": "Demo-A"})


def sync(extra=""):
    return bridge.handle_sync(
        f"SECRET={secret}\nINSTALL=chat-install\nSESSION=chat-ea\nMODE=DEMO\n"
        "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\n" + extra)


assert sync("POSITION=7|BUY|1.00|1.08|0|0\n")[0] == 200
broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid))
position = {"positionId": "7", "symbol": "EURUSD"}
user_loop._loops[uid] = {"dash": {"openPosition": position}}


class InlineThread:
    def __init__(self, *, target, daemon):
        self.target = target

    def start(self):
        self.target()


def simulate_tool(user_id, message, api_key, send_status, guard):
    assistant._run_tool("close_position", {}, user_id, send_status, guard)
    return "Model text is superseded by the exact proposal."


replies = []
with (patch.object(assistant.threading, "Thread", InlineThread),
      patch.object(assistant.chat_memory, "allow", return_value=(True, "")),
      patch.object(assistant, "_chat_gemini", side_effect=simulate_tool),
      patch.object(user_loop.gates, "authorize_close", return_value=(True, "test-rid")),
      patch.object(user_loop.gates, "audit"),
      patch.object(user_loop.ledger, "record"),
      patch.object(user_loop, "_make_broker",
                   return_value=(broker, SimpleNamespace(SYMBOL="EURUSD")))):
    assistant.chat(uid, "close my position", replies.append)
    assistant._chat_gemini.assert_not_called()
    assistant.chat(uid, "Could you close my current position?", replies.append)
    assistant._chat_gemini.assert_called_once()
    prompt = replies[-1]
    assert prompt.startswith("To close MT5 position 7, reply with CONFIRM CLOSE ")
    confirmation = "CONFIRM CLOSE " + prompt.split("CONFIRM CLOSE ")[1].split()[0]
    assert bridge._load_durable_queue(uid)[0] == []
    assistant.chat("other-user", confirmation, replies.append)
    assert "not found" in replies[-1]
    position["positionId"] = "8"
    assistant.chat(uid, confirmation, replies.append)
    assert "not confirmed" in replies[-1]
    assert bridge._load_durable_queue(uid)[0] == []
    position["positionId"] = "7"
    user_store.update(uid, {"mt5_active_server": "Demo-B"})
    assistant.chat(uid, confirmation, replies.append)
    assert "not confirmed" in replies[-1]
    assert bridge._load_durable_queue(uid)[0] == []
    user_store.update(uid, {"mt5_active_server": "Demo-A"})
    assistant.chat(uid, confirmation, replies.append)
    assert "queued" in replies[-1]
    command, = bridge._load_durable_queue(uid)[0]
    assert f"CMD={command['id']}|CLOSE|7|" in sync()[1]
    assert sync(f"ACK={command['id']}|CLOSED|1.1|7\n")[0] == 200
    position["positionId"] = "8"
    with patch.object(bridge, "_new_command_id", side_effect=AssertionError("minted a duplicate close")):
        assistant.chat(uid, confirmation, replies.append)
    assert replies[-1] == "MT5 confirmed the close."
    assert bridge._load_durable_queue(uid)[0] == []

print("MT5 plain-text chat confirmation, target binding and terminal replay passed")
