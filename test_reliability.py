"""Reliability tests (fake MT5, koi asal order nahi). Chalayein: python test_reliability.py
Har test ek asal masle se bana hai: MT5 ka connection jana, account badalna, file kharab hona,
do signal ek saath aana, web se Restart, waghera."""
import json
import os
import sys
import tempfile
import threading
import time
import types
from types import SimpleNamespace as N

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(tempfile.mkdtemp(prefix="autopips-test-"))   # state files yahan banen, repo mein nahi

import mt5_trader as m  # noqa: E402
from signal_parser import Signal  # noqa: E402
import storage  # noqa: E402


class FakeMT5:
    ACCOUNT_TRADE_MODE_DEMO = 0
    TRADE_ACTION_DEAL, TRADE_ACTION_PENDING, TRADE_ACTION_SLTP, TRADE_ACTION_MODIFY, TRADE_ACTION_REMOVE = 1, 5, 6, 7, 8
    ORDER_TYPE_BUY, ORDER_TYPE_SELL, ORDER_TYPE_BUY_LIMIT, ORDER_TYPE_SELL_LIMIT = 0, 1, 2, 3
    ORDER_TYPE_BUY_STOP, ORDER_TYPE_SELL_STOP = 4, 5
    ORDER_TIME_GTC, ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 0, 1, 2
    TRADE_RETCODE_DONE, TRADE_RETCODE_PLACED = 10009, 10008
    POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
    DEAL_ENTRY_IN, DEAL_ENTRY_OUT = 0, 1
    DEAL_REASON_SL, DEAL_REASON_TP = 4, 5
    DEAL_TYPE_BUY, DEAL_TYPE_SELL = 0, 1
    TIMEFRAME_M1 = 1

    def __init__(self, symbols=("XAUUSD",), login=472885640, price=3660.0):
        self.symbols, self.login, self.price = list(symbols), login, price
        self.up = True                  # terminal zinda?
        self.can_init = True
        self.orders, self.positions = [], []
        self.reject = False
        self.sent = []
        self.next_ticket = 1000
        self._lock = threading.Lock()

    # connection
    def initialize(self, **kw):
        if self.can_init:
            self.up = True
        return self.can_init

    def shutdown(self):
        pass

    def last_error(self):
        return (-10004, "No IPC connection")

    def terminal_info(self):
        return N(trade_allowed=True) if self.up else None

    def account_info(self):
        return N(login=self.login, trade_mode=0, balance=1000.0, currency="USD", server="Demo") if self.up else None

    # symbols / prices
    def symbol_select(self, c, on):
        return self.up and c in self.symbols

    def symbols_get(self, g):
        return [N(name=n) for n in self.symbols if g.strip("*").upper() in n.upper()]

    def symbol_info(self, c):
        if not self.up or c not in self.symbols:
            return None
        return N(point=0.01, volume_step=0.01, volume_min=0.01, volume_max=100, filling_mode=1)

    def symbol_info_tick(self, c):
        if not self.up or c not in self.symbols:
            return None
        return N(ask=self.price + 0.1, bid=self.price)

    def copy_rates_range(self, *a):
        return []

    def copy_rates_from_pos(self, *a):
        return []

    # trading
    def orders_get(self):
        return None if not self.up else tuple(self.orders)

    def positions_get(self):
        return None if not self.up else tuple(self.positions)

    def history_deals_get(self, *a, **k):
        return None if not self.up else ()

    def history_orders_get(self, **k):
        return None if not self.up else ()

    def order_send(self, req):
        time.sleep(0.01)                # asal MT5 jaisa thora waqt (race pakarne ke liye)
        with self._lock:
            self.sent.append(req)
            if self.reject or not self.up:
                return N(retcode=10019, comment="No money", order=0)
            self.next_ticket += 1
            t = self.next_ticket
            if req["action"] == self.TRADE_ACTION_PENDING:
                self.orders.append(N(ticket=t, magic=req["magic"], symbol=req["symbol"], comment=req["comment"],
                                     price_open=req["price"], sl=req.get("sl"), tp=req.get("tp"), type=req["type"],
                                     volume_current=req["volume"], time_setup=0, type_time=0))
            elif req["action"] == self.TRADE_ACTION_REMOVE:
                self.orders = [o for o in self.orders if o.ticket != req["order"]]
            return N(retcode=self.TRADE_RETCODE_DONE, order=t, comment="done")


