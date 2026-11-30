"""MT5 par orders lagane / manage karne ka code (sirf Windows + MT5 terminal par chalta hai)."""
import json
import logging
import os
import time

log = logging.getLogger("trader")

MT5_IMPORT_ERROR = ""
try:
    import MetaTrader5 as mt5
except Exception as _e:      # Linux/Mac par sirf DRY_RUN chalega
    mt5 = None
    MT5_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"

STATE_FILE = "trades_state.json"


class Trader:
    def __init__(self, cfg):
        self.cfg = cfg
        self.dry = cfg["DRY_RUN"]
        self.state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
        self.session_log = []      # is session ke trades (DRY RUN mein bhi), GUI ke liye
        self.connected = False
        self.account_text = "DRY RUN (MT5 nahi)"
        if mt5 is None:
            if not self.dry:
                raise SystemExit("MetaTrader5 package load nahi hua ("
                                 + (MT5_IMPORT_ERROR or "nahi mila") + "). Is error ka screenshot bhejein.")
            return
        kw = {}
        if cfg["MT5_PATH"]:
            kw["path"] = cfg["MT5_PATH"]
        if cfg["MT5_LOGIN"]:
            kw.update(login=int(cfg["MT5_LOGIN"]), password=cfg["MT5_PASSWORD"], server=cfg["MT5_SERVER"])
        if not mt5.initialize(**kw):
            raise SystemExit(f"MT5 se connect nahi hua: {mt5.last_error()}")
        info = mt5.account_info()
        self.connected = True
        demo = info.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO
        self.account_text = f"{info.login} ({'DEMO' if demo else 'REAL'}) {info.balance:.2f} {info.currency}"
        log.info("MT5 connected: account %s, balance %s %s, server %s",
                 info.login, info.balance, info.currency, info.server)
        if info.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            log.warning("!!! YEH REAL ACCOUNT HAI. Pehle demo par test zaroor karein. !!!")

    # ---------------- helpers ----------------
    def _save(self):
        json.dump(self.state, open(STATE_FILE, "w"), indent=2)

    def broker_symbol(self, sym):
        sym = self.cfg["SYMBOL_MAP"].get(sym, sym) + self.cfg["SYMBOL_SUFFIX"]
        if mt5 and not mt5.symbol_select(sym, True):
            log.error("Symbol %s broker par nahi mila. SYMBOL_SUFFIX / SYMBOL_MAP check karein.", sym)
            return None
        return sym

    def _lot(self, sym, side, entry, sl):
        if self.cfg["RISK_PERCENT"] <= 0 or sl is None or mt5 is None:
            return self.cfg["FIXED_LOT"]
        info = mt5.symbol_info(sym)
        bal = mt5.account_info().balance
        risk_money = bal * self.cfg["RISK_PERCENT"] / 100
        otype = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
        loss_1lot = abs(mt5.order_calc_profit(otype, sym, 1.0, entry, sl) or 0)
        if loss_1lot <= 0:
            return self.cfg["FIXED_LOT"]
        lot = risk_money / loss_1lot
        step = info.volume_step
        lot = max(info.volume_min, min(info.volume_max, int(lot / step) * step))
        return round(lot, 2)

    def _split(self, sym, total, n):
        if n <= 1:
            return [total]
        step = mt5.symbol_info(sym).volume_step if mt5 else 0.01
        minv = mt5.symbol_info(sym).volume_min if mt5 else 0.01
        each = int(total / n / step) * step
        if each < minv:                   # lot itna chhota ke split nahi ho sakta
            return [total]
        return [round(each, 2)] * n

    def _send(self, req):
        if self.dry:
            if "volume" in req:
                log.info("[DRY RUN] %s %s %s @ %s  SL %s  TP %s", req.get("type"), req["volume"],
                         req["symbol"], req.get("price"), req.get("sl", "-"), req.get("tp", "-"))
            else:
                log.info("[DRY RUN] %s", req)
            return int(time.time() * 1000) % 10**9
        res = mt5.order_send(req)
        if res is None or res.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
            log.error("Order fail: %s | %s", res, mt5.last_error())
            return None
        log.info("Order OK ticket=%s %s", res.order, req.get("comment"))
        return res.order

    # ---------------- new signal ----------------
    def open_signal(self, sig, msg_id, lot=None):
        sym = self.broker_symbol(sig.symbol)
        if not sym:
            return
        if self.cfg["REQUIRE_SL"] and sig.sl is None:
            log.warning("SL nahi diya gaya, signal skip: %s", sig)
            return
        n = max(1, self.cfg["MAX_TPS"])
        if getattr(sig, "tp_open", False):        # "TP3 Open": aakhri trade bina TP ke
            tps = sig.tps[: n - 1] + [None]
        else:
            tps = sig.tps[:n] or [None]

        if mt5:
            tick = mt5.symbol_info_tick(sym)
            info = mt5.symbol_info(sym)
            spread_pts = (tick.ask - tick.bid) / info.point
            if self.cfg["MAX_SPREAD_POINTS"] and spread_pts > self.cfg["MAX_SPREAD_POINTS"]:
                log.warning("Spread %.0f points zyada hai, skip.", spread_pts)
                return
            market = tick.ask if sig.side == "BUY" else tick.bid
        else:
            market = sig.entry or 0

        # Market ya pending? Agar price entry se bohat door ho to pending (limit) lagao.
        kind = sig.order_kind
        price = market
        if kind == "MARKET" and sig.entry and self.cfg["MAX_ENTRY_DEVIATION"] > 0:
            dev = abs(market - sig.entry)
            in_range = sig.entry_range and sig.entry_range[0] <= market <= sig.entry_range[1]
            if dev > self.cfg["MAX_ENTRY_DEVIATION"] and not in_range:
                if self.cfg["FAR_ENTRY_ACTION"] == "SKIP":
                    log.warning("Price %.5f entry %.5f se door hai, skip.", market, sig.entry)
                    return
                kind = "LIMIT" if ((sig.side == "BUY") == (market > sig.entry)) else "STOP"
        if kind != "MARKET" and sig.entry:
            buy = sig.side == "BUY"
            in_zone = sig.entry_range and sig.entry_range[0] <= market <= sig.entry_range[1]
            # Price pehle hi entry se behtar jagah par hai: limit order MT5 reject karega, market lagao
            already = (kind == "LIMIT" and ((buy and market <= sig.entry) or (not buy and market >= sig.entry))) \
                or (kind == "STOP" and ((buy and market >= sig.entry) or (not buy and market <= sig.entry)))
            if mt5 and (in_zone or already):
                log.info("Price %.5f zone/entry par pehle hi hai, market order lag raha hai.", market)
                kind = "MARKET"
        if kind != "MARKET":
            price = sig.entry

        total = lot or self._lot(sym, sig.side, price, sig.sl)
        lots = self._split(sym, total, len(tps))
        if len(lots) == 1 and len(tps) > 1:
            tps = [tps[0]]

        if kind == "MARKET":
            otype = (mt5.ORDER_TYPE_BUY if sig.side == "BUY" else mt5.ORDER_TYPE_SELL) if mt5 else sig.side
            action = mt5.TRADE_ACTION_DEAL if mt5 else "DEAL"
        else:
            name = f"ORDER_TYPE_{sig.side}_{kind}"
            otype = getattr(mt5, name) if mt5 else name
            action = mt5.TRADE_ACTION_PENDING if mt5 else "PENDING"

        tickets = []
        for i, (lot, tp) in enumerate(zip(lots, tps), 1):
            req = {
                "action": action, "symbol": sym, "volume": lot, "type": otype,
                "price": price, "deviation": self.cfg["SLIPPAGE_POINTS"],
                "magic": self.cfg["MAGIC"], "comment": f"tg{msg_id}-TP{i}",
                "type_time": mt5.ORDER_TIME_GTC if mt5 else 0,
            }
            if mt5:
                req["type_filling"] = self._filling(sym)
            if sig.sl:
                req["sl"] = sig.sl
            if tp:
                req["tp"] = tp
            t = self._send(req)
            if t:
                tickets.append(t)
            self.session_log.append({
                "time": time.strftime("%H:%M:%S"), "symbol": sym, "side": sig.side, "lot": lot,
                "price": price, "sl": sig.sl, "tp": tp,
                "status": ("DRY RUN" if self.dry else "OPEN") if t else "FAIL"})
        if tickets:
            first_tp = next((x for x in tps if x), None)
            self.state[str(msg_id)] = {"symbol": sym, "entry": price, "tickets": tickets, "side": sig.side,
                                       "tp1": first_tp, "pending": kind != "MARKET"}
            self._save()

    def _filling(self, sym):
        fm = mt5.symbol_info(sym).filling_mode
        if fm & 1:
            return mt5.ORDER_FILLING_FOK
        if fm & 2:
            return mt5.ORDER_FILLING_IOC
        return mt5.ORDER_FILLING_RETURN

    # ---------------- management ----------------
    def _target_positions(self, cmd, reply_to):
        """Reply wale signal ke trades, warna symbol ke, warna is bot ke sab trades."""
        if self.dry:
            return [], []
        tickets = None
        if reply_to and str(reply_to) in self.state:
            tickets = set(self.state[str(reply_to)]["tickets"])
        sym = self.broker_symbol(cmd.symbol) if cmd.symbol else None
        poss = [p for p in (mt5.positions_get() or []) if p.magic == self.cfg["MAGIC"]]
        ords = [o for o in (mt5.orders_get() or []) if o.magic == self.cfg["MAGIC"]]
        if tickets is not None:
            poss = [p for p in poss if p.ticket in tickets or p.identifier in tickets]
            ords = [o for o in ords if o.ticket in tickets]
        elif sym:
            poss = [p for p in poss if p.symbol == sym]
            ords = [o for o in ords if o.symbol == sym]
        elif cmd.action != "CLOSE_ALL" and not self.cfg["COMMAND_APPLIES_TO_ALL"]:
            log.warning("Command %s kis trade ke liye hai pata nahi (na reply, na symbol). Skip.", cmd.action)
            return [], []
        return poss, ords

    def handle_command(self, cmd, reply_to=None):
        log.info("Command: %s (reply_to=%s)", cmd, reply_to)
        if self.dry:
            log.info("[DRY RUN] command apply hota: %s", cmd)
            return
        poss, ords = self._target_positions(cmd, reply_to)
        for p in poss:
            if cmd.action in ("CLOSE", "CLOSE_ALL"):
                self._close(p, p.volume)
            elif cmd.action == "CLOSE_HALF":
                step = mt5.symbol_info(p.symbol).volume_step
                half = max(step, int(p.volume / 2 / step) * step)
                self._close(p, round(half, 2))
            elif cmd.action in ("BREAKEVEN", "MOVE_SL"):
                new_sl = p.price_open if cmd.action == "BREAKEVEN" else cmd.price
                self._send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket,
                            "symbol": p.symbol, "sl": new_sl, "tp": p.tp, "magic": self.cfg["MAGIC"]})
        if cmd.action in ("CLOSE", "CLOSE_ALL"):
            for o in ords:
                self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})

    def _close(self, p, vol):
        tick = mt5.symbol_info_tick(p.symbol)
        buy = p.type == mt5.POSITION_TYPE_BUY
        self._send({
            "action": mt5.TRADE_ACTION_DEAL, "symbol": p.symbol, "volume": vol, "position": p.ticket,
            "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY,
            "price": tick.bid if buy else tick.ask, "deviation": self.cfg["SLIPPAGE_POINTS"],
            "magic": self.cfg["MAGIC"], "comment": "tg-close", "type_filling": self._filling(p.symbol),
        })

    # ---------------- trade miss ----------------
    def check_missed(self):
        """Pending (limit) order abhi laga nahi, lekin price TP1 tak pohanch gaya = trade miss.
        Aise signal ke sab pending orders cancel kar do."""
        if self.dry or not mt5 or not self.connected:
            return
        orders = {o.ticket: o for o in (mt5.orders_get() or []) if o.magic == self.cfg["MAGIC"]}
        if not orders:
            return
        changed = False
        for mid, info in self.state.items():
            if not info.get("pending") or not info.get("tp1"):
                continue
            mine = [orders[t] for t in info["tickets"] if t in orders]
            if not mine:
                continue
            tick = mt5.symbol_info_tick(info["symbol"])
            if not tick:
                continue
            hit = tick.bid >= info["tp1"] if info["side"] == "BUY" else tick.ask <= info["tp1"]
            if hit:
                log.warning("Trade miss: %s %s entry %s laga nahi aur price TP1 %s tak chala gaya. "
                            "%d pending order(s) cancel.", info["side"], info["symbol"], info["entry"],
                            info["tp1"], len(mine))
                for o in mine:
                    self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
                info["pending"] = False
                info["missed"] = True
                changed = True
        if changed:
            self._save()

    # ---------------- breakeven ----------------
    def check_breakeven(self, be_pips, pip_sizes=None):
        """Trade X pips profit mein chala jaye to SL entry (breakeven) par le aao. Sirf ek dafa."""
        if self.dry or not mt5 or not self.connected or not be_pips:
            return
        from signal_parser import pip_size
        for p in (mt5.positions_get() or []):
            if p.magic != self.cfg["MAGIC"]:
                continue
            buy = p.type == mt5.POSITION_TYPE_BUY
            if p.sl and ((buy and p.sl >= p.price_open) or (not buy and p.sl <= p.price_open)):
                continue                                    # pehle hi breakeven ya behtar
            base = p.symbol[: -len(self.cfg["SYMBOL_SUFFIX"])] if self.cfg["SYMBOL_SUFFIX"] else p.symbol
            pip = pip_size(base, pip_sizes)
            tick = mt5.symbol_info_tick(p.symbol)
            if not tick:
                continue
            gain = ((tick.bid - p.price_open) if buy else (p.price_open - tick.ask)) / pip
            if gain >= be_pips:
                r = self._send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket, "symbol": p.symbol,
                                "sl": p.price_open, "tp": p.tp, "magic": self.cfg["MAGIC"]})
                if r:
                    log.info("Breakeven: %s %s +%.0f pips, SL entry %s par", "BUY" if buy else "SELL",
                             p.symbol, gain, p.price_open)

    # ---------------- GUI helpers ----------------
    def today_trades(self):
        """Aaj ke trades: MT5 history (asal) + is session ke DRY RUN / fail entries."""
        rows = []
        if mt5 and self.connected:
            import datetime as dt
            start = dt.datetime.combine(dt.date.today(), dt.time())
            deals = mt5.history_deals_get(start, dt.datetime.now() + dt.timedelta(days=1)) or []
            open_ids = {p.identifier for p in (mt5.positions_get() or []) if p.magic == self.cfg["MAGIC"]}
            for d in deals:
                if d.magic != self.cfg["MAGIC"] or d.entry != mt5.DEAL_ENTRY_IN:
                    continue
                closed = [x for x in deals if x.position_id == d.position_id and x.entry == mt5.DEAL_ENTRY_OUT]
                pnl = sum(x.profit + x.swap + x.commission for x in closed)
                rows.append({
                    "time": time.strftime("%H:%M:%S", time.gmtime(d.time)), "symbol": d.symbol,
                    "side": "BUY" if d.type == mt5.DEAL_TYPE_BUY else "SELL", "lot": d.volume,
                    "price": d.price, "sl": None, "tp": None,
                    "status": "OPEN" if d.position_id in open_ids else f"CLOSED {pnl:+.2f}"})
            rows += [r for r in self.session_log if r["status"] in ("DRY RUN", "FAIL")]
        else:
            rows = list(self.session_log)
        return rows

    def shutdown(self):
        if mt5 and self.connected:
            mt5.shutdown()
            self.connected = False
