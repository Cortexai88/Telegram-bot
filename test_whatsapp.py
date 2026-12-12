"""WhatsApp reader test (fake WhatsApp client, asal protobuf): naye message, edit, purane skip, pairing number."""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import Message  # noqa: E402
from neonize.proto import Neonize_pb2 as P  # noqa: E402
import wa_reader  # noqa: E402

fails = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


def nm(sid, text, caption=False):
    m = Message()
    if caption:
        m.imageMessage.caption = text
    else:
        m.extendedTextMessage.text = text
    return P.NewsletterMessage(MessageServerID=sid, Message=m)


class FakeClient:
    def __init__(self):
        self.msgs = []
        self.is_logged_in = False
        self.paired = None
        self.stopped = 0

    def is_connected(self):
        return True

    def stop(self):
        self.stopped += 1

    def get_newsletter_messages(self, jid, count, before):
        return list(self.msgs)

    def PairPhone(self, phone, push, name, ctype):
        self.paired = phone
        return "ABCD1234"


tmp = tempfile.mkdtemp()
try:
    got = []
    r = wa_reader.WhatsAppReader(tmp, lambda t, sid, ed: got.append((sid, t, ed)))
    c = FakeClient()
    r.client, r.jid = c, P.JID(User="123", Server="newsletter")

    check("text from conversation", wa_reader.message_text(Message(conversation="hi")) == "hi")
    check("text from image caption", wa_reader.message_text(nm(1, "XAUUSD BUY", True).Message) == "XAUUSD BUY")
    check("invite key", wa_reader.invite_key("https://whatsapp.com/channel/0029VaABC_d-1x") == "0029VaABC_d-1x")

    c.msgs = [nm(10, "old signal 1"), nm(11, "old signal 2")]
    r._poll()
    check("first run: old messages not traded", got == [])
    check("history exported", "old signal 2" in r.history.get(wa_reader.TITLE, ""))

    c.msgs.append(nm(12, "XAUUSD 40\nBUY ZONE 2650-2645\nSL 2640\nTP 2660"))
    r._poll()
    check("new message traded once", [g[0] for g in got] == [12] and got[0][2] is False)
    r._poll()
    check("same message not repeated", len(got) == 1)

    c.msgs[-1] = nm(12, "XAUUSD 40\nBUY ZONE 2652-2647\nSL 2640\nTP 2660")
    r._poll()
    check("edited message passed as edit", len(got) == 2 and got[1][2] is True)

    # restart: state file se yaad
    got2 = []
    r2 = wa_reader.WhatsAppReader(tmp, lambda t, sid, ed: got2.append(sid))
    r2.client, r2.jid = c, r.jid
    c.msgs.append(nm(13, "#40 TP1 hit"))
    r2._poll()
    check("after restart only new message", got2 == [13])

    # live event + poll same id: ek hi dafa
    r2._handle(14, "XAUUSD 41 SELL")
    c.msgs.append(nm(14, "XAUUSD 41 SELL"))
    r2._poll()
    check("live + poll no double", got2 == [13, 14])

    import threading, time
    r2.qr_time = time.time()
    check("pair: Pakistan 03xx -> 92", r2.pair("0300-1234567") == "code ABCD1234" and c.paired == "923001234567")
    check("pair: code in status", r2.info()["code"] == "ABCD1234")
    # QR purana (connection band): pehle naya connection, phir code
    r2.qr_time = time.time() - 600
    c2 = FakeClient()
    def reconnect():
        time.sleep(0.3)
        r2.client = c2
        r2.qr_time = time.time()
        r2._fresh.set()
    threading.Thread(target=reconnect).start()
    res = r2.pair("923001112223")
    check("pair: stale -> reconnect then code", c.stopped == 1 and c2.paired == "923001112223" and res == "code ABCD1234")
    bf = []
    r2.on_backfill = lambda t, sid, since: bf.append(sid)
    r2.client = c
    res = r2.backfill({11, 13}, None)
    check("backfill only chosen ids", bf == [11, 13] and res.startswith("2 "))
    check("pair: bad number", r2.pair("12").startswith("failed") and r2.info()["error"])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\nALL OK" if not fails else f"\n{len(fails)} FAILED")
sys.exit(1 if fails else 0)