class StubRules:
    def __init__(self, **kw):
        self.rules = {"weekend_rule": False, "news_protect": False}
        self.rules.update(kw)

    def pip_sizes(self):
        return {"XAUUSD": 0.1}


CFG = {"DRY_RUN": False, "MT5_PATH": "", "MT5_LOGIN": "", "MT5_PASSWORD": "", "MT5_SERVER": "",
       "FIXED_LOT": 0.1, "RISK_PERCENT": 0, "MAX_TPS": 1, "REQUIRE_SL": True, "SYMBOL_SUFFIX": "",
       "SYMBOL_MAP": {}, "SIGNAL_ALIASES": {}, "MAX_SPREAD_POINTS": 0, "MAX_ENTRY_DEVIATION": 0,
       "FAR_ENTRY_ACTION": "PENDING", "SLIPPAGE_POINTS": 20, "MAGIC": 770011, "COMMAND_APPLIES_TO_ALL": False}


def fresh(fake=None, **rules):
    for f in os.listdir("."):
        os.remove(f)
    m.mt5 = fake or FakeMT5()
    t = m.Trader(dict(CFG))
    t.rules = StubRules(**rules)
    return t


def sell_limit(entry=3664.0, sl=3672.0, tp=3650.0, zone=None):
    return Signal(symbol="XAUUSD", side="SELL", order_kind="LIMIT", entry=entry, entry_range=zone, sl=sl, tps=[tp])


TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


@test
def mt5_not_open_at_start_is_retryable():
    """VPS restart: MT5 terminal abhi khula nahi. Pehle bot hamesha ke liye ruk jata tha (SystemExit)."""
    f = FakeMT5()
    f.can_init = False
    m.mt5 = f
    try:
        m.Trader(dict(CFG))
    except m.MT5NotReady:
        return
    except SystemExit:
        raise AssertionError("MT5 not open must be retried, not stop the bot")
    raise AssertionError("expected MT5NotReady")


@test
def mt5_drop_does_not_fake_close_or_double_place():
    """MT5 connection ek pal ke liye gaya: orders_get() None. Pehle bot samajhta tha sab orders gayab ->
    signal dobara WAITING -> wapas aane par DOUBLE order."""
    f = FakeMT5()
    t = fresh(f)
    t.open_signal(sell_limit(), 11, label="DFC-001", meta={"channel": "DFC", "num": 1})
    assert t.register["DFC-001"]["status"] == "PENDING"
    f.up, f.can_init = False, False
    t._res_t = 0
    t.check_results()
    t.check_missed()
    t.check_far_pending()
    t.check_layer_tp()
    assert t.register["DFC-001"]["status"] == "PENDING", t.register["DFC-001"]
    assert not t.waiting, t.waiting
    assert not t.state["DFC-001"].get("done")
    assert t.ensure_connected() is False and not t.connected
    f.can_init = True
    t._reconnect_t = 0
    assert t.ensure_connected() is True and t.connected
    assert len(f.orders) == 1


@test
def account_switch_requeues_pending():
    """Demo -> cent account: purane account ka pending yahan nahi hai, signal dobara lagna chahiye."""
    f = FakeMT5(symbols=("XAUUSD",))
    t = fresh(f)
    t.open_signal(sell_limit(), 12, label="DFC-002", meta={"channel": "DFC", "num": 2})
    f.orders, f.symbols, f.login = [], ["XAUUSDc"], 253760386
    assert t.ensure_connected()                  # naya account pakra
    t._res_t = 0
    t.check_results()
    w = [x for x in t.waiting if x["label"] == "DFC-002"]
    assert w and w[0]["symbol"] == "XAUUSDc", t.waiting
    assert t.register["DFC-002"]["status"] == "WAITING"


