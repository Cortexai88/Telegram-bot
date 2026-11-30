# Telegram Signals → MT5 Auto Trader

Yeh bot aapke Telegram account se channel ke messages parhta hai, signal pehchanta hai
(symbol, BUY/SELL, entry, SL, TP) aur MT5 par trade laga deta hai. "Close", "Close half",
"SL to entry", "Move SL to 2345" jaise messages bhi samajhta hai.

## Zaroori cheezein
1. **Windows PC ya Windows VPS** (MT5 ka Python package sirf Windows par chalta hai). 24/7 chalana ho to VPS behtar hai.
2. **MT5 terminal** install aur apne account se login. Tools > Options > Expert Advisors > **"Allow algorithmic trading"** ON, aur toolbar mein **Algo Trading** button green.
3. **Python 3.10+** (python.org se, install karte waqt "Add to PATH" tick karein).
4. **Telegram API ID/Hash**: https://my.telegram.org > login > "API development tools" > koi bhi app naam > `api_id` aur `api_hash` mil jayenge.

## Install
```
cd fx-signal-bot
pip install -r requirements.txt
copy .env.example .env
```
Ab `.env` ko Notepad mein khol kar `TG_API_ID`, `TG_API_HASH` bharein.
**Password / API hash kabhi chat mein share na karein, sirf .env file mein likhein.**

## Channel ki ID nikalna
`.env` mein `LIST_CHATS=true` karein aur `python bot.py` chalayein. Pehli dafa phone number aur
Telegram ka OTP maangega. Phir saare chats ki list ID ke saath aayegi. Apne signal channel ki
ID (jaise `-1001234567890`) `TG_CHANNELS=` mein likhein aur `LIST_CHATS=false` kar dein.

## Pehle DRY RUN, phir demo, phir real
1. `DRY_RUN=true` (default): bot sirf log karega ke kya trade lagata. `bot.log` check karein ke signals sahi parh raha hai.
2. Phir MT5 mein **demo account** login karke `DRY_RUN=false`. Kuch din chalayein.
3. Sab theek ho to real account. (Real account par bot warning deta hai.)

## Important settings (.env)
| Setting | Matlab |
|---|---|
| `FIXED_LOT` | Har signal ka total lot (TPs mein baant diya jata hai) |
| `RISK_PERCENT` | 0 se zyada ho to lot SL ke hisaab se: e.g. `1` = balance ka 1% risk |
| `MAX_TPS` | Kitne TPs par alag trades (e.g. 3 TP = 3 trades) |
| `SYMBOL_SUFFIX` | Broker symbol ke aakhir wala hissa, e.g. Exness `XAUUSDm` → `m` |
| `SYMBOL_MAP` | Broker ka naam alag ho: `{"US30":"DJ30"}` |
| `REQUIRE_SL` | `true` = bina SL wala signal skip |
| `MAX_ENTRY_DEVIATION` | Price entry se itna door ho to pending order ya skip (`FAR_ENTRY_ACTION`) |
| `MAX_SPREAD_POINTS` | Spread zyada ho to trade skip |

## Close / modify messages
- Agar channel "Close" / "SL to entry" **signal ko reply** karke bhejta hai, bot sirf usi signal ke trades par apply karta hai.
- Agar message mein symbol hai ("Close gold"), us symbol ke bot wale trades par.
- Warna skip (safety). Sab trades par apply karna ho to `COMMAND_APPLIES_TO_ALL=true`.
- Bot sirf apne lagaye trades (MAGIC number) ko chhuta hai, aapke manual trades safe hain.

## Chalana
```
python bot.py
```
Window khuli rehni chahiye. MT5 bhi khula rehna chahiye.

## Apne channel ke format ke liye test
`test_parser.py` mein apne channel ke messages paste karke `python test_parser.py` chalayein.

## Bina VPS ke, apne Windows PC par 24/7 chalana (free)
Signal sirf tab execute hoga jab PC on ho, internet chal raha ho, aur MT5 + bot dono khule hon.

**1. PC ko sone (sleep) na dein**
Settings > System > Power & battery (ya "Power & sleep") > "When plugged in, put my device to sleep after" = **Never**.
Screen band ho sakti hai, us se farq nahi parta. Laptop ho to charger laga rahe aur
Control Panel > Power Options > "Choose what closing the lid does" = **Do nothing**.

**2. Bot ko crash hone par khud dobara start karwana**
`python bot.py` ki jagah **`start_bot.bat`** par double-click karein. Agar bot kisi wajah se band ho jaye
(internet gaya, error), to yeh 30 second baad khud dobara chala deta hai.

**3. PC on hote hi khud start ho**
- `Win + R` dabayein, `shell:startup` likh kar Enter. Ek folder khulega.
- Is folder mein **MT5 (terminal64.exe) ka shortcut** aur **`start_bot.bat` ka shortcut** daal dein
  (file par right-click > "Create shortcut", phir shortcut ko us folder mein move karein).
- MT5 mein "Save password" tick ho, taake restart ke baad khud login ho jaye.
- Optional: Windows ko bina password khud login karwana ho to `Win + R` > `netplwiz` (Windows 11 mein pehle
  Settings > Accounts > Sign-in options mein "Windows Hello sign-in only" off karna parta hai).

**4. Windows Update restart**
Settings > Windows Update > "Pause updates" ya "Active hours" set kar dein, taake trading time mein PC restart na ho.

