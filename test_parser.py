from signal_parser import parse

samples = [
    "XAUUSD BUY @ 2350\nSL 2340\nTP1 2355\nTP2 2360\nTP3 2370",
    "🔥 GOLD SELL NOW 2352-2355\n❌ SL: 2362\n✅ TP: 2345\n✅ TP: 2338",
    "EURUSD Buy Limit 1.0850\nStop Loss 1.0820\nTake Profit 1.0900",
    "GBP/JPY SELL\nEntry: 191.20\nSL 191.80\nTP 190.50 190.00",
    "Move SL to entry",
    "Close XAUUSD now",
    "Close all trades",
    "Close half and set breakeven",
    "Good morning traders! Market is volatile today",
    "US30 BUY 39050 SL 38950 TP 39200",
]
for s in samples:
    print(repr(s.splitlines()[0]), "->", parse(s))