@test
def same_message_id_in_two_channels():
    """DFC aur E Class ke message number alag sequence hain: dono ka #500 ho sakta hai.
    Pehle state[msg_id] mein doosra pehle ko mita deta tha (BE / miss / layer checks band)."""
    t = fresh()
    t.open_signal(sell_limit(), 500, label="DFC-003", meta={"channel": "DFC", "num": 3})
    t.open_signal(sell_limit(entry=3668.0, sl=3676.0, tp=3655.0), 500, label="ECLASS-001",
                  meta={"channel": "ECLASS", "num": 40})
    labels = {st["label"] for st in t.state.values()}
    assert labels == {"DFC-003", "ECLASS-001"}, labels


@test
def no_price_keeps_signal():
    """MT5 se price nahi aayi (tick None): pehle exception -> signal hamesha ke liye gaya."""
    f = FakeMT5()
    t = fresh(f)
    f.symbol_info_tick = lambda c: None
    t.open_signal(sell_limit(), 13, label="DFC-004", meta={"channel": "DFC", "num": 4})
    assert [w["label"] for w in t.waiting] == ["DFC-004"]
    assert t.register["DFC-004"]["status"] == "WAITING"


@test
def rejected_signal_retries_then_gives_up():
    f = FakeMT5()
    t = fresh(f)
    f.reject = True
    t.open_signal(sell_limit(), 14, label="DFC-005", meta={"channel": "DFC", "num": 5})
    assert [w["label"] for w in t.waiting] == ["DFC-005"], "rejected new signal must be retried"
    for _ in range(m.MAX_TRIES + 2):
        for w in t.waiting:
            w["retry_after"] = 0
        t.check_waiting()
    assert not t.waiting
    assert t.register["DFC-005"]["status"] == "FAIL" and "gave up" in t.register["DFC-005"]["note"]
    f.reject = False
    t2 = fresh(f)
    f.reject = True
    t2.open_signal(sell_limit(), 15, label="DFC-006", meta={"channel": "DFC", "num": 6})
    f.reject = False
    t2.waiting[0]["retry_after"] = 0
    t2.check_waiting()
    assert t2.register["DFC-006"]["status"] == "PENDING" and not t2.waiting


@test
def parallel_same_signal_placed_once():
    """Do threads ek hi signal ek saath (repost + edit): sirf EK order."""
    f = FakeMT5()
    t = fresh(f)
    th = [threading.Thread(target=t.open_signal, args=(sell_limit(), 20 + i),
                           kwargs={"label": f"DFC-01{i}"}) for i in range(4)]
    [x.start() for x in th]
    [x.join() for x in th]
    placed = [r for r in f.sent if r["action"] == f.TRADE_ACTION_PENDING]
    assert len(placed) == 1, f"{len(placed)} orders placed for one signal"


@test
def damaged_files_do_not_crash():
    """Bijli gayi / app band hui likhte waqt: aadhi JSON file. Pehle Trader() crash -> bot start hi nahi hota."""
    fresh()
    for name in (m.STATE_FILE, m.WAIT_FILE, m.REG_FILE, m.COUNT_FILE):
        open(name, "w").write('{"half": ')
    m.mt5 = FakeMT5()
    t = m.Trader(dict(CFG))
    assert t.state == {} and t.waiting == [] and t.register == {}
    storage.save_json("x.json", {"a": 1})
    storage.save_json("x.json", {"a": 2})
    open("x.json", "w").write("{bro")
    assert storage.load_json("x.json", None) == {"a": 1}, "must restore last good backup"