**5. Light shedding / internet**
Bijli jaane par PC band ho jayega aur us waqt ke signals miss honge. UPS ho to behtar hai.
Bot wapas aane par purane (miss hue) signals execute **nahi** karta, sirf naye. Yeh jaan boojh kar hai, taake purani price par galat trade na lage.

**Free VPS ka ek aur raasta:** kai brokers (jaise Exness, IC Markets, XM waghaira) ek minimum deposit ya
monthly trading volume poora karne par **free Windows VPS** dete hain. Apne broker ki website par
"free VPS" search karein. Conditions broker ke hisaab se badalti rehti hain.

## AWS / Windows VPS par setup (step by step)
Sab kaam **Remote Desktop (RDP)** se VPS ke andar hoga.

1. **Files VPS par le jayein:** apne PC par `fx-signal-bot.zip` par Ctrl+C, RDP window mein VPS ke Desktop par Ctrl+V.
   (Na chale to VPS ke Edge browser se zip dobara download kar lein.) Zip par right-click > **Extract All**.
2. **MT5 install:** VPS ke Edge mein apne **broker ki website** se MT5 download karke install karein
   (broker wala MT5 behtar hai, server khud mil jata hai). Login karein, "Save password" tick.
   Tools > Options > Expert Advisors > **Allow algorithmic trading** ON, toolbar par **Algo Trading** green.
3. **Python 3.11:** python.org/downloads se Windows installer. Install screen par **"Add python.exe to PATH"** zaroor tick.
4. **Command Prompt** kholein (Start > `cmd`) aur:
   ```
   cd %USERPROFILE%\Desktop\fx-signal-bot\fx-signal-bot
   pip install -r requirements.txt
   copy .env.example .env
   notepad .env
   ```
   (Folder ka asal path dekh lein, Extract ke baad aksar do dafa `fx-signal-bot` hota hai.)
5. `.env` mein `TG_API_ID`, `TG_API_HASH` bharein, `LIST_CHATS=true`, save. Phir `python bot.py`:
   phone number + Telegram OTP dein, chats ki list mein channel ki ID copy karke `TG_CHANNELS=` mein daalein, `LIST_CHATS=false`.
6. `DRY_RUN=true` ke saath `start_bot.bat` chalayein aur kuch signals aane dein. `bot.log` dekhein.
7. Sab sahi ho to MT5 mein **demo** account, `.env` mein `DRY_RUN=false`, bot restart.

### VPS ke khaas points
- **RDP ko X (cross) se band karein, kabhi "Sign out" na karein.** X se band karne par MT5 aur bot chalte rehte hain;
  Sign out karne se sab band ho jata hai.
- **Auto start:** `Win + R` > `shell:startup` mein MT5 aur `start_bot.bat` ke shortcuts daal dein.
  Yeh login par chalte hain. AWS kabhi VPS restart kare to RDP se ek dafa login kar lein, sab khud chal jayega.
- **1GB RAM kam hai:** MT5 mein sirf 1-2 chart khulay rakhein, Tools > Options > Charts > "Max bars in chart" = 5000.
  Edge aur baaki cheezein band rakhein.
- AWS Console mein **Billing > Free tier** kabhi kabhi check karte rahein.

## EXE (window wala) version — FxSignalBot.exe
Window mein dikhta hai: Telegram / MT5 status, channel, lot, aaj ke trades, aur Start / Stop / Settings buttons.

**EXE banana (sirf ek dafa, VPS par):**
1. Bot ka folder VPS par extract karein.
2. `build_exe.bat` par double-click. Python na ho to yeh khud install karega, phir 3-5 minute mein
   `FxSignalBot` naam ka folder khul jayega jis mein **FxSignalBot.exe** aur **.env** honge.
3. Ab sirf yahi folder chahiye. Isay Desktop par rakh lein.

**Chalana:**
1. `FxSignalBot.exe` par double-click.
2. **Settings** > Telegram API ID + API Hash daalein > Save. (Baad mein bhi daal sakte hain.)
3. **Start** > Telegram phone number (+92...) aur Telegram app mein aaya code daalein (sirf pehli dafa).
4. Channels ki list aayegi, signal wala channel select karke OK.
5. Pehle **DRY RUN** tick rehne dein. Trades list mein "DRY RUN" aayega. Sab sahi ho to Settings mein DRY RUN hata dein.

**Auto start:** `Win + R` > `shell:startup` mein MT5 aur `FxSignalBot.exe` ke shortcuts daal dein.
Ek dafa login ho chuka ho to window khulte hi bot khud Start ho jata hai (`AUTO_START=true`).

## my.telegram.org par "ERROR" aaye to
- App banate waqt **App title** aur **Short name** sirf English letters, bina space ke likhein
  (e.g. title `fxsignalbot`, short name `fxbot123`). URL khaali chor dein, Platform: **Desktop**.
- VPN / ad-blocker band karein. Doosra browser (Chrome) ya Incognito window try karein.
- VPS ki bajaye apne **mobile** ke browser se, mobile data par try karein. Keys kahin se bhi banayi ja sakti hain.
- Login code SMS mein nahi, **Telegram app** ke andar "Telegram" chat mein aata hai.
- Kai dafa ghalat try ho to kuch ghante baad dobara karein.