@test
def symbol_cache_follows_account():
    f = FakeMT5(symbols=("XAUUSD",))
    t = fresh(f)
    assert t.broker_symbol("XAUUSD") == "XAUUSD"
    f.symbols = ["XAUUSDc"]
    assert t.broker_symbol("XAUUSD") == "XAUUSDc"


# ---------------- app lifecycle (GUI bina screen ke) ----------------
def load_gui():
    """customtkinter / telethon ke bagair gui.py import (CI aur Linux par)."""
    ctk = types.ModuleType("customtkinter")
    for n in ("CTk", "CTkFrame", "CTkLabel", "CTkButton", "CTkToplevel", "CTkTextbox", "CTkEntry",
              "CTkScrollableFrame", "CTkCanvas", "CTkSwitch", "CTkCheckBox", "CTkFont", "BooleanVar", "StringVar"):
        setattr(ctk, n, type(n, (), {"__init__": lambda self, *a, **k: None}))
    ctk.set_appearance_mode = lambda *a: None
    sys.modules.setdefault("customtkinter", ctk)
    try:
        import telethon  # noqa: F401
    except ImportError:  # noqa
        tl = types.ModuleType("telethon")
        tl.TelegramClient = object
        tl.events = N(NewMessage=lambda **k: None, MessageEdited=lambda **k: None)
        sys.modules["telethon"] = tl
    cwd = os.getcwd()
    import gui                     # bot.py apne folder mein chdir karta hai: test files wapas temp folder mein
    os.chdir(cwd)
    return gui


class FakeApp:
    def __init__(self):
        self.calls = []

    def ui(self, fn):
        self.calls.append(fn)


@test
def remote_restart_really_restarts():
    """Web se Restart: bot band ho kar DOBARA chalna chahiye (pehle band hi reh jata tha). Koi GUI thread nahi chal raha."""
    gui = load_gui()
    eng = gui.BotEngine(FakeApp())
    runs = []

    def fake_main():
        runs.append(time.time())
        eng.tg_status = "Connected"
        while eng.running:
            time.sleep(0.05)
        eng.tg_status = "Off"
    eng._thread_main = fake_main
    eng.start()
    time.sleep(0.2)
    eng.restart()
    for _ in range(100):
        if len(runs) == 2 and eng.running:
            break
        time.sleep(0.05)
    assert len(runs) == 2 and eng.running, runs
    eng.stop()


@test
def web_commands_report_real_result():
    """Dashboard par 'Starting' nahi, asal natija: 'Running ✓' / 'Stopped ✓'."""
    gui = load_gui()
    import cloudsync
    app = FakeApp()
    app.engine = eng = gui.BotEngine(app)
    app.rules = N(version="1", refresh=lambda force=False: None)

    def fake_main():
        eng.tg_status = "Connected"
        while eng.running:
            time.sleep(0.05)
        eng.tg_status = "Off"
    eng._thread_main = fake_main
    cs = cloudsync.CloudSync(app, ".")
    cmds = iter([{"id": "a1", "cmd": "start", "ts": time.time() * 1000},
                 {"id": "a2", "cmd": "stop", "ts": time.time() * 1000}])

    class R:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self):
            return json.dumps(self.body).encode()
    for want in ("Running ✓", "Stopped ✓"):
        cloudsync.urlopen = lambda req, timeout=20, b=next(cmds): R(b)
        cs.check_commands("o/r", "tok")
        for _ in range(100):
            if want in str(cs.last_cmd.get("result")):
                break
            time.sleep(0.05)
        assert want in str(cs.last_cmd.get("result")), cs.last_cmd


@test
def weekend_keeps_signals_for_next_week():
    """Friday close: limits MT5 se hatte hain, lekin signals khatam nahi (channels: 'previous pending signals
    remain valid'). Monday open ke baad dobara lagte hain."""
    f = FakeMT5(price=3660.0)
    t = fresh(f, weekend_rule=True, place_within_pips=100)
    closed = [True]
    t.market_closed = lambda: closed[0]
    closed[0] = False
    t.open_signal(sell_limit(), 22, label="DFC-022", meta={"channel": "DFC", "num": 22})
    assert t.register["DFC-022"]["status"] == "PENDING" and len(f.orders) == 1
    closed[0] = True
    t.check_weekend()
    assert not f.orders, "pending must be removed from MT5 for the weekend"
    assert [w["label"] for w in t.waiting] == ["DFC-022"], t.waiting
    assert t.register["DFC-022"]["status"] == "WAITING"
    t.check_waiting()
    assert not f.orders, "no orders while market is closed"
    # Monday open: hold khatam
    closed[0] = False
    for w in t.waiting:
        w["hold_until"] = time.time() - 1
    t.check_waiting()
    assert len(f.orders) == 1 and t.register["DFC-022"]["status"] == "PENDING", t.register["DFC-022"]


@test
def weekend_hold_blocks_until_monday_even_if_market_open():
    """Friday 19:00 channel ne 'delete all limits' kaha: park; 20:00 se pehle bhi dobara mat lagao."""
    f = FakeMT5(price=3660.0)
    t = fresh(f, weekend_rule=True, place_within_pips=100)
    t.market_closed = lambda: False
    t.open_signal(sell_limit(), 23, label="ECLASS-023", meta={"channel": "ECLASS", "num": 23})
    t.open_signal(sell_limit(entry=3665.0), 24, label="DFC-024", meta={"channel": "DFC", "num": 24})
    assert len(f.orders) == 2
    assert t.park_channel_pending("ECLASS") == 1
    assert len(f.orders) == 1 and f.orders[0].comment.startswith("DFC-024")
    t.check_waiting()
    assert len(f.orders) == 1, "parked signal must wait for Monday"
    assert t.waiting[0]["hold_until"] > time.time()


@test
def weekend_delete_with_invalid_still_cancels():
    t = fresh(FakeMT5(), weekend_rule=True)
    t.market_closed = lambda: True
    assert t.weekend_delete_is_park("Delete all pending limits")
    assert not t.weekend_delete_is_park("Delete all limits, all signals are invalid now")
    t.rules.rules["weekend_keep_signals"] = False
    assert not t.weekend_delete_is_park("Delete all pending limits")


@test
def friday_clean_from_old_version_is_restored():
    """Purane version ne Friday ko 8 waiting signals delete kiye: update ke baad wapas WAITING, phir lagte hain."""
    f = FakeMT5(price=3660.0)
    t = fresh(f, weekend_rule=True, place_within_pips=100)
    t.market_closed = lambda: False
    t._reg("DFC-050", "FRIDAY CLEAN", sell_limit(zone=(3664.0, 3668.0)), "XAUUSD", "weekend: limit delete")
    t.register["DFC-050"]["channel"] = "DFC"
    t._reg("DFC-051", "INVALID", sell_limit(), "XAUUSD")
    assert t.restore_friday_clean(lambda ch, sym: 0.4) == 1
    assert [w["label"] for w in t.waiting] == ["DFC-050"] and t.waiting[0]["lot"] == 0.4
    assert t.restore_friday_clean() == 0, "only once"
    t.check_waiting()
    assert t.register["DFC-050"]["status"] == "PENDING" and f.orders, t.register["DFC-050"]


class TwoTerminals:
    """Do MT5 terminal: initialize(path=...) jis ka path ho wahi 'active'. Baqi sab calls usi ko jati hain."""
    def __init__(self, a, b):
        self.terms = {"C:\\MT5-DFC\\terminal64.exe": a, "C:\\MT5-ECLASS\\terminal64.exe": b}
        self.active = a
        self.inits = 0

    def initialize(self, **kw):
        self.inits += 1
        assert kw.get("portable") is True
        self.active = self.terms[kw["path"]]
        return self.active.initialize(**kw)

    def __getattr__(self, n):
        return getattr(self.active, n)


@test
def one_app_two_mt5_terminals():
    """DFC signal DFC wale MT5 mein, E Class wala E Class MT5 mein; checks dono par; ek MT5 band ho to doosra chalta rahe."""
    for f in os.listdir("."):
        os.remove(f)
    a, b = FakeMT5(login=111), FakeMT5(login=222)
    m.mt5 = tt = TwoTerminals(a, b)
    m._ACTIVE[0] = None
    envs = {"MT5_PATH_DFC": "C:\\MT5-DFC\\terminal64.exe", "MT5_PATH_ECLASS": '"C:\\MT5-ECLASS\\terminal64.exe"'}
    t = m.MultiTrader(dict(CFG), lambda k: envs.get(k, ""))
    t.rules = StubRules()
    assert len(t.traders) == 2 and t.for_channel("ECLASS").tag == "ECLASS" and t.for_channel("DFC") is t.main
    lb1, lb2 = t.next_label("DFC"), t.next_label("ECLASS")
    t.open_signal(sell_limit(), 11, label=lb1, meta={"channel": "DFC", "num": 1})
    t.open_signal(sell_limit(), 12, label=lb2, meta={"channel": "ECLASS", "num": 1})
    assert [o.comment.split("-TP")[0] for o in a.orders] == ["DFC-001"], a.orders
    assert [o.comment.split("-TP")[0] for o in b.orders] == ["ECLASS-001"], b.orders
    assert set(t.register) == {"DFC-001", "ECLASS-001"}
    assert os.path.exists("signals_register_ECLASS.json") and os.path.exists("signals_register.json")
    assert "111" in t.account_text and "222" in t.account_text
    assert t.ensure_connected() is True
    n = tt.inits
    t.check_waiting(); t.check_results()
    assert tt.inits > n, "checks must run on both terminals"
    t.close_label("ECLASS-001")
    assert not b.orders and a.orders, (a.orders, b.orders)
    b.up = False; b.can_init = False                 # E Class MT5 band
    t.ensure_connected()
    assert t.ensure_connected() is True and t._up == [t.main]
    t.open_signal(sell_limit(entry=3666.0, sl=3674.0), 13, label=t.next_label("DFC"), meta={"channel": "DFC", "num": 2})
    t.check_waiting()
    assert len(a.orders) == 2, "DFC keeps trading while E Class MT5 is down"
    t.guarded(lambda: None)
    t.shutdown()


@test
def one_mt5_unchanged():
    """Koi channel path nahi: sirf ek Trader, file names wahi, koi switch nahi."""
    for f in os.listdir("."):
        os.remove(f)
    m.mt5 = f = FakeMT5()
    m._ACTIVE[0] = None
    t = m.MultiTrader(dict(CFG), lambda k: "")
    t.rules = StubRules()
    assert t.traders == [t.main] and t.register is t.main.register
    t.open_signal(sell_limit(), 11, label=t.next_label("ECLASS"), meta={"channel": "ECLASS", "num": 1})
    assert f.orders and os.path.exists("signals_register.json")

@test
def remote_shell_runs_only_when_allowed():
    """Remote shell: Settings OFF = kuch nahi chalta; ON = chalta, secret chhup jata, id ek dafa."""
    import tempfile
    import remote_shell
    d = tempfile.mkdtemp()
    ran = []

    def runner(script, timeout, cwd):
        ran.append((script, timeout))
        return 0, "hello token=" + os.environ["SYNC_TOKEN"], 0.1
    rs = remote_shell.RemoteShell(d, runner=runner)
    os.environ["SYNC_TOKEN"] = "github_pat_SECRET123456"
    os.environ["SHELL_ALLOWED"] = "false"
    now = time.time() * 1000
    rs.handle({"id": "s1", "ts": now, "script": "dir"})
    assert not ran and "OFF" in rs.last.get("note", ""), rs.last
    os.environ["SHELL_ALLOWED"] = "true"
    assert rs.handle({"id": "s2", "ts": now, "script": "dir", "timeout": 99999})
    for _ in range(100):
        if rs.last.get("state") == "done":
            break
        time.sleep(0.02)
    assert ran == [("dir", remote_shell.MAX_TIMEOUT)], ran
    out = dict(rs.take_outbox())
    assert "SECRET123" not in out["shell/s2.txt"] and "exit: 0" in out["shell/s2.txt"], out
    assert not rs.handle({"id": "s2", "ts": now, "script": "dir"}), "same id must not run twice"
    rs.handle({"id": "s3", "ts": now - 11 * 60 * 1000, "script": "dir"})
    assert len(ran) == 1, "old command must not run"
    os.environ["SHELL_ALLOWED"] = "false"


@test
def remote_shell_real_powershell():
    """Windows (CI) par asal PowerShell: output, exit code, timeout."""
    if os.name != "nt":
        return
    import remote_shell
    code, out, _ = remote_shell.run_powershell("Write-Output 'hi ü'; exit 3", 60)
    assert code == 3 and "hi ü" in out, (code, out)
    code, out, secs = remote_shell.run_powershell("Start-Sleep 30", 5)
    assert code == -1 and "timeout" in out and secs < 25, (code, out, secs)


@test
def backup_roundtrip_encrypted():
    """Settings backup: password ke baghair nahi khulta; restore pending -> app start par lagta, naye token rehte."""
    import sqlite3
    import backup
    src, dst = tempfile.mkdtemp(), tempfile.mkdtemp()
    open(os.path.join(src, ".env"), "w").write("TG_API_ID=123\nSYNC_TOKEN=old\nFIXED_LOT=0.1\n")
    db = sqlite3.connect(os.path.join(src, "tg_session.session"))
    db.execute("create table s(x)")
    db.execute("insert into s values ('login')")
    db.commit()
    open(os.path.join(src, "signals_register.json"), "w").write("{}")
    open(os.path.join(src, "cmd_done.txt"), "w").write("x")
    data, h = backup.snapshot(src)
    blob = backup.encrypt(data, "pw1")
    assert b"TG_API_ID" not in blob and b"login" not in blob
    try:
        backup.restore(dst, blob, "wrong")
        raise AssertionError("wrong password must fail")
    except ValueError:
        pass
    open(os.path.join(dst, ".env"), "w").write("SYNC_TOKEN=new\n")
    files = backup.restore(dst, blob, "pw1", {"SYNC_TOKEN": "new", "MT5_PATH": ""})
    assert set(files) == {".env", "tg_session.session", "signals_register.json"}, files
    assert open(os.path.join(dst, ".env")).read() == "SYNC_TOKEN=new\n", "not applied before restart"
    backup.apply_pending(dst)
    env_txt = open(os.path.join(dst, ".env")).read()
    assert "TG_API_ID=123" in env_txt and "SYNC_TOKEN=new" in env_txt and "old" not in env_txt, env_txt
    assert sqlite3.connect(os.path.join(dst, "tg_session.session")).execute("select x from s").fetchone() == ("login",)
    assert os.path.exists(os.path.join(dst, ".env.bak")) and not os.path.exists(os.path.join(dst, "restore_pending"))
    assert backup.snapshot(src)[1] == h, "hash stable"


@test
def five_layers_two_at_start_and_retry_keeps_full_lot():
    """User 11 Dec: 5 layers, 2 zone ke start par, lot 0.1 = 5 x 0.02. Reject ke baad retry poore 0.1 se (pehle 0.02)."""
    f = FakeMT5(price=3700.0)
    t = fresh(f, layers_by_channel={"DFC": 5}, layers_at_start={"DFC": 2})
    assert t._split("XAUUSD", 0.1, 4) == [0.03, 0.03, 0.02, 0.02]
    assert t._layer_prices("DFC", 3675.0, 3669.0, 5) == [3675.0, 3675.0, 3673.0, 3671.0, 3669.0]
    sig = Signal(symbol="XAUUSD", side="BUY", order_kind="LIMIT", entry=3675.0, entry_range=(3669.0, 3675.0),
                 sl=3658.0, tps=[3680.0])
    f.reject = True
    t.open_signal(sig, 21, lot=0.1, label="DFC-030", meta={"channel": "DFC", "num": 134})
    assert t.waiting and t.waiting[0]["lot"] == 0.1, t.waiting
    f.reject = False
    f.sent.clear()
    t.waiting[0]["retry_after"] = 0
    t.check_waiting()
    vols = [r["volume"] for r in f.sent if r["action"] == f.TRADE_ACTION_PENDING]
    prices = [r["price"] for r in f.sent if r["action"] == f.TRADE_ACTION_PENDING]
    assert vols == [0.02] * 5 and abs(sum(vols) - 0.1) < 1e-9, vols
    assert prices == [3675.0, 3675.0, 3673.0, 3671.0, 3669.0], prices


@test
def same_number_opposite_side_is_new_signal():
    """DFC 14 Dec: BUY #149 WAITING, phir SELL bhi '#149' (typo) aaya. Pehle BUY cancel ho gaya aur TP2 miss."""
    f = FakeMT5(price=3700.0)
    t = fresh(f)
    buy = Signal(symbol="XAUUSD", side="BUY", order_kind="LIMIT", entry=3665.2, entry_range=(3659.7, 3665.2),
                 sl=3650.7, tps=[3667.7])
    sell = Signal(symbol="XAUUSD", side="SELL", order_kind="LIMIT", entry=3725.0, entry_range=(3725.0, 3727.5),
                  sl=3743.5, tps=[3717.0])
    t.open_signal(buy, 40, label="DFC-053", meta={"channel": "DFC", "num": 149})
    t.open_signal(sell, 41, label="DFC-055", meta={"channel": "DFC", "num": 149})
    st = {k: t.register[k]["status"] for k in ("DFC-053", "DFC-055")}
    assert st["DFC-053"] in ("WAITING", "PENDING") and st["DFC-055"] in ("WAITING", "PENDING"), st
    t.open_signal(sell, 42, label="DFC-056", meta={"channel": "DFC", "num": 149})     # repost of the SELL
    assert t.register["DFC-056"]["status"] == "DUPLICATE", t.register["DFC-056"]
    assert t.register["DFC-053"]["status"] in ("WAITING", "PENDING")


@test
def same_number_same_side_new_zone_still_updates():
    f = FakeMT5(price=3700.0)
    t = fresh(f)
    a = Signal(symbol="XAUUSD", side="BUY", order_kind="LIMIT", entry=3665.2, entry_range=(3659.7, 3665.2),
               sl=3650.7, tps=[3667.7])
    b = Signal(symbol="XAUUSD", side="BUY", order_kind="LIMIT", entry=3663.7, entry_range=(3659.7, 3663.7),
               sl=3650.7, tps=[3667.7])
    t.open_signal(a, 50, label="DFC-070", meta={"channel": "DFC", "num": 160})
    t.open_signal(b, 51, label="DFC-071", meta={"channel": "DFC", "num": 160})
    assert t.register["DFC-070"]["status"] == "UPDATED", t.register["DFC-070"]
    assert t.register["DFC-071"]["status"] in ("WAITING", "PENDING")


if __name__ == "__main__":
    bad = 0
    for fn in TESTS:
        try:
            fn()
            print("OK  ", fn.__name__)
        except Exception as e:
            bad += 1
            print("FAIL", fn.__name__, "->", repr(e))
    print(f"\n{len(TESTS) - bad}/{len(TESTS)} reliability tests passed")
    sys.exit(1 if bad else 0)
